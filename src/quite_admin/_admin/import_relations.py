"""Plan forward links without writing, then materialize approved related records."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from starlette.exceptions import HTTPException
from starlette.requests import Request

from .._validation import validate_payload
from ..activity import sensitive_name
from ..concurrency import StaleRecord
from ..errors import AdminError, NotFound, ValidationError


@dataclass(frozen=True)
class _ImportRelation:
    name: str
    source: str
    columns: tuple[str, ...]
    editor: dict

    @property
    def target(self):
        return self.editor["target"]

    @property
    def can_create(self):
        return len(self.columns) > 2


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

    async def _import_target_revision(self, request, target, token):
        child = _target_request(request, target, token)
        if not await self._can_import_target(child, target):
            raise HTTPException(422, "Invalid related record.")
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
            ids = [values[column] for column in (source, remote) if values.get(column)]
            raw = {
                column.removeprefix(target.slug + "."): values[column]
                for column in columns
                if values.get(column)
            }
            if not ids and not raw:
                if creating and not local.nullable and not local.has_default:
                    raise HTTPException(422, "A related record is required.")
                continue
            if not creating:
                raise HTTPException(422, "Cannot change links to existing records.")
            if ids:
                pk = target.schema.primary_keys[0]
                try:
                    keys = [pk.parse(value) for value in ids]
                    if raw or keys[0] != keys[-1]:
                        raise ValueError
                    token = target.schema.record_key({pk.name: keys[0]})
                except ValueError as exc:
                    raise HTTPException(422, "Invalid related record.") from exc
                revision = await self._import_target_revision(request, target, token)
                links.append(_Link(relation, token, revision, {}))
                diff.append((source, "—", pk.format(keys[0])))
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

    async def _create_import_target(self, request, link):
        target = link.relation.target
        child = _target_request(request, target)
        status = 200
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
                lambda: self._save_record(target, link.changes, link.payload, {}, creating=True),
            )
            return target.schema.record_key(saved)
        except (AdminError, HTTPException) as exc:
            status = exc.status_code
            raise
        except Exception:
            status = 500
            raise
        finally:
            await self._record_activity(child.scope["state"], status)

    async def _save_import_relations(self, request, plan, cache):
        selections = {}
        for link in plan.links:
            target = link.relation.target
            token, revision = link.token, link.revision
            identity = self._fingerprint((target.slug, link.changes)) if not token else None
            if identity is not None and identity not in cache:
                token = await self._create_import_target(request, link)
                # Retain the committed ID even if the permission-checked read
                # fails. Another row must not create that customer a second time.
                cache[identity] = token, None
                revision = await self._import_target_revision(request, target, token)
                cache[identity] = token, revision
            else:
                if identity is not None:
                    token, revision = cache[identity]
                if not revision or revision != await self._import_target_revision(
                    request, target, token
                ):
                    raise StaleRecord()
            selections[link.relation.name] = [target.schema.parse_key(token)]
        return selections
