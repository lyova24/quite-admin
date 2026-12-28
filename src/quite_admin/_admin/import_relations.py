"""Plan forward links without writing, then materialize approved related records."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

from starlette.exceptions import HTTPException
from starlette.requests import Request

from .._validation import validate_payload
from ..activity import sensitive_name
from ..concurrency import StaleRecord
from ..errors import AdminError, Conflict, NotFound, ValidationError
from ..storage import Document, StorageError
from .foreign_keys import lookup_reader, lookup_rows
from .records import RecordViews
from .worker import related_kind


class _UncertainCreate(Conflict):
    """The create call might have committed without returning a record."""


def _preview_read_size(resource):
    # A revision covers the entire record, including fields omitted from the file.
    # Aim for at most 8,192 ordinary fields or about a million declared characters.
    # This is a query sizing heuristic, not a byte limit on database values.
    if resource.options.deferred_fields:
        return 25
    width = 0
    for item in resource.schema.fields:
        if item.multiline or item.kind in {"binary", "json"}:
            return 25
        width += max(128, item.max_length or 0)
    return max(25, min(250, (1024 * 1024) // width))


@dataclass(frozen=True)
class _ImportRelation:
    name: str
    source: str
    columns: tuple[str, ...]
    editor: dict
    preview_revisions: dict[str, str] | None = None

    @property
    def target(self):
        return self.editor["target"]

    @property
    def can_create(self):
        return len(self.columns) > 2

    def parse_key(self, values):
        source, remote, *columns = self.columns
        pk = self.target.schema.primary_keys[0]
        keys = [pk.parse(values[name]) for name in (source, remote) if values.get(name)]
        if not keys or keys[0] != keys[-1] or any(values.get(name) for name in columns):
            raise ValueError
        return keys[0]


@dataclass(frozen=True)
class _Link:
    relation: _ImportRelation
    token: str
    revision: str
    changes: dict
    payload: Any = None


@dataclass(frozen=True)
class _Plan:
    links: list[_Link]
    diff: list[tuple[str, str, str]]
    digest: str

    @property
    def editors(self):
        return tuple({**link.relation.editor, "selected": []} for link in self.links)


def _target_request(request, target, token=None):
    # A target's permission callbacks and hooks need its slug and key, and its
    # audit outcome must not mark the parent as committed if the parent fails.
    params = {"slug": target.slug}
    if token is not None:
        params["key"] = token
    state = {
        **request.scope["state"],
        "quite_admin_activity": (target.slug, "create"),
        "quite_admin_committed": False,
        "quite_admin_activity_details": None,
    }
    return Request({**request.scope, "state": state, "path_params": params})


def _safe_fields(resource):
    blocked = {"unsupported", "password", "binary", "json"}
    fields = resource.schema.by_name
    return {
        item.name
        for item in resource.options.visible_fields(resource.schema)
        if not sensitive_name(item.name)
        and item.kind not in blocked
        and fields[item.name].kind not in blocked
        and not getattr(resource.options.fields.get(item.name), "template", None)
    }


def _parse_target(target, raw):
    try:
        values = target.options.parse_values(target.schema, raw, True)
        values, payload = validate_payload(target.options.create_schema, values)
    except ValidationError as exc:
        raise ValidationError(
            {f"{target.slug}.{name}": error for name, error in exc.errors.items()}
        ) from exc
    if values.keys() != raw.keys():
        raise HTTPException(422, "Invalid related record.")
    return values, payload


class ImportRelationViews:
    def _can_batch_import(self, resource):
        keys = resource.schema.primary_keys
        supports = getattr(type(resource.adapter), "_supports_import_batch", None)
        return (
            len(keys) == 1
            and keys[0].kind in {"integer", "uuid"}
            and resource.options.permission is None
            and getattr(self._record, "__func__", None) is RecordViews._record
            and lookup_reader(resource.adapter) is not None
            and supports is not None
            and supports(resource.adapter, resource.model)
        )

    async def _lookup_import_rows(self, resource, remote, keys):
        try:
            # Load the same objects as get(), including ORM load hooks.
            return await lookup_rows(self._read, resource, remote, None, keys)
        except (ValidationError, NotFound, Conflict):
            # Let the normal row path isolate rejected keys. Timeouts still propagate.
            return None

    async def _preview_relation(self, relation, candidates):
        """Retain only the version of each distinct target for this preview."""
        target = relation.target
        pk = target.schema.primary_keys[0]
        if (
            not self._can_batch_import(target)
            or pk.parser is not None
            or pk.formatter is not None
            or getattr(self._can_import_target, "__func__", None)
            is not ImportRelationViews._can_import_target
        ):
            return relation

        source, remote = relation.columns[:2]
        keys = set()
        for _, _, _, values in candidates:
            if not (values.get(source) or values.get(remote)):
                continue
            try:
                keys.add(relation.parse_key(values))
            except ValueError:
                # The normal per-row path reports invalid and conflicting keys.
                continue

        revisions = {}
        ids = list(keys)
        size = _preview_read_size(target)
        for start in range(0, len(ids), size):
            records = await self._lookup_import_rows(target, pk.name, ids[start : start + size])
            if records is None:
                return relation
            for record in records.values():
                token = target.schema.record_key(record)
                revisions[token] = self._bulk_revision(target, record)
        return replace(relation, preview_revisions=revisions)

    async def _can_import_target(self, child, target):
        return await self._allowed(child, target, "list") and await self._allowed(
            child, target, "view"
        )

    async def _import_relations(self, request, resource):
        configured = resource.options.import_relations
        if not configured or not await self._allowed(request, resource, "create"):
            return []
        allowed = _safe_fields(resource)
        result = []
        for editor in await self._available_relations(request, resource, creating=True):
            relation, target = editor["relation"], editor["target"]
            pk = target.schema.primary_keys
            if (
                relation.name not in configured
                or not editor["editable"]
                or relation.kind not in {"many_to_one", "one_to_one"}
                or relation.mutates_target
                or relation.through is not None
                or target.slug == resource.slug
                or len(relation.source_fields) != 1
                or len(pk) != 1
                or relation.target_key_fields != (pk[0].name,)
            ):
                continue
            source = relation.source_fields[0]
            local = resource.schema.by_name[source]
            visible = _safe_fields(target)
            if (
                source not in allowed
                or not local.foreign_key
                or local.primary_key
                or pk[0].name not in visible
            ):
                continue
            child = _target_request(request, target)
            if not await self._can_import_target(child, target):
                continue
            columns = [f"{resource.slug}.{source}", f"{target.slug}.{pk[0].name}"]
            if await self._allowed(child, target, "create"):
                writable = target.options.writable_fields(target.schema, True)
                names = [
                    name
                    for name in configured[relation.name]
                    if name in visible
                    and name in writable
                    and not writable[name].primary_key
                    and not writable[name].foreign_key
                ]
                if all(
                    name in names or field.has_default or field.nullable
                    for name, field in writable.items()
                ):
                    columns.extend(f"{target.slug}.{name}" for name in names)
            result.append(_ImportRelation(relation.name, source, tuple(columns), editor))
        # Two links to the same table would give the same qualified key
        # column two meanings. Never guess which target the file refers to.
        uses = Counter(name for item in result for name in item.columns)
        return [item for item in result if all(uses[name] == 1 for name in item.columns)]

    async def _import_target_revision(self, request, target, token, preview_revisions=None):
        child = _target_request(request, target, token)
        if not await self._can_import_target(child, target):
            raise HTTPException(422, "Invalid related record.")
        if preview_revisions is not None:
            if token not in preview_revisions:
                raise HTTPException(422, "Invalid related record.")
            return preview_revisions[token]
        try:
            record = await self._record(target, token)
        except NotFound as exc:
            raise HTTPException(422, "Invalid related record.") from exc
        if target.schema.record_key(record) != token:
            raise HTTPException(422, "Invalid related record.")
        return self._bulk_revision(target, record)

    async def _plan_import_relations(
        self, request, resource, relations, values, *, creating, create_related
    ):
        links = []
        diff = []
        for relation in relations:
            target = relation.target
            source, remote, *columns = relation.columns
            local = resource.schema.by_name[relation.source]
            has_key = values.get(source) or values.get(remote)
            raw = {
                column.removeprefix(target.slug + "."): values[column]
                for column in columns
                if values.get(column)
            }
            if not has_key and not raw:
                if creating and not local.nullable and not local.has_default:
                    raise HTTPException(422, "A related record is required.")
                continue
            if not creating:
                raise HTTPException(422, "Cannot change links to existing records.")
            if has_key:
                pk = target.schema.primary_keys[0]
                try:
                    key = relation.parse_key(values)
                    token = target.schema.record_key({pk.name: key})
                except ValueError as exc:
                    raise HTTPException(422, "Invalid related record.") from exc
                revision = await self._import_target_revision(
                    request, target, token, relation.preview_revisions
                )
                links.append(_Link(relation, token, revision, {}))
                diff.append((source, "—", pk.format(key)))
            else:
                if not create_related or not relation.can_create:
                    raise HTTPException(422, "Allow creating related records first.")
                changes, payload = _parse_target(target, raw)
                links.append(_Link(relation, "", "", changes, payload))
                diff.append((source, "—", self.gettext("Create record")))
                fields = target.options.writable_fields(target.schema, True)
                for name, value in changes.items():
                    diff.append(
                        (f"{target.slug}.{name}", "—", self._import_value(fields[name], value))
                    )
        digest = self._fingerprint(
            [
                (
                    link.relation.name,
                    link.relation.source,
                    link.relation.target.slug,
                    link.token,
                    link.revision,
                    link.changes,
                )
                for link in links
            ]
        )
        return _Plan(links, diff, digest)

    async def _create_for_import(self, resource, values, payload, selections):
        # A connection or service can fail after committing an INSERT. Known
        # rejections are safe to retry, an unknown outcome is not.
        try:
            return await self._save_record(resource, values, payload, selections, creating=True)
        except (Conflict, ValidationError, NotFound):
            raise
        except Exception as exc:
            raise _UncertainCreate() from exc

    async def _create_import_target(self, request, link, reservation):
        target = link.relation.target
        child = _target_request(request, target)
        status = 500

        async def create():
            # Reserve only after permission checks and before_write hooks pass.
            nonlocal reservation
            reservation = await self.storage.save_document(reservation)
            try:
                return await self._create_for_import(target, link.changes, link.payload, {})
            except _UncertainCreate:
                raise
            except AdminError:
                await self.storage.delete_document(
                    reservation.key, expected_revision=reservation.revision
                )
                raise

        try:
            if not await self._can_import_target(child, target) or not await self._allowed(
                child, target, "create"
            ):
                raise HTTPException(422, "Invalid related record.")
            saved = await self._perform_write(
                child,
                target,
                "create",
                {},
                link.changes,
                {},
                None,
                create,
            )
            status = 200
            return target.schema.record_key(saved), reservation
        except (AdminError, HTTPException) as exc:
            status = exc.status_code
            raise
        finally:
            await self._record_activity(child.scope["state"], status)

    async def _materialize_import_target(self, request, link, job, row):
        # A target can occur in multiple batches, on either side of a restart.
        target = link.relation.target
        identity = self._fingerprint((target.slug, link.changes))
        kind = related_kind(job)
        key = f"{kind}:{identity}"
        saved = await self.storage.get_document(key)
        if saved:
            if saved.owner != job.owner or saved.kind != kind:
                raise StorageError()
            token = saved.payload.get("token")
            if not token:
                raise _UncertainCreate()
            if saved.payload["revision"] != await self._import_target_revision(
                request, target, token
            ):
                raise StaleRecord()
            return token

        # Reserve before creating. If interrupted after INSERT, never guess
        # whether a matching customer is safe to create again or to link.
        token, reserved = await self._create_import_target(
            request, link, Document(key, kind, job.owner, {})
        )
        row["related"] = row.get("related", 0) + 1
        revision = await self._import_target_revision(request, target, token)
        await self.storage.save_document(
            replace(reserved, payload={"token": token, "revision": revision}),
            expected_revision=reserved.revision,
        )
        return token

    async def _save_import_relations(self, request, plan, job, row):
        selections = {}
        for link in plan.links:
            target = link.relation.target
            token = link.token
            if not token:
                token = await self._materialize_import_target(request, link, job, row)
            elif link.revision != await self._import_target_revision(request, target, token):
                raise StaleRecord()
            selections[link.relation.name] = [target.schema.parse_key(token)]
        return selections
