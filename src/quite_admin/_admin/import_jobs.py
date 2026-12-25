"""Persist confirmed spreadsheets and checkpoint their writes in the job worker."""

from __future__ import annotations

import json
from base64 import b64decode, b64encode
from dataclasses import replace
from functools import partial

from anyio import to_thread
from starlette.exceptions import HTTPException

from ..errors import NotFound
from ..storage import MAX_DOCUMENT_BYTES, Document, StorageError
from .imports import _DENIED, _INTERRUPTED, _SPLIT, _Row
from .worker import _BATCH, part_kind

_SOURCE_SALT = "quite-admin-import-input"


def _batch_rows(items):
    # JSON escaping can expand control characters sixfold. Base64 bounds the
    # expansion even when one batch contains the sheet's entire text budget.
    return [
        {
            "number": number,
            "creating": creating,
            "input": [[b64encode(cell.encode()).decode("ascii") for cell in cells], digest],
        }
        for number, cells, creating, digest in items
    ]


class ImportJobs:
    async def _start_import_job(self, request, resource, plan):
        # One atomic store write in the confirmation request, regardless of row count.
        # Keep only approved cells, without the file, CSRF binding or browser token.
        await self._storage_ready()
        navigation = await self._return_context(request)
        source = await to_thread.run_sync(
            partial(self._import_signer.dumps, plan["rows"], salt=_SOURCE_SALT)
        )
        options = {
            "is_import": True,
            "query": "",
            "header": plan["header"],
            "flags": plan["flags"],
            "source": source,
            "back_url": navigation[0] if navigation else None,
            "uncertain": 0,
        }
        # Leave space for the worker lease, counters and job metadata.
        if len(json.dumps(options, ensure_ascii=False).encode()) > MAX_DOCUMENT_BYTES - 2048:
            raise HTTPException(413, _SPLIT)
        return await self._enqueue_job(request, resource, plan["id"], len(plan["rows"]), **options)

    async def _check_import_job(self, request, resource, data):
        if not self._import_enabled(resource) or not await self._import_allowed(request, resource):
            raise HTTPException(403, _DENIED)
        layout = await self._import_layout(request, resource)
        layout.check(data["header"], data["flags"])
        return layout

    async def _prepare_import(self, job):
        data = job.payload
        rows = await to_thread.run_sync(
            partial(self._import_signer.loads, data["source"], salt=_SOURCE_SALT)
        )
        kind = part_kind(job)
        # Preparing doesn't touch application tables. Reuse chunks persisted
        # before a restart and discard the compressed source once all are ready.
        for offset in range(data["prepared"], len(rows), _BATCH):
            job = await self._renew_worker(job)
            key = f"{kind}:{offset}"
            if not await self.storage.get_document(key):
                batch = _batch_rows(rows[offset : offset + _BATCH])
                await self.storage.save_document(Document(key, kind, job.owner, {"rows": batch}))
            prepared = offset + _BATCH
            if prepared < len(rows) and prepared % (20 * _BATCH) == 0:
                job = await self._checkpoint(job, prepared=prepared)
                if job.payload["status"] != "preparing":
                    return job
        return await self._checkpoint(job, prepared=len(rows), source="", status="running")

    async def _import_part(self, job, offset):
        kind = part_kind(job)
        part = await self.storage.get_document(f"{kind}:{offset}")
        if not part or part.owner != job.owner or part.kind != kind:
            raise StorageError()
        return part

    async def _run_import_step(self, job, request, resource, layout):
        data = job.payload
        if data["status"] == "preparing":
            return await self._prepare_import(job)

        offset = int(data["after"] or 0)
        part = await self._import_part(job, offset)
        rows = part.payload["rows"]
        attempt = data["attempt"]
        dirty = False
        for row in rows:
            if "input" not in row:
                continue
            if row.get("attempt") == attempt:
                if "status" not in row:
                    # An interrupted INSERT may already have committed outside
                    # the job store. Never issue that write a second time.
                    row.update(status=409, message=_INTERRUPTED)
                    del row["input"]
                    dirty = True
                continue
            job = await self._renew_worker(job)
            # One CAS acknowledges the previous outcome and marks the next row
            # in flight. Its absence of status survives a process or network loss.
            row.update(attempt=attempt)
            row.pop("status", None)
            part = await self.storage.save_document(
                replace(part, payload={"rows": rows}), expected_revision=part.revision
            )
            cells, digest = row["input"]
            values = dict(zip(data["header"], (b64decode(c).decode() for c in cells), strict=True))
            status, message = await self._apply_import_row(
                request, resource, layout, job, row, values, digest
            )
            row.update(status=status, message=message)
            if status == 200:
                del row["input"]
            dirty = True

        if dirty:
            await self.storage.save_document(
                replace(part, payload={"rows": rows}), expected_revision=part.revision
            )
        # The persisted results are also the recovery log if the process
        # exits before this checkpoint. Count successes only once per attempt.
        succeeded = data["succeeded"] + sum(
            row["status"] == 200 and row["attempt"] == attempt for row in rows
        )
        failed = data["failed"] + sum(row["status"] != 200 and "input" in row for row in rows)
        uncertain = sum(
            row["status"] != 200 and "input" not in row and row["attempt"] == attempt
            for row in rows
        )
        offset += len(rows)
        return await self._checkpoint(
            job,
            status="completed" if offset == data["total"] else "running",
            after=str(offset),
            succeeded=succeeded,
            failed=failed + uncertain,
            uncertain=data["uncertain"] + uncertain,
        )

    async def _import_outcomes(self, job):
        # A concurrent retry changes the job revision before it starts updating
        # chunks. Validate a bounded, value-free snapshot before sending headers.
        outcomes = []
        try:
            for offset in range(0, job.payload["total"], _BATCH):
                part = await self._import_part(job, offset)
                for row in part.payload["rows"]:
                    if "status" in row:
                        outcomes.append(
                            (row["number"], row["status"], row["message"], row.get("related", 0))
                        )
            latest = await self.storage.get_document(job.key)
        except StorageError as exc:
            raise HTTPException(503, "The admin storage is unavailable.") from exc
        if not latest or latest.revision != job.revision or len(outcomes) != job.payload["total"]:
            raise HTTPException(409, "This job has changed. Refresh and try again.")
        return outcomes

    async def _job_results(self, request):
        resource = await self._job_resource(request)
        job = await self._own_job(request, resource)
        data = job.payload
        if not data.get("is_import") or data["status"] != "completed":
            raise NotFound("Background job not found.")
        rows = []
        related = 0
        for number, status, message, created in await self._import_outcomes(job):
            related += created
            rows.append(
                _Row(
                    number,
                    message=self.gettext(message),
                    ready=status == 200,
                    error=status != 200,
                )
            )
        return await self._render_import(
            request,
            resource,
            await self._import_layout(request, resource),
            rows,
            "Import results",
            related,
            back_url=data["back_url"],
            applied=True,
        )
