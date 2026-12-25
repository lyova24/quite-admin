"""Owner-scoped background actions over a filtered list."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlencode

from itsdangerous import BadData
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, StreamingResponse

from .. import filters
from ..errors import NotFound
from ..pagination import WindowAdapter
from ..storage import Document, StorageConflict, StorageError
from .import_jobs import ImportJobs
from .worker import JobWorker, controls, job_key, job_status, new_job_id, part_kind, save_state


def _kind(slug):
    return "bulk-job:" + hashlib.sha256(slug.encode()).hexdigest()


def _job_id(value):
    if not re.fullmatch("[0-9a-f]{32}", value):
        raise NotFound("Background job not found.")
    return value


class JobViews(JobWorker, ImportJobs):
    def _job_enabled(self, resource):
        if not resource.options.bulk_all or not isinstance(resource.adapter, WindowAdapter):
            return False
        # A wrapper that restricts list() must explicitly opt its window reader
        # into the same row policy. Never inherit a native, unrestricted read.
        adapter = resource.adapter
        cls = type(adapter)
        native = getattr(cls, "_native_reads", None)
        return (
            native is None
            or getattr(adapter.list, "__func__", None) is native[1]
            or ("list_window" in cls.__dict__ and "_native_reads" not in cls.__dict__)
            or "list_window" in getattr(adapter, "__dict__", {})
        )

    async def _job_resource(self, request):
        await self._identity(request)
        resource = (await self._request_resources(request)).get(request.path_params["slug"])
        if resource is None or not (self._job_enabled(resource) or self._import_enabled(resource)):
            raise NotFound("Background job not found.")
        if not await self._allowed(request, resource, "list"):
            raise HTTPException(403, "Permission denied.")
        if not self.history_enabled:
            await self._storage_ready()
        return resource

    async def _job_selection(self, request, resource):
        fields = resource.options.visible_fields(resource.schema)
        query, _, _, errors, active = await self._list_selection(request, resource, fields)
        if (
            errors
            or (query.search and not query.search_fields)
            or len(request.query_params.getlist("q")) > 1
        ):
            raise HTTPException(422, "Invalid job selection.")
        criteria = [self.gettext("Search") + " · " + query.search] if query.search else []
        _, chips = filters.presentation((), (), active, self.gettext)
        criteria.extend(item["label"] for item in chips)
        return query, criteria

    async def _render_jobs(self, request, resource, **context):
        return await self._render(
            request,
            "quite_admin/jobs.html",
            resource=resource,
            back_url=self._bulk_back_url(request, resource)
            if "confirmation" in context
            else self._url(request, f"/models/{resource.slug}/"),
            jobs_url=self._url(request, f"/models/{resource.slug}/jobs"),
            **context,
        )

    async def _job_start(self, request):
        resource = await self._job_resource(request)
        if not self._job_enabled(resource):
            raise NotFound("Background job not found.")
        form = await self._form(request, multi_fields=frozenset({"keys"}))
        params = request.query_params
        selection = urlencode(
            [
                (key, value)
                for key, value in params.multi_items()
                if key == "q" or key.startswith(("r.", "f."))
            ]
        )
        if len(selection) > 65536 or any(
            key not in {"q", "page", "limit", "sort", "direction", "after", "before"}
            and not key.startswith(("r.", "f."))
            for key in params
        ):
            raise HTTPException(422, "Invalid job selection.")
        subject = request.state.identity.subject
        binding = self._fingerprint([resource.slug, subject, self._csrf(request), selection])
        confirm = "__confirmation" in form
        if confirm:
            try:
                if set(form) != {"__csrf", "__confirmation"} or len(form["__confirmation"]) > 16384:
                    raise BadData("Invalid selection")
                data = self._job_signer.loads(form["__confirmation"], max_age=900)
                if data["binding"] != binding:
                    raise BadData("Invalid selection")
                name = data["action"]
            except (BadData, KeyError, TypeError) as exc:
                raise HTTPException(
                    400, "The bulk confirmation expired or is invalid. Select records again."
                ) from exc
        else:
            if set(form) - {"__csrf", "action", "keys"} or "action" not in form:
                raise HTTPException(422, "Invalid job selection.")
            name = form["action"]
        action = await self._bulk_permission(request, resource, name)
        query, criteria = await self._job_selection(request, resource)
        if not confirm:
            page = await self._read(
                resource.adapter.list,
                resource.model,
                replace(
                    query, limit=1, columns=tuple(k.name for k in resource.schema.primary_keys)
                ),
            )
            if not page.total:
                raise HTTPException(422, "No matching records.")
            token = self._job_signer.dumps(
                {
                    "binding": binding,
                    "action": name,
                    "total": page.total,
                    "id": new_job_id(),
                }
            )
            return await self._render_jobs(
                request,
                resource,
                confirmation=token,
                total=page.total,
                criteria=criteria,
                bulk_label=action.label if action else self.gettext("Delete selected records"),
                deleting=action is None,
            )
        return await self._enqueue_job(
            request, resource, data["id"], data["total"], action=name, query=selection
        )

    async def _enqueue_job(self, request, resource, identifier, total, **options):
        job = Document(
            job_key(identifier),
            _kind(resource.slug),
            request.state.identity.subject,
            {
                **options,
                "id": identifier,
                "slug": resource.slug,
                "created": datetime.now(UTC).isoformat(timespec="seconds"),
                "total": total,
                "prepared": 0,
                "failed": 0,
                "succeeded": 0,
                "status": "preparing",
                "pending": "",
                "after": "",
                "attempt": 1,
                "worker": "",
            },
            revision=0,
        )
        try:
            # expected_revision=0 atomically consumes this signed preview, even
            # when two workers receive the same confirmation concurrently.
            job = await save_state(self.storage, job)
        except StorageConflict as exc:
            if options.get("is_import"):
                raise HTTPException(
                    400, "Preview expired or invalid. Upload the file again."
                ) from exc
            raise HTTPException(409, "This job has changed. Refresh and try again.") from exc
        except StorageError as exc:
            raise HTTPException(503, "The admin storage is unavailable.") from exc
        await self._dispatch_job(job)
        return self._redirect(request, f"/models/{resource.slug}/jobs/{identifier}")

    async def _own_job(self, request, resource):
        key = job_key(_job_id(request.path_params["job"]))
        job = await self.storage.get_document(key)
        if (
            not job
            or job.kind != _kind(resource.slug)
            or job.owner != request.state.identity.subject
        ):
            raise NotFound("Background job not found.")
        if job.payload.get("is_import"):
            if not self._import_enabled(resource) or not await self._import_allowed(
                request, resource
            ):
                raise HTTPException(403, "Permission denied.")
        elif not self._job_enabled(resource):
            raise NotFound("Background job not found.")
        return job

    def _job_summary(self, request, resource, job, labels):
        data = job.payload
        return {
            **{
                name: data[name]
                for name in ("id", "created", "total", "prepared", "failed", "succeeded")
            },
            "url": self._url(request, f"/models/{resource.slug}/jobs/{data['id']}"),
            "is_import": data.get("is_import", False),
            "uncertain": data.get("uncertain", 0),
            "label": self.gettext("Data import")
            if data.get("is_import")
            else labels.get(data["action"], self.gettext("Bulk actions")),
            "controls": controls(data),
            "status": job_status(data),
            "pending": data["pending"] if job_status(data) != "stopped" else "",
        }

    async def _jobs(self, request):
        resource = await self._job_resource(request)
        after = request.query_params.get("after", "")
        # Built-in stores can display the newest jobs first. An existing
        # custom AdminStore can still use its usual document order and cursor.
        read = getattr(self.storage, "_recent_documents", self.storage.documents)
        jobs = await read(
            _kind(resource.slug),
            owner=request.state.identity.subject,
            after=job_key(_job_id(after)) if after else "",
            limit=26,
        )
        labels = {
            item["slug"]: item["label"] for item in await self._bulk_choices(request, resource)
        }
        can_import = self._import_enabled(resource) and await self._import_allowed(
            request, resource
        )
        bulk_all = self._job_enabled(resource)
        summaries = [
            self._job_summary(request, resource, job, labels)
            for job in jobs[:25]
            if (can_import if job.payload.get("is_import") else bulk_all)
        ]
        next_url = None
        if len(jobs) > 25:
            next_url = self._url(
                request, f"/models/{resource.slug}/jobs?after={jobs[24].payload['id']}"
            )
        return await self._render_jobs(
            request,
            resource,
            jobs=summaries,
            next_url=next_url,
            can_import=can_import,
            bulk_all=bulk_all,
        )

    async def _job_view(self, request):
        resource = await self._job_resource(request)
        job = await self._own_job(request, resource)
        if request.method == "POST":
            form = await self._form(request)
            if set(form) != {"__csrf", "command"}:
                raise HTTPException(422, "Invalid job selection.")
            command = form["command"]
            if command in {"resume", "retry"}:
                if job.payload.get("is_import"):
                    await self._check_import_job(request, resource, job.payload)
                else:
                    await self._bulk_permission(request, resource, job.payload["action"])
            try:
                await self._control_job(job, command)
            except StorageConflict as exc:
                raise HTTPException(409, "This job has changed. Refresh and try again.") from exc
            return self._redirect(request, f"/models/{resource.slug}/jobs/{job.payload['id']}")
        labels = {
            item["slug"]: item["label"] for item in await self._bulk_choices(request, resource)
        }
        summary = self._job_summary(request, resource, job, labels)
        if request.headers.get("X-Quite-Admin-Job") in {"1", "progress"}:
            request.state.quite_admin_read_only_session = True
        if request.headers.get("X-Quite-Admin-Job") == "1":
            return JSONResponse(summary)
        return await self._render_jobs(request, resource, job=summary, trusted_scripts=("jobs.js",))

    async def _job_errors(self, request):
        resource = await self._job_resource(request)
        job = await self._own_job(request, resource)
        if not job.payload["failed"] or job_status(job.payload) != "completed":
            raise NotFound("Background job not found.")
        outcomes = await self._import_outcomes(job) if job.payload.get("is_import") else None

        async def rows():
            yield b"row,status\r\n"
            if outcomes is not None:
                for number, status, _, _ in outcomes:
                    if status != 200:
                        yield f"{int(number)},{int(status)}\r\n".encode()
                return
            after = ""
            while parts := await self.storage.documents(
                part_kind(job), owner=job.owner, after=after, limit=10
            ):
                for part in parts:
                    for index, _, _, status in part.payload["rows"]:
                        yield f"{int(index)},{int(status)}\r\n".encode()
                after = parts[-1].key

        return StreamingResponse(
            rows(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="errors.csv"'},
        )
