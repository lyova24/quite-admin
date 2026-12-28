from __future__ import annotations

import base64
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Literal, get_origin
from uuid import UUID

from .errors import NotFound, ValidationError
from .i18n import Message


def kind_for(python_type: type) -> str:
    if isinstance(python_type, type) and issubclass(python_type, Enum):
        return "enum"
    return {
        str: "string",
        int: "integer",
        float: "number",
        Decimal: "number",
        bool: "boolean",
        dict: "json",
        list: "json",
        datetime: "datetime",
        date: "date",
        time: "time",
        UUID: "uuid",
        bytes: "binary",
    }.get(get_origin(python_type) or python_type, "unsupported")


@dataclass(init=False)
class Field:
    name: str
    python_type: type = str
    label: str | None = None
    kind: str | None = None
    nullable: bool = False
    primary_key: bool = False
    generated: bool = False
    read_only: bool = False
    has_default: bool = False
    max_length: int | None = None
    choices: tuple[str, ...] = ()
    foreign_key: str | None = None
    parser: Callable[[Any], Any] | None = None
    formatter: Callable[[Any], str] | None = None
    multiline: bool = False
    minimum: int | None = None
    maximum: int | None = None

    def __init__(
        self,
        name: str,
        python_type: type = str,
        label: str | None = None,
        kind: str | None = None,
        nullable: bool = False,
        primary_key: bool = False,
        generated: bool = False,
        read_only: bool = False,
        has_default: bool = False,
        max_length: int | None = None,
        choices: tuple[str, ...] = (),
        foreign_key: str | None = None,
        parser: Callable[[Any], Any] | None = None,
        formatter: Callable[[Any], str] | None = None,
        multiline: bool = False,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> None:
        if not name or name.startswith("__"):
            raise ValueError("Field names must be nonempty and cannot start with '__'.")
        self.name = name
        self.python_type = python_type
        self.label = label or name.replace("_", " ").title()
        self.kind = kind or kind_for(python_type)
        self.nullable = nullable
        self.primary_key = primary_key
        self.generated = generated
        self.read_only = read_only
        self.has_default = has_default
        self.max_length = max_length
        self.choices = choices
        self.foreign_key = foreign_key
        self.parser = parser
        self.formatter = formatter
        self.multiline = multiline
        self.minimum = minimum
        self.maximum = maximum
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError("minimum must not exceed maximum.")
        if self.kind in {"unsupported", "binary"}:
            self.read_only = True
        if self.kind == "enum" and not self.choices:
            self.choices = tuple(str(item.value) for item in python_type)

    def parse(self, value: Any) -> Any:
        if self.kind == "password" and value == "" and not self.nullable:
            raise ValueError(Message("A value is required."))
        if value is None or (value == "" and self.nullable):
            if not self.nullable:
                raise ValueError(Message("A value is required."))
            return None
        raw = str(value)
        try:
            if self.parser is not None:
                result = self.parser(value)
            elif self.kind == "boolean":
                if raw.lower() not in {"true", "false", "1", "0"}:
                    raise ValueError(Message("Choose true or false."))
                result = raw.lower() in {"true", "1"}
            elif self.kind == "json":
                result = json.loads(raw)
                if result is None:
                    if not self.nullable:
                        raise ValueError(Message("A value is required."))
                elif self.python_type in {dict, list} and not isinstance(result, self.python_type):
                    raise ValueError(
                        Message("Expected a JSON {type}.", type=self.python_type.__name__)
                    )
                # Reject NaN / Infinity, including in nested JSON values.
                json.dumps(result, allow_nan=False)
            elif self.kind in {"datetime", "date", "time"}:
                result = self.python_type.fromisoformat(raw)
            elif self.kind == "enum":
                result = next(item for item in self.python_type if str(item.value) == raw)
            else:
                result = self.python_type(raw)
                if (isinstance(result, Decimal) and not result.is_finite()) or (
                    isinstance(result, float) and not math.isfinite(result)
                ):
                    raise ValueError(Message("Enter a finite number."))
            if isinstance(result, int) and not isinstance(result, bool):
                self._check_bounds(result)
            if self.kind != "enum" and self.max_length is not None and len(raw) > self.max_length:
                raise ValueError(Message("Use at most {count} characters.", count=self.max_length))
            if self.choices and raw not in self.choices:
                raise ValueError(Message("Choose one of the available values."))
            return result
        except (ValueError, TypeError, InvalidOperation, StopIteration, OverflowError) as exc:
            if exc.args and isinstance(exc.args[0], Message):
                raise
            raise ValueError(Message("Enter a valid {kind}.", kind=self.kind)) from exc

    def _check_bounds(self, value: int) -> None:
        if self.minimum is not None and value < self.minimum:
            raise ValueError(Message("Enter a value of at least {minimum}.", minimum=self.minimum))
        if self.maximum is not None and value > self.maximum:
            raise ValueError(Message("Enter a value of at most {maximum}.", maximum=self.maximum))

    def format(self, value: Any) -> str:
        if value is None:
            return ""
        if self.formatter is not None:
            return self.formatter(value)
        if type(value) is str and self.kind != "json":
            return value
        if isinstance(value, Enum):
            return str(value.value)
        if self.kind == "json":
            return json.dumps(value, ensure_ascii=False, indent=2, default=str)
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)


@dataclass(init=False)
class ModelSchema:
    name: str
    fields: tuple[Field, ...]
    label: str | None = None

    def __init__(self, name: str, fields: tuple[Field, ...], label: str | None = None) -> None:
        if len({field.name for field in fields}) != len(fields):
            raise ValueError("Duplicate field names.")
        self.name = name
        self.fields = fields
        self.label = label or name.replace("_", " ").title()
        if not self.primary_keys:
            raise ValueError(f"{self.name} has no primary key; records cannot be addressed safely.")

    @property
    def primary_keys(self) -> tuple[Field, ...]:
        return tuple(field for field in self.fields if field.primary_key)

    @property
    def by_name(self) -> dict[str, Field]:
        return {field.name: field for field in self.fields}

    def record_key(self, record: dict[str, Any]) -> str:
        # One URL-safe format for string, UUID and composite identities, including slashes.
        self.validate_key({field.name: record[field.name] for field in self.primary_keys})
        values = [field.format(record[field.name]) for field in self.primary_keys]
        raw = json.dumps(values, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    def parse_key(self, token: str) -> dict[str, Any]:
        try:
            if len(token) > 8192:
                raise ValueError("Key too long")
            values = json.loads(
                base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
            )
            if not isinstance(values, list) or len(values) != len(self.primary_keys):
                raise ValueError("Invalid key")
            if any(not isinstance(value, str) for value in values):
                raise ValueError("Invalid key")
            key = {
                field.name: field.parse(value)
                for field, value in zip(self.primary_keys, values, strict=True)
            }
            self.validate_key(key)
            return key
        except (ValueError, TypeError, KeyError) as exc:
            raise NotFound("Record not found.") from exc

    def validate_key(self, key: Mapping[str, Any]) -> None:
        if set(key) != {field.name for field in self.primary_keys} or any(
            value is None for value in key.values()
        ):
            raise ValueError("A complete, non-null primary key is required.")
        fields = self.by_name
        for name, value in key.items():
            if isinstance(value, int):
                fields[name]._check_bounds(value)

    def validate_values(self, values: Mapping[str, Any], *, creating: bool) -> None:
        fields = self.by_name
        unknown = set(values) - fields.keys()
        if unknown:
            raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}")
        if not creating and set(values) & {field.name for field in self.primary_keys}:
            raise ValueError("Primary keys cannot be changed.")
        errors = {}
        for name, value in values.items():
            if isinstance(value, int) and not isinstance(value, bool):
                try:
                    fields[name]._check_bounds(value)
                except ValueError as exc:
                    errors[name] = exc.args[0]
        if errors:
            raise ValidationError(errors)


LEGACY_FILTER_OPERATORS = frozenset({"eq", "lt", "lte", "gt", "gte", "in", "is_null"})
FILTER_OPERATORS = LEGACY_FILTER_OPERATORS | {
    "ne",
    "icontains",
    "not_icontains",
    "istartswith",
    "iendswith",
}
TEXT_FILTER_OPERATORS = frozenset({"icontains", "not_icontains", "istartswith", "iendswith"})


@dataclass(frozen=True)
class Filter:
    field: str
    operator: Literal[
        "eq",
        "ne",
        "lt",
        "lte",
        "gt",
        "gte",
        "in",
        "is_null",
        "icontains",
        "not_icontains",
        "istartswith",
        "iendswith",
    ] = "eq"
    value: Any = None

    def validate(self, schema: ModelSchema) -> None:
        fields = schema.by_name
        if self.field not in fields:
            raise ValueError("Unknown filter field.")
        if self.operator not in FILTER_OPERATORS:
            raise ValueError("Unknown filter operator.")
        if self.operator == "is_null":
            if type(self.value) is not bool:
                raise ValueError("is_null requires a boolean value.")
            return
        field = fields[self.field]
        if field.kind in {"json", "binary", "unsupported"}:
            raise ValueError("This field supports only is_null filters.")
        if self.operator in TEXT_FILTER_OPERATORS:
            if field.kind != "string" or not isinstance(self.value, str) or len(self.value) > 4096:
                raise ValueError("Text matching requires a string field and a string value.")
            return
        if self.operator == "in":
            if not isinstance(self.value, (tuple, list)) or len(self.value) > 1000:
                raise ValueError("in requires a sequence of at most 1000 scalar values.")
            values = self.value
        else:
            values = (self.value,)
        for value in values:
            if value is None:
                if self.operator != "eq":
                    raise ValueError("Use is_null to filter NULL values.")
                continue
            expected = (int, float, Decimal) if field.kind == "number" else (field.python_type,)
            if not isinstance(value, expected) or (
                isinstance(value, bool) and field.kind != "boolean"
            ):
                raise ValueError("Filter values must use the field's Python type.")
            field.parse(field.format(value))


@dataclass(frozen=True)
class RelatedFilter:
    relation: str
    key: Mapping[str, Any]


@dataclass(frozen=True)
class Query:
    offset: int = 0
    limit: int = 25
    search: str = ""
    search_fields: tuple[str, ...] = ()
    order_by: str | None = None
    descending: bool = False
    filters: tuple[Filter, ...] = ()
    columns: tuple[str, ...] | None = None
    related: tuple[RelatedFilter, ...] = ()
    search_key: Mapping[str, Any] | None = None

    def validate(
        self, schema: ModelSchema, *, related_schemas: Mapping[str, ModelSchema] | None = None
    ) -> None:
        fields = schema.by_name
        if type(self.offset) is not int or self.offset < 0:
            raise ValueError("offset must be a nonnegative integer.")
        if type(self.limit) is not int or not 1 <= self.limit <= 10000:
            raise ValueError("limit must be between 1 and 10000.")
        if not isinstance(self.search, str) or len(self.search) > 4096:
            raise ValueError("search must contain at most 4096 characters.")
        if type(self.descending) is not bool:
            raise ValueError("descending must be a boolean.")
        if self.order_by is not None and self.order_by not in fields:
            raise ValueError("Unknown sort field.")
        if any(name not in fields or fields[name].kind != "string" for name in self.search_fields):
            raise ValueError("search_fields must contain known string fields.")
        if self.search_key is not None:
            if not self.search:
                raise ValueError("search_key requires search text.")
            schema.validate_key(self.search_key)
            for name, value in self.search_key.items():
                Filter(name, "eq", value).validate(schema)
        if len(self.filters) > 50:
            raise ValueError("At most 50 filters are supported.")
        for item in self.filters:
            if not isinstance(item, Filter):
                raise ValueError("filters must contain Filter objects.")
            item.validate(schema)
        if len(self.related) > 10:
            raise ValueError("At most 10 relationship filters are supported.")
        for item in self.related:
            if not isinstance(item, RelatedFilter) or item.relation not in (related_schemas or {}):
                raise ValueError("Unknown or unsupported relationship filter.")
            target = related_schemas[item.relation]
            target.validate_key(item.key)
            for name, value in item.key.items():
                Filter(name, "eq", value).validate(target)
        if len({item.relation for item in self.related}) != len(self.related):
            raise ValueError("Duplicate relationship filters.")
        if self.columns is not None and (
            not self.columns
            or len(set(self.columns)) != len(self.columns)
            or set(self.columns) - fields.keys()
        ):
            raise ValueError("columns must contain unique known scalar field names.")

    def project(self, record: Mapping[str, Any]) -> dict[str, Any]:
        return {name: record[name] for name in self.columns} if self.columns else dict(record)


@dataclass(frozen=True)
class RecordPage:
    records: list[dict[str, Any]]
    total: int
