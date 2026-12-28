"""Bounded exports of visible scalar and related fields."""

from __future__ import annotations

from dataclasses import replace

from anyio import to_thread
from starlette.exceptions import HTTPException

from .. import exports
from ..pagination import WindowAdapter, window_fields
from ..relations import BatchRelationAdapter


class ExportViews:
    async def _export_columns(self, request, resource):
        columns = [
            {"name": item.name, "label": item.label, "field": item, "editor": None}
            for item in resource.options.visible_fields(resource.schema)
        ]
        if not isinstance(resource.adapter, BatchRelationAdapter):
            return columns
        for editor in await self._available_relations(
            request, resource, creating=False, allow_edit=False
        ):
            for item in editor["target"].options.visible_fields(editor["target"].schema):
                columns.append(
                    {
                        "name": editor["relation"].name + "." + item.name,
                        "label": editor["relation"].label + " / " + item.label,
                        "field": item,
                        "editor": editor,
                    }
                )
        return columns

    async def _export(self, request, resource, query):
        request.state.quite_admin_activity = (resource.slug, "export")
        if not await self._allowed(request, resource, "view"):
            raise HTTPException(403, "Permission denied.")
        format = request.query_params.get("export")
        if format not in exports.FORMATS or len(request.query_params.getlist("export")) != 1:
            raise HTTPException(400, "Invalid export format.")
        available = {item["name"]: item for item in await self._export_columns(request, resource)}
        selected = request.query_params.getlist("columns")
        if not selected or len(selected) > 100 or len(set(selected)) != len(selected):
            raise HTTPException(400, "Select between 1 and 100 unique export columns.")
        if any(name not in available for name in selected):
            raise HTTPException(400, "Invalid export column.")
        columns = [(available[name]["field"], available[name]["editor"]) for name in selected]
        editors = {editor["relation"].name: editor for _, editor in columns if editor is not None}
        cap = exports.MAX_JOIN_ROWS if editors else exports.MAX_ROWS
        source_columns = {field.name for field, editor in columns if editor is None}
        if editors:
            source_columns.update(item.name for item in resource.schema.primary_keys)
        # Databases disagree on the placement of NULLs in offset queries. For
        # nullable cursor sorts, use the same NULL-last window as the listing.
        use_window = (
            resource.options.pagination == "cursor"
            and query.order_by is not None
            and resource.schema.by_name[query.order_by].nullable
            and getattr(resource.adapter, "supports_window_sorting", False)
            and isinstance(resource.adapter, WindowAdapter)
        )
        if use_window:
            source_columns.update(item.name for item in window_fields(resource.schema, query))
        query = replace(
            query,
            offset=0,
            limit=cap,
            columns=tuple(name for name in resource.schema.by_name if name in source_columns),
        )
        if use_window:
            result = await self._read(
                resource.adapter.list_window, resource.model, query, after=None, before=None
            )
            exceeds_limit = result.has_next or len(result.records) > cap
        else:
            result = await self._read(resource.adapter.list, resource.model, query)
            exceeds_limit = result.total > cap
        if exceeds_limit:
            raise HTTPException(413, f"Export exceeds {cap} records. Narrow the filters.")
        rows = []
        links = 0
        size = 0
        batches = {}
        if editors:
            keys = [
                {field.name: record[field.name] for field in resource.schema.primary_keys}
                for record in result.records
            ]
            for name in editors:
                batch = await self._read(
                    resource.adapter.related_batch,
                    resource.model,
                    name,
                    keys,
                    limit=exports.MAX_LINKS - links + 1,
                    columns=tuple(
                        dict.fromkeys(
                            field.name
                            for field, editor in columns
                            if editor is not None and editor["relation"].name == name
                        )
                    ),
                )
                count = sum(len(records) for records in batch.records.values())
                if (
                    batch.truncated
                    or count + links > exports.MAX_LINKS
                    or any(len(records) > 1000 for records in batch.records.values())
                ):
                    raise HTTPException(413, "Too many related records. Narrow the filters.")
                links += count
                batches[name] = batch.records
        for record in result.records:
            if editors:
                key = resource.schema.record_key(record)
                related = {name: batches[name].get(key, []) for name in editors}
            row = []
            for field, editor in columns:
                if editor is None:
                    value = record.get(field.name)
                    cell = None if value is None else field.format(value)
                else:
                    values = related[editor["relation"].name]
                    formatted = [
                        None if item.get(field.name) is None else field.format(item[field.name])
                        for item in values
                    ]
                    if editor["multiple"]:
                        cell = "\n".join(value or "" for value in formatted)
                    else:
                        cell = formatted[0] if formatted else None
                if cell is not None:
                    size += (
                        len(cell) if type(cell) is str and cell.isascii() else len(str.encode(cell))
                    )
                    if size > exports.MAX_BYTES:
                        raise HTTPException(413, "Export is too large. Narrow the filters.")
                row.append(cell)
            rows.append(row)
        return await to_thread.run_sync(
            exports._download, resource.slug, format, selected, rows, size
        )
