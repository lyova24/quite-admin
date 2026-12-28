"""Persist confirmed spreadsheets and checkpoint their writes in the job worker."""

from __future__ import annotations

import json
from base64 import b64decode, b64encode
from dataclasses import replace
from functools import partial

from anyio import to_thread
from starlette.exceptions import HTTPException

from ..errors import NotFound
from ..storage import MAX_DOCUMENT_BYTES, Document, StorageConflict, StorageError
from .imports import _DENIED, _INTERRUPTED, _SPLIT, _Row
from .worker import _BATCH, part_kind

_SOURCE_SALT = "quite-admin-import-input"


def _batch_rows(items):
    # JSON escaping can expand control characters sixfold. Base64 bounds the
    # expansion even when one batch contains the sheet's entire text budget.
    rows, inputs = [], []
    for number, cells, creating, digest in items:
        rows.append({"number": number, "creating": creating, "input": True})
        inputs.append([[b64encode(cell.encode()).decode("ascii") for cell in cells], digest])
    return rows, inputs


def _rows(part):
    # Old jobs stored the approved cells inline, including jobs awaiting a retry.
    return part.payload["rows"] if "rows" in part.payload else part.payload["progress"]


def _input_key(part):
    key = part.key + ":input"
    return f"{key}:{part.payload['slot']}" if "slot" in part.payload else key


class ImportJobs:
    async def _import_document(self, job, key):
        document = await self.storage.get_document(key)
        if document and (document.owner != job.owner or document.kind != part_kind(job)):
            raise StorageError()
        return document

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

    async def _reserve_import_part(self, job, key, progress):
        # Each worker creates its own empty slot exactly once. Even after
        # deletion, a delayed insert cannot reuse a different worker's key
        # and make that worker's expired revision valid again.
        kind = part_kind(job)
        slot = job.payload["worker"]
        source = await self.storage.save_document(
            Document(f"{key}:input:{slot}", kind, job.owner, {})
        )
        try:
            job = await self._renew_worker(job)
            part = await self.storage.save_document(
                Document(key, kind, job.owner, {"progress": progress, "slot": slot})
            )
        except StorageConflict:
            # A store retry after a lost reply can conflict with our own insert.
            # Keep the slot if the durable progress document points to it.
            part = await self._import_document(job, key)
            if not part or part.payload.get("slot") != slot:
                await self.storage.delete_document(source.key, expected_revision=source.revision)
            if not part:
                raise
            source = None
        return job, part, source

    async def _prepare_import_part(self, job, offset, items):
        key = f"{part_kind(job)}:{offset}"
        part = await self._import_document(job, key)
        progress, inputs = _batch_rows(items)
        source = None
        if not part:
            job, part, source = await self._reserve_import_part(job, key, progress)
        if "slot" not in part.payload:
            # Earlier layouts only published a part after its inputs were durable.
            return job
        job = await self._renew_worker(job)
        if part.payload["progress"] != progress:
            raise StorageConflict()
        if source is None:
            source = await self._import_document(job, _input_key(part))
        if not source:
            raise StorageError()
        payload = {"inputs": inputs}
        if not source.payload:
            try:
                await self.storage.save_document(
                    replace(source, payload=payload), expected_revision=source.revision
                )
            except StorageConflict:
                # A previous worker may have completed the same update.
                source = await self._import_document(job, source.key)
            else:
                return job
        if not source or source.payload != payload:
            raise StorageConflict()
        return job

    async def _prepare_import(self, job):
        data = job.payload
        rows = await to_thread.run_sync(
            partial(self._import_signer.loads, data["source"], salt=_SOURCE_SALT)
        )
        # Preparing doesn't touch application tables. Reuse chunks persisted
        # before a restart and discard the compressed source once all are ready.
        for offset in range(data["prepared"], len(rows), _BATCH):
            job = await self._renew_worker(job)
            job = await self._prepare_import_part(job, offset, rows[offset : offset + _BATCH])
            prepared = offset + _BATCH
            if prepared < len(rows) and prepared % (20 * _BATCH) == 0:
                job = await self._checkpoint(job, prepared=prepared)
                if job.payload["status"] != "preparing":
                    return job
        return await self._checkpoint(job, prepared=len(rows), source="", status="running")

    async def _import_part(self, job, offset):
        part = await self._import_document(job, f"{part_kind(job)}:{offset}")
        if not part:
            raise StorageError()
        return part

    async def _import_inputs(self, job, part, rows):
        if "rows" in part.payload:
            return None, [row.get("input") for row in rows]
        source = await self._import_document(job, _input_key(part))
        inputs = source.payload["inputs"] if source else [None] * len(rows)
        if len(inputs) != len(rows) or any(
            "input" in row and value is None for row, value in zip(rows, inputs, strict=True)
        ):
            raise StorageError()
        return source, inputs

    async def _trim_import_inputs(self, job, source, rows):
        inputs = source.payload["inputs"]
        remaining = [
            value if "input" in row else None for row, value in zip(rows, inputs, strict=True)
        ]
        if remaining == inputs:
            return
        try:
            if not any(remaining):
                await self.storage.delete_document(source.key, expected_revision=source.revision)
            else:
                await self.storage.save_document(
                    replace(source, payload={"inputs": remaining}),
                    expected_revision=source.revision,
                )
        except StorageConflict:
            # A superseded worker can finish the same cleanup concurrently.
            current = await self._import_document(job, source.key)
            if current and current.payload.get("inputs") != remaining:
                raise
            if not current and any(remaining):
                raise

    async def _run_import_step(self, job, request, resource, layout):
        data = job.payload
        if data["status"] == "preparing":
            return await self._prepare_import(job)

        offset = int(data["after"] or 0)
        part = await self._import_part(job, offset)
        rows = _rows(part)
        source, inputs = await self._import_inputs(job, part, rows)
        # The store may return a detached snapshot. Keep mutating the same
        # payload for both formats while advancing the CAS revision separately.
        payload = part.payload
        attempt = data["attempt"]
        dirty = False
        for row, original in zip(rows, inputs, strict=True):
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
                replace(part, payload=payload), expected_revision=part.revision
            )
            cells, digest = original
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
                replace(part, payload=payload), expected_revision=part.revision
            )
        # Once the outcomes are durable, discard all but retryable inputs in
        # one write. Repeat this step even after a crash before the checkpoint.
        if source:
            job = await self._renew_worker(job)
            await self._trim_import_inputs(job, source, rows)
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
                for row in _rows(part):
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
