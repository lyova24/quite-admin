"""Presentation-only foreign-key labels using bounded adapter reads."""

from __future__ import annotations

import inspect

from ..config import FieldOptions
from ..schema import Filter, Query


def lookup_reader(adapter):
    """Only native readers with the same visibility can share a bounded lookup."""
    cls = type(adapter)
    readers = cls.__dict__.get("_native_reads")
    if readers and all(
        getattr(getattr(adapter, name, None), "__func__", None) is expected
        for name, expected in zip(("get", "list", "list_slice", "related"), readers, strict=True)
    ):
        return adapter.list_slice
    return None


async def lookup_rows(read, target, remote, columns, values):
    """Batch by target primary key, respecting bind limits and the admin read budget."""
    reader = lookup_reader(target.adapter) or target.adapter.list
    values = tuple(dict.fromkeys(value for value in values if value is not None))
    found = {}
    for start in range(0, len(values), 500):
        batch = values[start : start + 500]
        page = await read(
            reader,
            target.model,
            Query(limit=len(batch), filters=(Filter(remote, "in", batch),), columns=columns),
        )
        found.update((str(row[remote]), row) for row in page.records)
    return found


class ForeignKeyViews:
    async def _foreign_key_cells(
        self, request, resource, columns, records, *, row_keys=None, return_to=None
    ):
        fields = [item for item in columns if item.foreign_key]
        if not fields or not records:
            return {}
        resources = tuple((await self._request_resources(request)).values())
        describe = getattr(resource.adapter, "schema_relations", None) or getattr(
            resource.adapter, "relations", None
        )
        relations = describe(resource.model) if describe else ()
        if inspect.isawaitable(relations):
            relations = await relations
        relations = tuple(relations)
        groups = {}
        for field in fields:
            candidates = []
            for relation in relations:
                if (
                    relation.kind not in {"many_to_one", "one_to_one"}
                    or (
                        not relation.source_fields
                        or (relation.source_key_fields or relation.source_fields) != (field.name,)
                    )
                    or len(relation.target_key_fields) != 1
                ):
                    continue
                candidates.extend(
                    (target, relation.target_key_fields[0])
                    for target in resources
                    if target.adapter is resource.adapter and target.model is relation.target
                )
            if not candidates:
                table, _, remote = field.foreign_key.rpartition(".")
                candidates = [
                    (target, remote)
                    for target in resources
                    if target.adapter is resource.adapter
                    and target.schema.name == table
                    and tuple(item.name for item in target.schema.primary_keys) == (remote,)
                ]
            # Ambiguous registrations must not guess a collection or cross data sources.
            unique = {(target.slug, remote): (target, remote) for target, remote in candidates}
            if len(unique) != 1:
                continue
            target, remote = next(iter(unique.values()))
            visible = {item.name: item for item in target.options.visible_fields(target.schema)}
            if (
                remote not in visible
                or not await self._allowed(request, target, "list")
                or not (
                    await self._allowed(request, target, "view")
                    or await self._allowed(request, target, "edit")
                )
            ):
                continue
            label = visible.get(
                resource.options.fields.get(field.name, FieldOptions()).relation_label
            )
            projection = target._projection(
                (remote, *((label.name,) if label else ())), labels=False
            )
            merge = (
                lookup_reader(target.adapter)
                and len(target.schema.primary_keys) == 1
                and target.schema.primary_keys[0].name == remote
                and target.schema.primary_keys[0].kind in {"integer", "uuid"}
            )
            group = (target.slug, remote, projection, None if merge else field.name)
            groups.setdefault(group, []).append((target, field, label))

        cells = {}
        if row_keys is None:
            row_keys = tuple(resource.schema.record_key(row) for row in records)
        for (_, remote, projection, _), group in groups.items():
            target = group[0][0]
            lookup = await lookup_rows(
                self._read,
                target,
                remote,
                projection,
                (row.get(field.name) for _, field, _ in group for row in records),
            )
            links = {}
            for target, field, label in group:
                for key, record in zip(row_keys, records, strict=True):
                    value = record.get(field.name)
                    identity = str(value) if value is not None else None
                    row = lookup.get(identity)
                    if row is None:
                        continue
                    text = (
                        label.format(row[label.name])
                        if label and row.get(label.name) is not None
                        else field.format(value)
                    )
                    if identity not in links:
                        links[identity] = self._navigation_url(
                            request,
                            f"/models/{target.slug}/{target.schema.record_key(row)}",
                            return_to,
                        )
                    cells.setdefault(key, {})[field.name] = {"text": text, "href": links[identity]}
        return cells
