from __future__ import annotations

import warnings
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from anyio import Lock
from sqlalchemy import (
    JSON,
    MetaData,
    Table,
    Text,
    and_,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.types import TypeEngine

from quite_admin._reads import run_sync
from quite_admin.aggregates import AggregateRow, validate_aggregate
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

from ._queries import validate_query
from ._sql_aggregates import (
    aggregate_rows,
    aggregate_statement,
    filtered_statement,
    read_aggregates,
)
from ._sql_metadata import related_predicates
from ._sql_pagination import sorted_page
from ._sql_relations import SQLRelations
from ._sql_timeout import read_timeout, validate_timeout
from ._sql_types import integer_bounds


class SQLAdapter(CheckedWrites, SQLRelations, WindowReads):
    """Reflect SQL tables without importing any ORM models.

    Works with any ORM's database, using a separate SQLAlchemy Engine for access.
    Writes use database defaults and constraints; Python-side ORM hooks don't run.
    """

    supports_related_filters = True
    supports_key_search = True
    supported_filter_operators = FILTER_OPERATORS

    def __init__(
        self,
        engine: Engine | AsyncEngine,
        *,
        include_tables: Iterable[str] | None = None,
        exclude_tables: Iterable[str] = (),
        schema: str | None = None,
        column_types: Mapping[str, Mapping[str, TypeEngine[Any]]] | None = None,
        query_timeout: float | None = None,
    ) -> None:
        self.engine = engine
        self.query_timeout = validate_timeout(query_timeout)
        self.include_tables = tuple(include_tables) if include_tables is not None else None
        self.exclude_tables = frozenset(exclude_tables)
        self.schema = schema
        self.column_types = {name: dict(columns) for name, columns in (column_types or {}).items()}
        if any(
            not isinstance(type_, TypeEngine)
            for columns in self.column_types.values()
            for type_ in columns.values()
        ):
            raise TypeError("column_types values must be SQLAlchemy type instances.")
        self._metadata: MetaData | None = None
        self._lock = Lock()

    async def _run(self, operation: Callable[[Connection], Any], *, write: bool = False) -> Any:
        def execute(connection):
            if write and guarded() and connection.dialect.name == "sqlite":
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            with read_timeout(connection, None if write else self.query_timeout):
                return operation(connection)

        try:
            if isinstance(self.engine, AsyncEngine):
                async with self.engine.begin() if write else self.engine.connect() as connection:
                    return await connection.run_sync(execute)

            def run() -> Any:
                with self.engine.begin() if write else self.engine.connect() as connection:
                    return execute(connection)

            return await run_sync(run)
        except IntegrityError as exc:
            raise Conflict("The operation conflicts with a database constraint.") from exc
        except (DataError, OverflowError) as exc:
            raise ValidationError({"__all__": "The database rejected these values."}) from exc

    async def refresh(self) -> None:
        """Atomically replace cached metadata, e.g. after a host-managed migration."""
        async with self._lock:
            await self._reflect()

    async def _reflect(self) -> None:
        metadata = MetaData(schema=self.schema)

        def reflect(connection: Connection) -> None:
            metadata.reflect(
                bind=connection,
                views=False,
                resolve_fks=False,
                only=lambda name, meta: (
                    not name.lower().startswith("quiteadmin_")
                    and name not in self.exclude_tables
                    and (self.include_tables is None or name in self.include_tables)
                ),
            )

        await self._run(reflect)
        for name, columns in self.column_types.items():
            if name not in metadata.tables:
                raise ValueError(f"Unknown table in column_types: {name}")
            table = metadata.tables[name]
            for column, type_ in columns.items():
                if column not in table.c:
                    raise ValueError(f"Unknown column in column_types: {name}.{column}")
                table.c[column].type = type_
        skipped = sorted(
            table.fullname for table in metadata.tables.values() if not table.primary_key.columns
        )
        if skipped:
            warnings.warn(
                "Skipping reflected tables without primary keys: " + ", ".join(skipped),
                RuntimeWarning,
                stacklevel=2,
            )
        self._metadata = metadata
        self._relation_snapshot = None

    async def discover(self) -> Iterable[Table]:
        if self._metadata is None:
            async with self._lock:
                if self._metadata is None:
                    await self._reflect()
        return tuple(table for table in self._metadata.tables.values() if table.primary_key.columns)

    def resolve_model(self, model: Table) -> Table:
        """Resolve registered table descriptors against the current reflected metadata."""
        if self._metadata is None:
            return model
        return self._metadata.tables.get(model.fullname, model)

    def describe(self, model: Table) -> ModelSchema:
        fields = []
        for column in model.columns:
            try:
                python_type = column.type.python_type
            except (NotImplementedError, AttributeError):
                python_type = object
            default = column.server_default is not None
            generated = (
                column.computed is not None
                or column.identity is not None
                or (
                    column.primary_key
                    and (
                        default
                        or (
                            python_type is int
                            and len(model.primary_key.columns) == 1
                            and column.autoincrement is not False
                        )
                    )
                )
            )
            enum_class = getattr(column.type, "enum_class", None)
            is_json = isinstance(column.type, JSON)
            fields.append(
                Field(
                    name=column.name,
                    python_type=object if is_json else enum_class or python_type,
                    kind="json" if is_json else None,
                    nullable=column.nullable,
                    primary_key=column.primary_key,
                    generated=generated,
                    read_only=column.computed is not None or column.identity is not None,
                    has_default=default,
                    max_length=getattr(column.type, "length", None),
                    multiline=isinstance(column.type, Text),
                    choices=() if enum_class else tuple(getattr(column.type, "enums", ()) or ()),
                    foreign_key=next((fk.target_fullname for fk in column.foreign_keys), None),
                    **integer_bounds(
                        column.type,
                        sqlite_key=self.engine.dialect.name == "sqlite"
                        and (column.primary_key or bool(column.foreign_keys)),
                    ),
                )
            )
        return ModelSchema(model.name, tuple(fields))

    @staticmethod
    def _where(model: Table, key: Mapping[str, Any]) -> Any:
        return and_(*(model.c[name] == value for name, value in key.items()))

    async def list(self, model: Table, query: Query) -> RecordPage:
        return await self._list(model, query)

    def _filtered(self, statement, model, query):
        related = related_predicates(model, query, self._links(model)) if query.related else ()
        return filtered_statement(statement, query, model.c.__getitem__, related)

    async def aggregate(
        self, model: Table, query: Query, *, field: str | None = None, group_by: str | None = None
    ) -> list[AggregateRow]:
        schema = validate_query(self, model, query)
        validate_aggregate(schema, field, group_by)

        def operation(connection: Connection):
            statement = aggregate_statement(model, model.c.__getitem__, field, group_by)
            rows = connection.execute(self._filtered(statement, model, query))
            return aggregate_rows(rows, group_by)

        return await read_aggregates(self._run(operation))

    async def _list(self, model, query, *, after=None, before=None, window=False, simple=False):
        schema = validate_query(self, model, query)
        if window:
            validate_window(schema, query, after, before)

        def operation(connection: Connection) -> RecordPage:
            projection = (
                select(*(model.c[name] for name in query.columns))
                if query.columns
                else select(model)
            )
            unpaged = self._filtered(projection, model, query)
            statement = sorted_page(
                projection,
                unpaged,
                model,
                query,
                schema,
                model.c.__getitem__,
                after=after,
                before=before,
                window=window,
                simple=simple,
            )
            rows = connection.execute(statement).mappings()
            records = [query.project(row) for row in rows]
            if window:
                return finish_window(schema, query, records, after, before)
            if simple:
                return finish_slice(query, records)
            total = known_total(query, records)
            if total is None:
                total = connection.scalar(select(func.count()).select_from(unpaged.subquery()))
            return RecordPage(records, total or 0)

        return await self._run(operation)

    async def get(self, model: Table, key: Mapping[str, Any]) -> dict[str, Any] | None:
        self.describe(model).validate_key(key)

        def operation(connection: Connection) -> dict[str, Any] | None:
            row = (
                connection.execute(select(model).where(self._where(model, key))).mappings().first()
            )
            return dict(row) if row is not None else None

        return await self._run(operation)

    # These exact readers share the same record visibility for picker label lookups.
    _native_reads = (get, list, WindowReads.list_slice, SQLRelations.related)
    _physical_foreign_keys = True

    def _supports_import_batch(self, model):
        return self._where is SQLAdapter._where

    async def create(self, model: Table, values: Mapping[str, Any]) -> dict[str, Any]:
        self.describe(model).validate_values(values, creating=True)

        def operation(connection: Connection) -> dict[str, Any]:
            result = connection.execute(insert(model).values(**values))
            key = dict(
                zip(
                    (column.name for column in model.primary_key.columns),
                    result.inserted_primary_key,
                    strict=True,
                )
            )
            row = connection.execute(select(model).where(self._where(model, key))).mappings().one()
            return dict(row)

        return await self._run(operation, write=True)

    async def update(
        self, model: Table, key: Mapping[str, Any], values: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.describe(model).validate_key(key)
        self.describe(model).validate_values(values, creating=False)

        def operation(connection: Connection) -> dict[str, Any]:
            statement = select(model).where(self._where(model, key))
            current = connection.execute(statement.with_for_update()).mappings().first()
            if current is None:
                raise NotFound("Record not found.")
            check_record(model, current)
            if values:
                connection.execute(update(model).where(self._where(model, key)).values(**values))
            return dict(connection.execute(statement).mappings().one())

        return await self._run(operation, write=True)

    async def delete(self, model: Table, key: Mapping[str, Any]) -> None:
        self.describe(model).validate_key(key)

        def operation(connection: Connection) -> None:
            found = connection.execute(
                select(model).where(self._where(model, key)).with_for_update()
            ).first()
            if found is None:
                raise NotFound("Record not found.")
            connection.execute(delete(model).where(self._where(model, key)))

        await self._run(operation, write=True)
