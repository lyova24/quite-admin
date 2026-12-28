"""Resumable bulk work. The queue receives only an opaque job ID."""

from __future__ import annotations

import asyncio
from contextvars import Context
from dataclasses import replace
from secrets import token_hex
from time import time, time_ns
from uuid import uuid4

from starlette.exceptions import HTTPException
from starlette.requests import Request

from ..errors import AdminError
from ..storage import Document, StorageConflict, StorageError, _job_session

_BATCH = 50
_ACTIVE = {"preparing", "running"}
_LEASE = 300


def new_job_id():
    # Lexically sortable millisecond prefix, independent of the owner.
    return f"{time_ns() // 1_000_000:012x}" + token_hex(10)


def job_key(identifier):
    return "bulk-job:" + identifier


def part_kind(job):
    return "bulk-rows:" + job.payload["id"]


def related_kind(job):
    return "import-related:" + job.payload["id"]


def job_status(data):
    if data["status"] in _ACTIVE and data["until"] < time():
        return "stopped"
    return data["status"]


def controls(data):
    status = job_status(data)
    if status in _ACTIVE:
        return [] if data["pending"] else ["pause", "cancel"]
    if status in {"paused", "stopped"}:
        return ["resume", "cancel"]
    return ["retry"] if status == "completed" and data["failed"] > data.get("uncertain", 0) else []


async def save_state(store, job, **changes):
    data = {**job.payload, **changes}
    if data["status"] not in _ACTIVE:
        data.update(worker="", pending="")
    if data["status"] in {"cancelled", "changed", "completed"}:
        data.update(query="", after="")
        data.pop("source", None)
    data["until"] = time() + _LEASE
    return await store.save_document(replace(job, payload=data), expected_revision=job.revision)


class JobWorker:
    async def _close_jobs(self):
        self._jobs_closing = True
        try:
            if self._job_tasks:
                await asyncio.gather(*self._job_tasks)
        finally:
            self._jobs_closing = False

    def _start_local_task(self, coroutine):
        # Never retain the original request's session, DB transactions or context.
        task = asyncio.create_task(coroutine, context=Context())
        self._job_tasks.add(task)
        task.add_done_callback(self._job_tasks.discard, context=Context())

    async def _dispatch_job(self, job):
        identifier = job.payload["id"]
        try:
            if self.job_executor is not None:
                await self.job_executor(identifier)
            else:
                self._start_local_task(self.run_bulk_job(identifier))
        except Exception as exc:
            try:
                await save_state(self.storage, job, status="stopped")
            except StorageConflict:
                pass  # The executor already delivered this job.
            raise HTTPException(503, "The background job could not start.") from exc

    async def _control_job(self, job, command):
        data = job.payload
        if command not in controls(data):
            raise StorageConflict()
        if command in {"pause", "cancel"}:
            if data["worker"] and job_status(data) in _ACTIVE:
                await save_state(self.storage, job, pending=command)
            else:
                status = "paused" if command == "pause" else "cancelled"
                job = await save_state(self.storage, job, status=status)
                if status == "cancelled":
                    self._start_local_task(self._clear_parts(job))
            return
        changes = {}
        if command == "retry":
            changes.update(attempt=data["attempt"] + 1, failed=data.get("uncertain", 0), after="")
        status = "preparing" if data["prepared"] < data["total"] else "running"
        job = await save_state(self.storage, job, status=status, worker="", pending="", **changes)
        await self._dispatch_job(job)

    async def _clear_parts(self, job):
        kinds = [] if job.payload["status"] == "completed" else [part_kind(job)]
        if job.payload.get("is_import"):
            kinds.append(related_kind(job))
        try:
            for kind in kinds:
                while parts := await self.storage.documents(kind, owner=job.owner, limit=20):
                    for part in parts:
                        try:
                            await self.storage.delete_document(
                                part.key, expected_revision=part.revision
                            )
                        except StorageConflict:
                            # A concurrent cleanup can delete or trim one input.
                            # Continue with its siblings and reread any new revision.
                            current = await self.storage.get_document(part.key)
                            if current and current.revision == part.revision:
                                raise
        except Exception as exc:
            await self._logging.emit(
                "warning", "quite_admin.bulk_cleanup_failed", error_type=type(exc).__name__
            )

    async def _renew_worker(self, job):
        """Fence off a suspended worker before its next write, even within a slow batch."""
        if time() + _LEASE / 2 < job.payload["until"]:
            return job
        return await self._checkpoint(job, renew=True)

    async def _keep_alive(self, job):
        """Long-running handlers may span several lease periods."""
        while True:
            await asyncio.sleep(_LEASE / 3)
            current = await self.storage.get_document(job.key)
            if not current or current.payload["worker"] != job.payload["worker"]:
                return
            await self._renew_worker(current)

    async def _checkpoint(self, job, *, renew=False, **changes):
        # A concurrent pause or cancellation updates only the control flag.
        # Merge it with the just-finished batch without discarding its progress.
        worker = job.payload["worker"]
        while job and job.payload["worker"] == worker:
            pending = job.payload["pending"]
            if not renew and changes.get("status", job.payload["status"]) in _ACTIVE:
                if pending:
                    changes["status"] = "paused" if pending == "pause" else "cancelled"
                elif self._jobs_closing:
                    changes["status"] = "stopped"
            try:
                return await save_state(self.storage, job, **changes)
            except StorageConflict:
                job = await self.storage.get_document(job.key)
        raise StorageConflict()

    async def run_bulk_job(self, job_id: str) -> None:
        """Consume a queued job ID with this Admin's configured storage and adapters."""
        async with _job_session(self.storage):
            await self._run_bulk_job(job_id)

    async def _run_bulk_job(self, job_id: str) -> None:
        job = heartbeat = None
        worker = uuid4().hex
        try:
            job = await self.storage.get_document(job_key(job_id))
            if not job or job.payload["worker"] or job_status(job.payload) not in _ACTIVE:
                return
            job = await save_state(self.storage, job, worker=worker)
            heartbeat = asyncio.create_task(self._keep_alive(job))
            while job.payload["status"] in _ACTIVE:
                if self._jobs_closing:
                    job = await self._checkpoint(job, status="stopped")
                    break
                data = job.payload
                request = Request(
                    {
                        "type": "http",
                        "method": "POST",
                        "headers": [],
                        "session": {"subject": job.owner},
                        "path": f"/models/{data['slug']}/jobs/{job_id}",
                        "path_params": {"slug": data["slug"], "job": job_id},
                        "query_string": data["query"].encode("ascii"),
                        "app": self.app,
                        "state": {},
                    }
                )
                resource = await self._job_resource(request)
                if request.state.identity.subject != job.owner:
                    raise HTTPException(403)
                if data.get("is_import"):
                    layout = await self._check_import_job(request, resource, data)
                    job = await self._run_import_step(job, request, resource, layout)
                else:
                    if not self._job_enabled(resource):
                        raise HTTPException(403)
                    await self._bulk_permission(request, resource, data["action"])
                    if data["status"] == "preparing":
                        job = await self._prepare_part(job, request, resource)
                    else:
                        job = await self._run_part(job, request, resource)
                await asyncio.sleep(0)
            if job.payload["status"] in {"changed", "cancelled"} or (
                job.payload.get("is_import")
                and job.payload["status"] == "completed"
                and "retry" not in controls(job.payload)
            ):
                await self._clear_parts(job)
        except (Exception, asyncio.CancelledError) as exc:
            if job and job.payload["worker"] == worker:
                try:
                    # A part can conflict even while we still own the job. Stop
                    # it for immediate recovery. A new owner fences this update.
                    await self._checkpoint(job, status="stopped")
                except (StorageConflict, StorageError):
                    pass  # A persisted, expired lease is also recoverable.
            if isinstance(exc, StorageConflict):
                return
            if isinstance(exc, asyncio.CancelledError):
                raise
            await self._logging.emit(
                "warning", "quite_admin.bulk_job_stopped", error_type=type(exc).__name__
            )
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def _prepare_part(self, job, request, resource):
        # Freeze keys before writes. An action can change the very predicate
        # being traversed. OFFSET on a shrinking result would silently skip rows.
        data = job.payload
        query, _ = await self._job_selection(request, resource)
        after = resource.schema.parse_key(data["after"]) if data["after"] else None
        columns = self._revision_fields(resource) + tuple(
            pk.name for pk in resource.schema.primary_keys if pk.kind == "unsupported"
        )
        window = await self._read(
            resource.adapter.list_window,
            resource.model,
            replace(query, limit=_BATCH, columns=columns),
            after=after,
            before=None,
        )
        prepared = data["prepared"] + len(window.records)
        if (
            not window.records
            or prepared > data["total"]
            or window.has_next != (prepared < data["total"])
        ):
            return await self._checkpoint(job, status="changed")
        rows = [
            [index, resource.schema.record_key(record), self._bulk_revision(resource, record), 0]
            for index, record in enumerate(window.records, data["prepared"] + 1)
        ]
        if any(len(row[1]) > 8192 for row in rows) or rows[-1][1] == data["after"]:
            raise ValueError("Invalid snapshot key.")
        key = f"{part_kind(job)}:{data['prepared']}"
        part = Document(key, part_kind(job), job.owner, {"rows": rows, "attempt": 0})
        previous = await self.storage.get_document(key)
        job = await self._renew_worker(job)
        await self.storage.save_document(
            part, expected_revision=previous.revision if previous else 0
        )
        if window.has_next:
            return await self._checkpoint(job, prepared=prepared, after=rows[-1][1])
        return await self._checkpoint(job, prepared=prepared, after="", query="", status="running")

    async def _run_part(self, job, request, resource):
        data = job.payload
        if data["attempt"] == 1:
            offset = data["succeeded"] + data["failed"]
            part = await self.storage.get_document(f"{part_kind(job)}:{offset}")
        else:
            # Success-only chunks have been removed. Revisit just the failures.
            parts = await self.storage.documents(
                part_kind(job), owner=job.owner, after=data["after"], limit=1
            )
            part = parts[0] if parts else None
        if not part or part.owner != job.owner or part.kind != part_kind(job):
            raise StorageError()
        if part.payload["attempt"] != data["attempt"]:
            failures = []
            for index, token, revision, _ in part.payload["rows"]:
                job, status = await self._run_job_row(job, request, resource, token, revision)
                if status != 200:
                    failures.append([index, token, revision, status])
            # Save the batch outcome first. If interrupted before updating the
            # job counters, recovery can finish that step without executing it again.
            result = {
                "rows": failures,
                "attempt": data["attempt"],
                "succeeded": len(part.payload["rows"]) - len(failures),
            }
            job = await self._renew_worker(job)
            part = await self.storage.save_document(
                replace(part, payload=result), expected_revision=part.revision
            )
        succeeded = data["succeeded"] + part.payload["succeeded"]
        failed = data["failed"] + len(part.payload["rows"])
        status = "completed" if succeeded + failed == data["total"] else "running"
        job = await self._checkpoint(
            job,
            succeeded=succeeded,
            failed=failed,
            status=status,
            after=part.key if data["attempt"] > 1 else "",
        )
        if not part.payload["rows"]:
            await self.storage.delete_document(part.key, expected_revision=part.revision)
        return job

    async def _run_job_row(self, job, request, resource, token, revision):
        name = job.payload["action"]
        request.path_params["key"] = token
        request.state.quite_admin_activity = (resource.slug, name)
        request.state.quite_admin_committed = False
        request.state.quite_admin_activity_details = None
        status = 200
        try:
            action = await self._bulk_permission(request, resource, name)
            record = await self._record(resource, token)
            job = await self._renew_worker(job)
            await self._apply_bulk_record(request, resource, name, action, record, token, revision)
        except StorageConflict:
            raise
        except (AdminError, HTTPException) as exc:
            status = exc.status_code
        except Exception as exc:
            status = 500
            await self._logging.emit(
                "warning",
                "quite_admin.bulk_action_failed",
                collection=resource.slug,
                operation=name,
                error_type=type(exc).__name__,
            )
        finally:
            request.path_params.pop("key", None)
        await self._record_activity(request.scope["state"], status)
        return job, status
