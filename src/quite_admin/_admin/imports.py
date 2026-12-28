"""Bounded spreadsheet edits with an explicit, session-bound preview."""

import hmac
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import cached_property, partial

from anyio import to_thread
from itsdangerous import BadData
from python_multipart.exceptions import FormParserError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from .. import exports
from .._validation import validate_payload
from ..concurrency import CheckedAdapter, StaleRecord, WriteGuard
from ..config import FieldOptions, ModelOptions
from ..errors import AdminError, Conflict, NotFound, ValidationError
from ..storage import StorageConflict, StorageError
from .import_relations import ImportRelationViews, _preview_read_size, _UncertainCreate
from .spreadsheets import read_sheet
from .web import FORM_BODY_LIMIT
from .worker import new_job_id

_PAGE_SIZE = 25
_PREVIEW_LIMIT = 8 * 1024 * 1024
_SPLIT = "Preview too large. Split the file into smaller parts."
_TOOLBAR = {
    "search": "Search rows, keys, fields or values",
    "searchApplied": "Search rows or results",
    "status": "Filter by result",
    "all": "All results",
    "create": "To create",
    "update": "To update",
    "skipped": "Skipped",
    "unchanged": "Unchanged",
    "error": "Errors",
    "saved": "Saved",
    "errorsOnly": "Errors only",
    "previous": "Previous",
    "next": "Next",
    "page": "Page",
    "visible": "Rows {start}–{end} of {total}",
    "empty": "No matching rows",
    "before": "Before",
    "after": "After",
}


@dataclass
class _Row:
    number: int
    label: str = ""
    message: str = ""
    ready: bool = False
    error: bool = False
    creating: bool = False
    skipped: bool = False
    diff: list[tuple[str, str, str]] = field(default_factory=list)

    def browser_row(self, applied):
        if self.error:
            status = "error"
        elif self.skipped:
            status = "skipped"
        elif not self.ready:
            status = "unchanged"
        elif applied:
            status = "saved"
        else:
            status = "create" if self.creating else "update"
        return (self.number, self.label, status, self.message, self.diff)


_FLAGS = {"create", "overwrite", "clear_empty", "create_related"}
_INVALID = "Invalid CSV or XLSX file."
_INTERRUPTED = "Write interrupted. Check the record before importing it again."
_EXPIRED = "Preview expired or invalid. Upload the file again."
_DENIED = "You do not have permission to perform this action."


@dataclass(frozen=True)
class _Layout:
    keys: tuple[str, ...]
    columns: tuple[str, ...]
    relations: list
    can_create: bool
    can_create_related: bool
    _writable: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    @cached_property
    def managed_fields(self):
        return frozenset(link.source for link in self.relations)

    def writable_fields(self, resource, creating):
        # Custom mappings can evaluate permissions per record. Even a plain
        # dict can be updated by an after_write hook between rows.
        options = resource.options
        fields = options.fields
        if (
            type(options) is not ModelOptions
            or type(fields) is not dict
            or any(type(f) is not FieldOptions for f in fields.values())
        ):
            return options.writable_fields(resource.schema, creating)
        cached = self._writable.get(creating)
        if cached is None or cached[0] != fields:
            cached = (fields.copy(), options.writable_fields(resource.schema, creating))
            self._writable[creating] = cached
        return cached[1]

    def check(self, header, flags):
        if ("create" in flags and not self.can_create) or (
            "create_related" in flags and not self.can_create_related
        ):
            raise HTTPException(403, _DENIED)
        if "clear_empty" in flags and "overwrite" not in flags:
            raise HTTPException(422, "Allow updates before clearing fields.")
        if "create_related" in flags and "create" not in flags:
            raise HTTPException(422, "Allow creating new records first.")
        if not (
            len(set(header)) == len(header)
            and set(self.keys) < set(header) <= set(self.keys + self.columns)
        ):
            raise HTTPException(422, "Check the header. Include each column only once.")


def _row_key(resource, values):
    keys = resource.schema.primary_keys
    if all(pk.generated and values.get(f"{resource.slug}.{pk.name}") == "" for pk in keys):
        return None
    key = {}
    for item in keys:
        raw = values.get(f"{resource.slug}.{item.name}")
        if not raw:
            raise ValueError
        key[item.name] = item.parse(raw)
    token = resource.schema.record_key(key)
    if len(token) > 8192:
        raise ValueError
    return token


def _parse_values(resource, layout, values, creating, flags):
    options = resource.options
    fields = options.import_fields
    if creating:
        fields += tuple(pk.name for pk in resource.schema.primary_keys if not pk.generated)
    data = {}
    for name in fields:
        value = values.get(f"{resource.slug}.{name}")
        if value is not None and (value or (not creating and "clear_empty" in flags)):
            data[name] = value
    if type(options) is ModelOptions:
        changes = options._parse_writable_values(
            layout.writable_fields(resource, creating), data, creating, layout.managed_fields
        )
    else:
        changes = options.parse_values(
            resource.schema, data, creating, managed_fields=layout.managed_fields
        )
    schema = options.create_schema if creating else options.update_schema
    changes, payload = validate_payload(schema, changes)
    if changes.keys() != data.keys():
        raise ValidationError(
            {name: "This field is not writable." for name in data.keys() - changes.keys()}
        )
    return changes, payload


class ImportViews(ImportRelationViews):
    @staticmethod
    def _import_messages(gettext):
        return {key: gettext(label) for key, label in _TOOLBAR.items()}

    @staticmethod
    def _import_enabled(resource):
        return bool(resource.options.import_fields) and isinstance(resource.adapter, CheckedAdapter)

    async def _import_allowed(self, request, resource):
        return (
            await self._allowed(request, resource, "list")
            and await self._allowed(request, resource, "view")
            and await self._allowed(request, resource, "edit")
        )

    async def _import_layout(self, request, resource):
        keys = tuple(f"{resource.slug}.{pk.name}" for pk in resource.schema.primary_keys)
        columns = tuple(f"{resource.slug}.{name}" for name in resource.options.import_fields)
        can_create = await self._allowed(request, resource, "create")
        links = (
            await self._import_relations(request, resource)
            if resource.options.import_relations and can_create
            else []
        )
        columns += tuple(name for link in links for name in link.columns)
        if len(keys + columns) > 100 or len(set(keys + columns)) != len(keys + columns):
            raise HTTPException(422, _INVALID)
        return _Layout(keys, columns, links, can_create, any(link.can_create for link in links))

    async def _uploaded_sheet(self, request, layout):
        await self._read_form_body(request)
        try:
            form = await request.form(max_files=1, max_fields=1 + len(_FLAGS), max_part_size=1024)
        except (HTTPException, FormParserError) as exc:
            raise HTTPException(422, "Invalid CSV or XLSX file.") from exc
        try:
            await self._validate_form(request, form)
            upload = form.get("file")
            flags = set(form) - {"__csrf", "file"}
            if (
                not isinstance(upload, UploadFile)
                or not flags <= _FLAGS
                or any(form[name] != "true" for name in flags)
            ):
                raise HTTPException(422, "Invalid CSV or XLSX file.")
            header, sheet = await to_thread.run_sync(
                read_sheet, upload.filename or "", await upload.read()
            )
        finally:
            await form.close()
        layout.check(header, flags)
        if not sheet:
            raise HTTPException(422, "Import between 1 and 10,000 rows of data.")
        return header, sheet, flags

    async def _import(self, request):
        await self._identity(request)
        resource = (await self._request_resources(request)).get(request.path_params["slug"])
        if resource is None:
            raise NotFound("Table not found.")
        if not self._import_enabled(resource) or not await self._import_allowed(request, resource):
            raise HTTPException(403, "You do not have permission to perform this action.")

        layout = await self._import_layout(request, resource)
        if "template" in request.query_params:
            formats = request.query_params.getlist("template")
            if request.method == "POST" or len(formats) != 1 or formats[0] not in exports.FORMATS:
                raise HTTPException(400, "Invalid export format.")
            return await to_thread.run_sync(
                exports.download,
                f"{resource.slug}-template",
                formats[0],
                [*layout.keys, *layout.columns],
                [],
            )

        rows = []
        status = 200
        error = confirmation = None
        related_count = 0
        heading = "Import data"
        if request.method == "POST":
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type == "multipart/form-data":
                try:
                    header, sheet, flags = await self._uploaded_sheet(request, layout)
                except HTTPException as exc:
                    if exc.status_code not in {413, 422}:
                        raise
                    error, status = exc.detail, exc.status_code
                else:
                    rows, confirmation, related_count = await self._preview_import(
                        request, resource, layout, header, sheet, flags
                    )
                    heading = "Preview changes"
            else:
                form = await self._form(request)
                if set(form) != {"__csrf", "__confirmation"}:
                    raise HTTPException(422, "Invalid CSV or XLSX file.")
                plan = await to_thread.run_sync(
                    self._import_confirmation, request, resource, form["__confirmation"]
                )
                layout.check(plan["header"], plan["flags"])
                return await self._start_import_job(request, resource, plan)

        navigation = await self._return_context(request)
        return await self._render_import(
            request,
            resource,
            layout,
            rows,
            heading,
            related_count,
            back_url=navigation[0] if navigation else None,
            confirmation=confirmation,
            status=status,
            error=error,
        )

    async def _render_import(
        self,
        request,
        resource,
        layout,
        rows,
        heading,
        related_count,
        *,
        back_url=None,
        confirmation=None,
        status=200,
        error=None,
        applied=False,
    ):
        path = f"/models/{resource.slug}/actions/import"
        paged = len(rows) > _PAGE_SIZE
        ready = sum(row.ready for row in rows)
        failed = sum(row.error for row in rows)
        skipped = sum(row.skipped for row in rows)
        return await self._render(
            request,
            "quite_admin/import.html",
            resource=resource,
            status=status,
            back_url=back_url or self._url(request, f"/models/{resource.slug}/"),
            import_url=self._navigation_url(request, path, back_url),
            template_urls={
                fmt: self._url(request, f"{path}?template={fmt}") for fmt in exports.FORMATS
            },
            keys=layout.keys,
            columns=layout.columns,
            generated_key=all(pk.generated for pk in resource.schema.primary_keys),
            can_create=layout.can_create,
            can_create_related=layout.can_create_related,
            heading=self.gettext(heading),
            rows=rows,
            page_size=_PAGE_SIZE,
            browser_rows=[row.browser_row(applied) for row in rows] if paged else [],
            browser_messages=self._import_messages(self.gettext),
            trusted_scripts=("imports.js",) if paged else (),
            related_count=related_count,
            ready=ready,
            failed=failed,
            creating_count=sum(row.creating and row.ready for row in rows),
            skipped=skipped,
            unchanged=len(rows) - ready - failed - skipped,
            confirmation=confirmation,
            applied=applied,
            error=error,
        )

    async def _import_record(self, request, resource, token, found=None, *, allow_missing=False):
        request.path_params["key"] = token
        if await self._import_allowed(request, resource):
            try:
                record = await self._record(resource, token) if found is None else found.get(token)
            except NotFound:
                record = None
            if (
                record is None
                and allow_missing
                and not any(pk.generated or pk.foreign_key for pk in resource.schema.primary_keys)
            ):
                return None
            # Do not let a permissive database collation map two keys to one record.
            if record is not None and resource.schema.record_key(record) == token:
                return record
        raise NotFound("Record missing or unavailable")

    def _import_error(self, row, exc):
        row.error = True
        if isinstance(exc, ValidationError):
            fields = ", ".join(exc.errors)
            row.message = (
                self.gettext("Invalid values in {fields}", fields=fields)
                if fields
                else self.gettext(str(exc))
            )
        elif isinstance(exc, HTTPException) and exc.status_code == 422:
            row.message = self.gettext(exc.detail)
        elif isinstance(exc, NotFound):
            row.message = self.gettext("Record missing or unavailable")
        elif isinstance(exc, StaleRecord):
            row.message = self.gettext("Record changed since preview")
        elif isinstance(exc, Conflict):
            row.message = self.gettext("The operation conflicts with a database constraint.")
        else:
            row.message = self.gettext("Unable to complete this action.")

    async def _preview_records(self, request, resource, candidates):
        # Keep custom get() and permission-dependent reads per record. The
        # display page size is independent of the database read size.
        keys = resource.schema.primary_keys
        batch = self._can_batch_import(resource)
        size = _preview_read_size(resource) if batch else _PAGE_SIZE
        for start in range(0, len(candidates), size):
            group = candidates[start : start + size]
            found = None
            if batch:
                remote = keys[0].name
                records = await self._lookup_import_rows(
                    resource,
                    remote,
                    (
                        resource.schema.parse_key(token)[remote]
                        for _, token, _, _ in group
                        if token is not None
                    ),
                )
                if records is not None:
                    found = {resource.schema.record_key(r): r for r in records.values()}
            for row, token, cells, values in group:
                try:
                    record = (
                        None
                        if token is None
                        else await self._import_record(
                            request, resource, token, found, allow_missing=True
                        )
                    )
                except (ValidationError, NotFound, Conflict) as exc:
                    self._import_error(row, exc)
                    continue
                finally:
                    request.path_params.pop("key", None)
                yield row, token, cells, values, record

    async def _preview_import(self, request, resource, layout, header, sheet, flags):
        rows = []
        candidates = []
        accepted = []
        related_creates = set()
        preview_bytes = 0
        # Count normalized keys even on rows with an invalid update.
        for number, cells in sheet:
            row = _Row(number)
            rows.append(row)
            values = dict(zip(header, cells, strict=False))
            try:
                token = _row_key(resource, values)
            except ValueError:
                row.error = True
                row.message = self.gettext("Invalid key")
                continue
            row.label = " · ".join(values[name] for name in layout.keys)
            candidates.append((row, token, cells, values))
        counts = Counter(token for _, token, _, _ in candidates if token is not None)
        valid = []
        for row, token, cells, values in candidates:
            if counts[token] > 1 or len(cells) != len(header):
                row.error = True
                row.message = self.gettext(
                    "Duplicate key" if counts[token] > 1 else "Wrong number of columns"
                )
                continue
            valid.append((row, token, cells, values))
        if layout.relations and "create" in flags:
            # Existing records cannot change links. A supplied generated key
            # always refers to an update, even if the record no longer exists.
            creates = valid
            if any(pk.generated or pk.foreign_key for pk in resource.schema.primary_keys):
                creates = [candidate for candidate in valid if candidate[1] is None]
            layout = replace(
                layout,
                relations=[
                    await self._preview_relation(link, creates) for link in layout.relations
                ],
            )
        async for row, token, cells, values, record in self._preview_records(
            request, resource, valid
        ):
            row.creating = creating = record is None
            if ("create" if creating else "overwrite") not in flags:
                row.skipped = True
                row.message = self.gettext(
                    "New record skipped" if creating else "Existing record skipped"
                )
                continue
            try:
                revision = None if creating else self._bulk_revision(resource, record)
                changes, _, related, digest = await self._import_changes(
                    request, resource, layout, values, token, revision, flags
                )
                writable = layout.writable_fields(resource, creating)
                for name, value in changes.items():
                    if creating or record[name] != value:
                        item = writable[name]
                        row.diff.append(
                            (
                                f"{resource.slug}.{name}",
                                "—" if creating else self._import_value(item, record[name]),
                                self._import_value(item, value),
                            )
                        )
                row.diff.extend(related.diff)
                if not creating and not row.diff:
                    row.message = self.gettext("Unchanged")
                    continue
                for link in related.links:
                    if not link.token:
                        related_creates.add(
                            self._fingerprint((link.relation.target.slug, link.changes))
                        )
                accepted.append((row.number, cells, creating, digest))
                row.ready = True
                row.message = self.gettext("Ready to create" if creating else "Ready to update")
            except (AdminError, HTTPException) as exc:
                self._import_error(row, exc)
            # A small source file can still reference large existing values.
            preview_bytes += sum(len(text.encode()) for change in row.diff for text in change)
            if preview_bytes > _PREVIEW_LIMIT:
                raise HTTPException(413, _SPLIT)
        if not accepted:
            return rows, None, 0
        # Include only the reviewed input cells, never database snapshots or failed rows.
        plan = {
            "table": resource.slug,
            "subject": request.state.identity.subject,
            "session": self._fingerprint(self._csrf(request)),
            "header": header,
            "flags": sorted(flags),
            "rows": accepted,
            "id": new_job_id(),
        }
        confirmation = await to_thread.run_sync(self._import_signer.dumps, plan)
        # Reserve room for the CSRF field and form encoding.
        if len(confirmation) > FORM_BODY_LIMIT - 1024:
            raise HTTPException(413, _SPLIT)
        return rows, confirmation, len(related_creates)

    async def _import_changes(self, request, resource, layout, values, token, revision, flags):
        creating = revision is None
        changes, payload = _parse_values(resource, layout, values, creating, flags)
        if (
            creating
            and token
            and resource.schema.parse_key(token)
            != {pk.name: changes.get(pk.name) for pk in resource.schema.primary_keys}
        ):
            raise ValidationError({"__all__": "Invalid key"})
        related = await self._plan_import_relations(
            request,
            resource,
            layout.relations,
            values,
            creating=creating,
            create_related="create_related" in flags,
        )
        # Bind reviewed content and revision in one digest, including all related targets.
        digest = self._fingerprint((token, revision, changes, related.digest))
        return changes, payload, related, digest

    def _import_value(self, item, value):
        if value is None:
            return self.gettext("None")
        if value == "":
            return self.gettext("Empty string")
        return item.format(value)

    def _import_confirmation(self, request, resource, token):
        try:
            plan = self._import_signer.loads(token, max_age=min(self._revision_max_age, 900))
            if (
                not plan.get("id")
                or plan["table"] != resource.slug
                or plan["subject"] != request.state.identity.subject
                or plan["session"] != self._fingerprint(self._csrf(request))
            ):
                raise BadData("Invalid confirmation")
        except BadData as exc:
            raise HTTPException(400, _EXPIRED) from exc
        return plan

    async def _apply_import_row(self, request, resource, layout, job, row, values, digest):
        creating = row["creating"]
        action = "create" if creating else "edit"
        request.state.quite_admin_activity = (resource.slug, action)
        status = 500
        try:
            token = _row_key(resource, values)
            key = guard = revision = None
            record = {}
            if creating:
                if not await self._import_allowed(request, resource) or not await self._allowed(
                    request, resource, "create"
                ):
                    raise HTTPException(403, _DENIED)
                if (
                    token
                    and await self._import_record(request, resource, token, allow_missing=True)
                    is not None
                ):
                    raise StaleRecord()
                request.path_params.pop("key", None)
            else:
                record = await self._import_record(request, resource, token)
                revision = self._bulk_revision(resource, record)
                guard = WriteGuard(revision, {}, self._revision_fields(resource), self._fingerprint)
                key = resource.schema.parse_key(token)
            changes, payload, related, current = await self._import_changes(
                request, resource, layout, values, token, revision, job.payload["flags"]
            )
            if not hmac.compare_digest(digest, current):
                raise StaleRecord()
            selections = await self._save_import_relations(request, related, job, row)
            await self._perform_write(
                request,
                resource,
                action,
                record,
                changes,
                selections,
                key,
                partial(self._create_for_import, resource, changes, payload, selections)
                if creating
                else partial(
                    self._save_record,
                    resource,
                    changes,
                    payload,
                    selections,
                    key=key,
                    guard=guard,
                ),
                relation_editors=related.editors,
            )
            status = 200
            message = "Created" if creating else "Updated"
        except (StorageConflict, StorageError):
            raise
        except _UncertainCreate:
            status = 409
            message = _INTERRUPTED
            del row["input"]
        except (AdminError, HTTPException) as exc:
            status = exc.status_code
            # Only fixed messages belong in a persistent report. Validation
            # errors and hooks may contain field values or exception details.
            if isinstance(exc, StaleRecord):
                message = "Record changed since preview"
            elif isinstance(exc, NotFound):
                message = "Record missing or unavailable"
            elif isinstance(exc, Conflict):
                message = "The operation conflicts with a database constraint."
            else:
                message = "Unable to complete this action."
        except Exception as exc:
            message = "Unable to complete this action."
            await self._logging.emit(
                "warning",
                "quite_admin.import_failed",
                collection=resource.slug,
                error_type=type(exc).__name__,
            )
        finally:
            await self._record_activity(request.scope["state"], status)
            request.path_params.pop("key", None)
            request.state.quite_admin_activity = None
            request.state.quite_admin_activity_details = None
            request.state.quite_admin_committed = False
        return status, message
