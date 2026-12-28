from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

import peewee as pw

from quite_admin._reads import run_sync
from quite_admin.aggregates import GROUP_LIMIT, AggregateRow, validate_aggregate
from quite_admin.concurrency import CheckedWrites, check_record, guarded
from quite_admin.errors import Conflict, NotFound, ValidationError
from quite_admin.pagination import (
    WindowReads,
    finish_slice,
    finish_window,
    known_total,
    validate_window,
)
from quite_admin.schema import FILTER_OPERATORS, Field, ModelSchema, Query, RecordPage

from ._peewee_relations import PeeweeRelations
from ._queries import numeric_overflow, paginate, predicates, search_predicate, validate_query


class PeeweeAdapter(CheckedWrites, PeeweeRelations, WindowReads):
    """Pass models explicitly or a project-specific base. Never scans unrelated global models."""

    supports_related_filters = True
    supports_key_search = True
    supported_filter_operators = FILTER_OPERATORS

    def __init__(self, *, models: Iterable[type] = (), base: type | None = None) -> None:
        self.models = tuple(models)
        self.base = base

    def discover(self) -> Iterable[type]:
        models = set(self.models)

        def descend(parent: type) -> None:
            for model in parent.__subclasses__():
                if model._meta.primary_key is not False:
                    models.add(model)
                descend(model)

        if self.base is not None:
            descend(self.base)
        return sorted(models, key=lambda model: (model.__module__, model.__name__))

    def _type(self, item: pw.Field) -> type:
        if isinstance(item, pw.ForeignKeyField):
            return self._type(item.rel_field)
        for field_type, python_type in (
            (pw.BooleanField, bool),
            (pw.IntegerField, int),
            (pw.FloatField, float),
            (pw.DecimalField, Decimal),
            (pw.DateTimeField, datetime),
            (pw.DateField, date),
            (pw.TimeField, time),
            (pw.UUIDField, UUID),
            (pw.TextField, str),
            (pw.CharField, str),
            (pw.BlobField, bytes),
        ):
            if isinstance(item, field_type):
                return python_type
        return object

    def describe(self, model: type) -> ModelSchema:
        primary = model._meta.primary_key
        keys = (
            set(primary.field_names)
            if isinstance(primary, pw.CompositeKey)
            else {primary.name}
            if primary is not False
            else set()
        )
        fields = []
        for item in model._meta.sorted_fields:
            numeric = item.rel_field if isinstance(item, pw.ForeignKeyField) else item
            bounds = {}
            if isinstance(numeric, pw.IntegerField):
                bits = (
                    64
                    if isinstance(numeric, pw.BigIntegerField)
                    else 16
                    if isinstance(numeric, pw.SmallIntegerField)
                    else 32
                )
                bounds = {"minimum": -(2 ** (bits - 1)), "maximum": 2 ** (bits - 1) - 1}
            # Use __data__ rather than relationship attributes to avoid lazy queries.
            fields.append(
                Field(
                    name=item.name,
                    python_type=self._type(item),
                    nullable=item.null,
                    primary_key=item.name in keys,
                    generated=isinstance(item, pw.AutoField),
                    has_default=item.default is not None,
                    max_length=getattr(item, "max_length", None),
                    multiline=isinstance(item, pw.TextField),
                    choices=tuple(str(choice[0]) for choice in (item.choices or ())),
                    foreign_key=f"{item.rel_model._meta.table_name}.{item.rel_field.name}"
                    if isinstance(item, pw.ForeignKeyField)
                    else None,
                    **bounds,
                )
            )
        return ModelSchema(name=model._meta.table_name, fields=tuple(fields))

    def _record(self, model: type, item: Any, *, schema=None) -> dict[str, Any]:
        return {
            field.name: item.__data__.get(field.name)
            for field in (schema or self.describe(model)).fields
        }

    async def _run(self, model: type, operation: Callable[[], Any], *, write: bool = False) -> Any:
        def run() -> Any:
            database = model._meta.database
            # Open and close in the SAME worker; Peewee connections are thread-local.
            with database.connection_context():
                transaction = nullcontext()
                if write:
                    if guarded() and isinstance(database, pw.SqliteDatabase):
                        transaction = database.atomic("IMMEDIATE")
                    else:
                        transaction = database.atomic()
                with transaction:
                    return operation()

        try:
            return await run_sync(run)
        except pw.IntegrityError as exc:
            raise Conflict("The operation conflicts with a database constraint.") from exc
        except (pw.DataError, OverflowError) as exc:
            raise ValidationError({"__all__": "The database rejected these values."}) from exc

    def _where(self, model: type, key: Mapping[str, Any]) -> Any:
        conditions = [getattr(model, name) == value for name, value in key.items()]
        condition = conditions[0]
        for part in conditions[1:]:
            condition = condition & part
        return condition

    def _locked_get(self, model, key):
        query = model.select().where(self._where(model, key))
        if guarded() and not isinstance(model._meta.database, pw.SqliteDatabase):
            query = query.for_update()
        return query.first()

    async def list(self, model: type, query: Query) -> RecordPage:
        return await self._list(model, query)

    def _filtered_select(self, model, query, *columns):
        def column(name):
            return getattr(model, name)

        statement = model.select(*columns)
        for condition in self._filter_conditions(model, query):
            statement = statement.where(condition)
        if query.filters:
            statement = statement.where(*predicates(query, column, peewee=True))
        search = search_predicate(query, column, peewee=True)
        if search is not None:
            statement = statement.where(search)
        return statement

    async def aggregate(
        self, model: type, query: Query, *, field: str | None = None, group_by: str | None = None
    ) -> list[AggregateRow]:
        schema = validate_query(self, model, query)
        validate_aggregate(schema, field, group_by)

        def operation() -> list[AggregateRow]:
            count = pw.fn.COUNT(pw.SQL("*"))
            columns = [count.alias("count")]
            if field is not None:
                value = getattr(model, field)
                columns.extend(
                    (
                        pw.fn.COUNT(value).alias("non_null"),
                        pw.fn.SUM(value).alias("sum"),
                        pw.fn.AVG(value).alias("avg"),
                        pw.fn.MIN(value).alias("min"),
                        pw.fn.MAX(value).alias("max"),
                    )
                )
            if group_by is not None:
                group = getattr(model, group_by)
                columns.append(group.alias("group"))
            statement = self._filtered_select(model, query, *columns)
            if group_by is not None:
                statement = (
                    statement.group_by(group)
                    .order_by(count.desc(), group.asc())
                    .limit(GROUP_LIMIT + 1)
                )
            return [AggregateRow(**row) for row in statement.dicts()]

        try:
            return await self._run(model, operation)
        except (pw.OperationalError, ValidationError) as exc:
            cause = exc.__cause__ if isinstance(exc, ValidationError) else exc
            error = getattr(cause, "orig", cause)
            if numeric_overflow(error):
                raise OverflowError from exc
            raise

    async def _list(self, model, query, *, after=None, before=None, window=False, simple=False):
        schema = validate_query(self, model, query)
        if window:
            validate_window(schema, query, after, before)

        def operation() -> RecordPage:
            def column(name):
                return getattr(model, name)

            unpaged = self._filtered_select(model, query, *map(column, query.columns or ()))
            statement = paginate(
                unpaged,
                query,
                schema,
                column,
                after=after,
                before=before,
                window=window,
                simple=simple,
            )
            records = [
                query.project(self._record(model, item, schema=schema)) for item in statement
            ]
            if window:
                return finish_window(schema, query, records, after, before)
            if simple:
                return finish_slice(query, records)
            total = known_total(query, records)
            return RecordPage(records, unpaged.count() if total is None else total)

        return await self._run(model, operation)

    async def get(self, model: type, key: Mapping[str, Any]) -> dict[str, Any] | None:
        self.describe(model).validate_key(key)

        def operation() -> dict[str, Any] | None:
            item = model.get_or_none(self._where(model, key))
            return self._record(model, item) if item is not None else None

        return await self._run(model, operation)

    # These exact readers share the same record visibility for picker label lookups.
    _native_reads = (get, list, WindowReads.list_slice, PeeweeRelations.related)

    def _supports_import_batch(self, model):
        return (
            getattr(self._where, "__func__", None) is PeeweeAdapter._where
            and getattr(model.get_or_none, "__func__", None) is pw.Model.get_or_none.__func__
            and getattr(model.get, "__func__", None) is pw.Model.get.__func__
        )

    async def create(self, model: type, values: Mapping[str, Any]) -> dict[str, Any]:
        self.describe(model).validate_values(values, creating=True)

        def operation() -> dict[str, Any]:
            item = model.create(**values)
            return self._record(model, item)

        return await self._run(model, operation, write=True)

    async def update(
        self, model: type, key: Mapping[str, Any], values: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.describe(model).validate_key(key)
        self.describe(model).validate_values(values, creating=False)

        def operation() -> dict[str, Any]:
            item = self._locked_get(model, key)
            if item is None:
                raise NotFound("Record not found.")
            check_record(model, self._record(model, item))
            if values:
                for name, value in values.items():
                    setattr(item, name, value)
                item.save(only=[getattr(model, name) for name in values])
            return self._record(model, item)

        return await self._run(model, operation, write=True)

    async def delete(self, model: type, key: Mapping[str, Any]) -> None:
        self.describe(model).validate_key(key)

        def operation() -> None:
            item = self._locked_get(model, key)
            if item is None:
                raise NotFound("Record not found.")
            item.delete_instance()

        await self._run(model, operation, write=True)
