"""Permission-aware relationship editors and pickers."""

from __future__ import annotations

import inspect
import json
from urllib.parse import urlencode

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from ..config import FieldOptions
from ..errors import AdminError, NotFound, ValidationError
from ..relations import RelationAdapter
from ..schema import Filter, Query
from .foreign_keys import lookup_reader, lookup_rows


class RelationViews:
    def _relation_label_options(self, resource, relation, target):
        labels = {
            resource.options.fields.get(name, FieldOptions()).relation_label
            for name in relation.source_fields
        } - {None}
        visible = {item.name: item for item in target.options.visible_fields(target.schema)}
        return {
            "label_configured": bool(labels),
            "display_row": target._row_formatter(visible),
            "label_field": visible.get(next(iter(labels))) if len(labels) == 1 else None,
            "identity_fields": tuple(
                field for field in target.schema.primary_keys if field.name in visible
            ),
        }

    def _related_identity(self, editor, record):
        return " · ".join(field.format(record[field.name]) for field in editor["identity_fields"])

    def _related_label(self, editor, record):
        target = editor["target"]
        if not editor["label_configured"]:
            return editor["display_row"](record).label
        field = editor["label_field"]
        if field is not None and record.get(field.name) is not None:
            return field.format(record[field.name])[:200]
        return self._related_identity(editor, record)[:200] or target.label

    def _picker_projection(self, editor, names=()):
        field = editor["label_field"]
        return editor["target"]._projection(
            (*names, *((field.name,) if field else ())), labels=not editor["label_configured"]
        )

    async def _list_relation_filters(self, request, resource):
        if not getattr(resource.adapter, "supports_related_filters", False):
            return []
        editors = await self._available_relations(
            request, resource, creating=False, allow_edit=False
        )
        for editor in editors:
            editor.update(
                {
                    "selected": [],
                    "choices": [],
                    "multiple": False,
                    "label_configured": False,
                    "label_field": None,
                    "endpoint": self._url(
                        request,
                        f"/models/{resource.slug}/relationships/{editor['relation'].name}/options",
                    )
                    + "?purpose=filter",
                }
            )
        return editors

    async def _available_relations(self, request, resource, *, creating, allow_edit=True):
        if not isinstance(resource.adapter, RelationAdapter):
            return []
        relations = resource.adapter.relations(resource.model)
        if inspect.isawaitable(relations):
            relations = await relations
        relations = tuple(relations)
        names = {relation.name for relation in relations}
        configured = set(resource.options.relations or ()) | set(
            resource.options.readonly_relations
        )
        if configured - names:
            raise ValueError(
                "Unknown relationship configuration: " + ", ".join(sorted(configured - names))
            )
        targets = {
            (id(item.adapter), id(item.model)): item
            for item in (await self._request_resources(request)).values()
        }
        writable = resource.options.writable_fields(resource.schema, creating)
        source_visible = {item.name for item in resource.options.visible_fields(resource.schema)}
        editors = []
        for relation in relations:
            if (
                resource.options.relations is not None
                and relation.name not in resource.options.relations
            ):
                continue
            if set(relation.source_fields) - source_visible:
                continue
            target = targets.get((id(resource.adapter), id(relation.target)))
            if (
                target is None
                or not await self._allowed(request, target, "list")
                or not await self._allowed(request, target, "view")
            ):
                continue
            if set(relation.target_fields) - {
                item.name for item in target.options.visible_fields(target.schema)
            }:
                continue
            editable = allow_edit and (
                not relation.read_only and relation.name not in resource.options.readonly_relations
            )
            editable = editable and all(name in writable for name in relation.source_fields)
            if relation.mutates_target:
                editable = editable and await self._allowed(request, target, "edit")
                target_writable = target.options.writable_fields(target.schema, False)
                editable = editable and all(
                    name in target_writable for name in relation.target_fields
                )
            editors.append(
                {
                    "relation": relation,
                    "target": target,
                    "editable": editable,
                    "multiple": relation.kind in {"one_to_many", "many_to_many"},
                    **self._relation_label_options(resource, relation, target),
                }
            )
        return editors

    async def _direct_selections(self, resource, record, editors):
        # Only physical forward FKs have identical semantics to a PK lookup.
        # ORM relationships can have extra join conditions or scope filters.
        adapter = resource.adapter
        if not (getattr(adapter, "_physical_foreign_keys", False) and lookup_reader(adapter)):
            return {}
        groups = {}
        for editor in editors:
            relation, target = editor["relation"], editor["target"]
            pk = target.schema.primary_keys
            if (
                relation.kind not in {"many_to_one", "one_to_one"}
                or relation.through is not None
                or len(relation.source_fields) != 1
                or len(pk) != 1
                or pk[0].kind not in {"integer", "uuid"}
                or relation.target_key_fields != (pk[0].name,)
            ):
                continue
            local = relation.source_fields[0]
            if local not in record or resource.schema.by_name[local].kind != pk[0].kind:
                continue
            value = record[local]
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, pk[0].python_type):
                    continue
                try:
                    target.schema.validate_key({pk[0].name: value})
                except ValueError:
                    continue
            group = (target.slug, pk[0].name, self._picker_projection(editor))
            groups.setdefault(group, []).append((target, relation.name, value))
        selected = {}
        for (_, remote, projection), group in groups.items():
            rows = await lookup_rows(
                self._read, group[0][0], remote, projection, (value for _, _, value in group)
            )
            for _, name, value in group:
                row = rows.get(str(value))
                selected[name] = [row] if row is not None else []
        return selected

    async def _relation_editors(self, request, resource, record, *, creating, allow_edit=True):
        editors = await self._available_relations(
            request, resource, creating=creating, allow_edit=allow_edit
        )
        direct = {} if creating else await self._direct_selections(resource, record, editors)
        first_pages = {}
        token = None if creating else resource.schema.record_key(record)
        for editor in editors:
            relation, target, editable = editor["relation"], editor["target"], editor["editable"]
            projection = self._picker_projection(editor)
            selected = direct.get(relation.name, [])
            truncated = False
            if not creating and relation.name not in direct:
                linked = await self._read(
                    resource.adapter.related,
                    resource.model,
                    relation.name,
                    resource.schema.parse_key(token),
                    Query(limit=1001, columns=projection),
                )
                selected = linked.records[:1000]
                truncated = linked.total > 1000
            editable = editable and not truncated
            candidates = None
            if editable:
                reader = lookup_reader(target.adapter)
                group = (target.slug, projection)
                if reader:
                    candidates = first_pages.get(group)
                if candidates is None:
                    candidates = await self._read(
                        reader or target.adapter.list,
                        target.model,
                        Query(limit=25, columns=projection),
                    )
                    if reader:
                        first_pages[group] = candidates
            records = {target.schema.record_key(item): item for item in selected}
            selected_keys = list(records)
            if candidates is not None:
                records.update(
                    {target.schema.record_key(item): item for item in candidates.records}
                )
            editor.update(
                {
                    "editable": editable,
                    "selected": selected_keys,
                    "choices": [
                        (key, self._related_label(editor, item)) for key, item in records.items()
                    ],
                    "identities": {
                        key: self._related_identity(editor, item) for key, item in records.items()
                    },
                    "truncated": truncated,
                    "endpoint": self._url(
                        request, f"/models/{resource.slug}/relationships/{relation.name}/options"
                    )
                    + "?"
                    + str(
                        request.query_params.__class__({"record": token} if not creating else {})
                    ),
                }
            )
        return editors

    async def _drawer_controls(self, request, resource, editor):
        # Only prepare buttons when rendering a form. Saving the parent does not
        # require permission to create or edit every picker target.
        target = editor["target"]
        editor["can_create"] = await self._allowed(request, target, "create")
        editor["can_edit"] = await self._allowed(request, target, "edit")
        if not (editor["can_create"] or editor["can_edit"]):
            return False
        token = request.path_params.get("key")
        editor["drawer_query"] = urlencode(
            {
                "source": resource.slug,
                "relation": editor["relation"].name,
                **({"record": token} if token else {}),
            }
        )
        return True

    async def _drawer_editor(self, request, target, editable):
        # The target uses its ordinary record route and permissions. Independently
        # validate the source picker on each request with the source record key.
        denied = HTTPException(403, "This relationship is not writable.")
        if (
            not editable
            or not await self._allowed(request, target, "list")
            or not await self._allowed(request, target, "view")
        ):
            raise denied
        params = request.query_params
        source = (await self._request_resources(request)).get(params.get("source"))
        if source is None:
            raise denied
        token = params.get("record")
        path_params = {"slug": source.slug}
        if token:
            path_params["key"] = token
        parent = Request({**request.scope, "path_params": path_params})
        if not await self._allowed(parent, source, "edit" if token else "create"):
            raise denied
        editors = await self._available_relations(parent, source, creating=not token)
        editor = next(
            (
                item
                for item in editors
                if item["editable"]
                and item["target"] is target
                and item["relation"].name == params.get("relation")
            ),
            None,
        )
        if editor is None:
            raise denied
        if token:
            await self._record(source, token)
            if editor["multiple"]:
                linked = await self._read(
                    source.adapter.related,
                    source.model,
                    editor["relation"].name,
                    source.schema.parse_key(token),
                    Query(limit=1, columns=self._picker_projection(editor)),
                )
                if linked.total > 1000:
                    raise denied
        return editor

    async def _drawer_result(self, request, editor, saved):
        target = editor["target"]
        key = target.schema.record_key(saved)
        # A handler can return just the key, or a write can move the row outside
        # the caller's scope. Never derive a picker label from unverified values.
        current = Request({**request.scope, "path_params": {"slug": target.slug, "key": key}})
        try:
            if await self._allowed(current, target, "list") and await self._allowed(
                current, target, "view"
            ):
                row = await self._record(target, key)
                return JSONResponse(
                    {
                        "key": key,
                        "identity": self._related_identity(editor, row),
                        "label": self._related_label(editor, row),
                    }
                )
        except (AdminError, HTTPException):
            # The write has committed. A failed refresh must not prompt a retry.
            pass
        return JSONResponse({"unavailable": True})

    async def _relation_options(self, request):
        filtering = request.query_params.get("purpose") == "filter"
        creating = not request.query_params.get("record")
        resource = await self._resource(
            request, "list" if filtering else "create" if creating else "edit"
        )
        if filtering:
            available = await self._list_relation_filters(request, resource)
        else:
            if not creating:
                await self._record(resource, request.query_params["record"])
            available = await self._available_relations(request, resource, creating=creating)
        editor = next(
            (
                item
                for item in available
                if item["relation"].name == request.path_params["relation"]
                and (filtering or item["editable"])
            ),
            None,
        )
        if editor is None:
            raise HTTPException(403, "This relationship is not writable.")
        try:
            page = int(request.query_params.get("page", "1"))
            if not 1 <= page <= 10**7:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(400, "Invalid pagination.") from exc
        search = request.query_params.get("q", "")
        if len(search) > 500:
            raise HTTPException(400, "Search is too long.")
        target = editor["target"]
        visible = {item.name: item for item in target.options.visible_fields(target.schema)}
        searchable = target.options.search_fields
        if searchable is None:
            searchable = tuple(name for name, item in visible.items() if item.kind == "string")
        label_field = editor["label_field"]
        if label_field is not None and label_field.kind == "string":
            searchable = tuple(dict.fromkeys((*searchable, label_field.name)))
        key_search = None
        if (
            search
            and getattr(target.adapter, "supports_key_search", False)
            and all(item.name in visible for item in target.schema.primary_keys)
        ):
            try:
                keys = target.schema.primary_keys
                raw = {keys[0].name: search} if len(keys) == 1 else json.loads(search)
                if not isinstance(raw, dict) or set(raw) != {item.name for item in keys}:
                    raise ValueError
                key_search = {item.name: item.parse(raw[item.name]) for item in keys}
                target.schema.validate_key(key_search)
            except (ValueError, TypeError):
                key_search = None
        query = Query(
            offset=(page - 1) * 25,
            limit=25,
            search=search,
            search_key=key_search,
            search_fields=tuple(name for name in searchable if name in visible),
            columns=self._picker_projection(
                editor,
                tuple(name for name in searchable if name in visible),
            ),
        )
        result = await self._read(target.adapter.list, target.model, query)
        return JSONResponse(
            {
                "items": [
                    {
                        "key": target.schema.record_key(row),
                        "label": self._related_label(editor, row),
                        "identity": self._related_identity(editor, row),
                        "description": " · ".join(
                            visible[name].format(row.get(name))[:120]
                            for name in searchable
                            if name in visible and row.get(name) is not None
                        )[:300],
                    }
                    for row in result.records
                ],
                "page": page,
                "total": result.total,
                "has_next": page * 25 < result.total,
            }
        )

    async def _restore_relation_labels(self, editors):
        for editor in editors:
            known = dict(editor["choices"])
            missing = dict.fromkeys(
                token for token in editor["selected"][:1000] if token not in known
            )
            if not missing:
                continue
            labels = await self._missing_relation_labels(editor, missing)
            unavailable = self.gettext("Unavailable record")
            for token in missing:
                known[token], editor["identities"][token] = labels.get(token, (unavailable, ""))
            editor["choices"] = list(known.items())

    async def _missing_relation_labels(self, editor, tokens):
        target = editor["target"]
        adapter = target.adapter
        fields = target.schema.primary_keys
        # Only the concrete adapter can opt in. A subclass, proxy or replacement
        # reader may enforce extra record permissions in get() that list() lacks.
        readers = type(adapter).__dict__.get("_native_reads")
        if (
            len(tokens) == 1
            or len(fields) != 1
            or fields[0].kind not in {"integer", "string", "uuid"}
            or not readers
            or getattr(adapter.get, "__func__", None) is not readers[0]
            or getattr(adapter.list, "__func__", None) is not readers[1]
        ):
            labels = {}
            for token in tokens:
                try:
                    record = await self._record(target, token)
                except NotFound:
                    continue
                labels[token] = (
                    self._related_label(editor, record),
                    self._related_identity(editor, record),
                )
            return labels

        key_name = fields[0].name
        keys = {}
        for token in tokens:
            try:
                keys[token] = target.schema.parse_key(token)[key_name]
            except NotFound:
                continue
        values = list(dict.fromkeys(keys.values()))
        labels = {}
        # Stay below the bind parameter limit of older SQLite builds.
        for start in range(0, len(values), 500):
            batch = values[start : start + 500]
            result = await self._read(
                lookup_reader(adapter) or target.adapter.list,
                target.model,
                Query(
                    filters=(Filter(key_name, "in", tuple(batch)),),
                    columns=self._picker_projection(editor),
                    limit=len(batch),
                ),
            )
            for record in result.records:
                labels[record[key_name]] = (
                    self._related_label(editor, record),
                    self._related_identity(editor, record),
                )
        return {token: labels[key] for token, key in keys.items() if key in labels}

    def _relation_selections(self, editors, form):
        writable = {editor["relation"].name: editor for editor in editors if editor["editable"]}
        selections = {}
        errors = {}
        scalar = {}
        for name, value in form.items():
            if not name.startswith(("__relation__", "__relation_present__")):
                scalar[name] = value
                continue
            relation_name = name.removeprefix("__relation_present__").removeprefix("__relation__")
            if relation_name not in writable:
                errors[name] = "This relationship is not writable."
                continue
            if form.get("__relation_present__" + relation_name) != "true":
                errors[name] = "Invalid relationship selection."
                continue
            editor = writable[relation_name]
            tokens = [token for token in form.getlist("__relation__" + relation_name) if token]
            editor["selected"] = tokens
            if (
                len(tokens) > 1000
                or len(tokens) != len(set(tokens))
                or not editor["multiple"]
                and len(tokens) > 1
            ):
                errors["__relation__" + relation_name] = "Invalid relationship selection."
                continue
            try:
                selections[relation_name] = [
                    editor["target"].schema.parse_key(token) for token in tokens
                ]
            except NotFound:
                errors["__relation__" + relation_name] = "Related record not found."
        if errors:
            raise ValidationError(errors)
        return selections, scalar
