"""Optional, bounded database summaries over the same selection as list()."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from .schema import ModelSchema, Query

GROUP_LIMIT = 50
_NUMERIC = {"integer", "number"}
_GROUPABLE = _NUMERIC | {"string", "boolean", "date", "datetime", "time", "enum", "uuid"}
Number = int | float | Decimal


@dataclass(frozen=True)
class AggregateRow:
    """One summary or group. COUNT(*) includes rows whose measurement is NULL."""

    count: int
    non_null: int | None = None
    sum: Number | None = None
    avg: Number | None = None
    min: Number | None = None
    max: Number | None = None
    group: Any = None


@runtime_checkable
class AggregateAdapter(Protocol):
    async def aggregate(
        self,
        model: Any,
        query: Query,
        *,
        field: str | None = None,
        group_by: str | None = None,
    ) -> list[AggregateRow]:
        """Ignore page, projection and order. Return at most GROUP_LIMIT + 1 groups."""
        ...


def validate_aggregate(schema: ModelSchema, field: str | None, group_by: str | None) -> None:
    fields = schema.by_name
    for name, kinds in ((field, _NUMERIC), (group_by, _GROUPABLE)):
        if name is not None and (
            not isinstance(name, str) or name not in fields or fields[name].kind not in kinds
        ):
            raise ValueError("Invalid aggregate field.")


def validate_options(options, schema):
    from .activity import sensitive_name

    if options.aggregate_fields == options.group_by_fields == ():
        return
    fields = schema.by_name
    visible = {item.name: item for item in options.visible_fields(schema)}
    for option, kinds in (("aggregate_fields", _NUMERIC), ("group_by_fields", _GROUPABLE)):
        names = getattr(options, option)
        if (
            not isinstance(names, tuple)
            or not all(isinstance(name, str) for name in names)
            or len(set(names)) != len(names)
        ):
            raise ValueError(f"{option} must be a tuple of distinct field names.")
        for name in names:
            if (
                name not in visible
                or sensitive_name(name)
                or fields[name].kind not in kinds
                or visible[name].kind not in kinds
                or getattr(options.fields.get(name), "template", None)
            ):
                raise ValueError(f"{option} requires safe visible fields without custom controls.")


def aggregate_reader(adapter):
    """A custom list policy must opt its aggregate reader into the same row scope."""
    if not isinstance(adapter, AggregateAdapter) or not callable(adapter.aggregate):
        return None
    if getattr(adapter.aggregate, "__self__", adapter) is not adapter:
        return None
    # When a subclass or an instance changes the list reader, inheriting a
    # broader summary implementation would leak counts or totals across scopes.
    readers = {"list", "list_slice", "list_window", "_list", "_page"}
    for namespace in (
        getattr(adapter, "__dict__", {}),
        *(vars(cls) for cls in type(adapter).__mro__),
    ):
        if "aggregate" in namespace:
            return adapter.aggregate
        if readers.intersection(namespace):
            return None
    return None
