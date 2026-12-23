from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import String, func, inspect, or_, select
from sqlalchemy.orm import Session, with_parent

from quite_admin.concurrency import check_record, check_relation, guarded, sqlite_session_lock
from quite_admin.errors import Conflict, NotFound
from quite_admin.relations import Junction, Relation
from quite_admin.schema import Query, RecordPage

from ._queries import ordering as order_expressions
from ._queries import predicates
from ._relations import selection_batches, validate_selections
from ._sql_metadata import _unique, junction_fields


def _target_keys(schema, rows):
    # A relationship revision covers identities only. Reading other attributes
    # here would trigger a separate load for every row with deferred columns.
    fields = schema.primary_keys
    return [{f.name: getattr(row, f.name) for f in fields} for row in rows if row is not None]


def _lock_targets(session, target, schema, keys):
    # A host Session may enforce additional record policies in get().
    pk, batches = selection_batches(
        schema, keys, enabled=getattr(session.get, "__func__", None) is Session.get
    )
    indexed = {}
    for batch in batches:
        column = getattr(target, pk)
        statement = (
            select(target)
            .where(column.in_(batch))
            .order_by(column)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        indexed.update((getattr(row, pk), row) for row in session.scalars(statement).unique())
    return [
        indexed[key[pk]]
        if pk is not None and key[pk] in indexed
        else session.get(target, dict(key), with_for_update=True)
        for key in keys
    ]


class SQLAlchemyRelations:
    async def related_batch(self, model, name, keys, *, limit=10001, columns=None):
        from sqlalchemy import tuple_
        from sqlalchemy.orm import aliased

        from ._batch import batch_fields, finish_batch, prepare_batch

        schema, target_schema, relation = prepare_batch(self, model, name, keys, limit, columns)
        if not keys:
            return finish_batch(schema, target_schema, keys, [], limit, columns)
        source, target = aliased(model), aliased(relation.target)
        source_columns = [getattr(source, field.name) for field in schema.primary_keys]
        expressions = [column.label(f"qa_parent_{i}") for i, column in enumerate(source_columns)]
        expressions.extend(
            getattr(target, field.name).label(f"qa_target_{i}")
            for i, field in enumerate(batch_fields(target_schema, columns))
        )
        values = [tuple(key[field.name] for field in schema.primary_keys) for key in keys]
        condition = (
            source_columns[0].in_([value[0] for value in values])
            if len(source_columns) == 1
            else tuple_(*source_columns).in_(values)
        )
        statement = (
            select(*expressions)
            .select_from(source)
            .join(getattr(source, name).of_type(target))
            .where(condition)
            .order_by(
                *source_columns,
                *(getattr(target, field.name) for field in target_schema.primary_keys),
            )
            .limit(limit)
        )

        def operation(session):
            return finish_batch(
                schema,
                target_schema,
                keys,
                session.execute(statement).mappings().all(),
                limit,
                columns,
            )

        return await self._run(operation, read=True)

    def relations(self, model: type) -> tuple[Relation, ...]:
        result = []
        for item in inspect(model).relationships:
            reverse = item.direction.name == "ONETOMANY"
            source = (
                tuple(
                    attribute.key
                    for column in item.local_columns
                    for attribute in inspect(model).column_attrs
                    if column in attribute.columns
                )
                if not reverse and item.secondary is None
                else ()
            )
            target = (
                tuple(
                    attribute.key
                    for column in item.remote_side
                    for attribute in inspect(item.mapper.class_).column_attrs
                    if column in attribute.columns
                )
                if reverse
                else ()
            )
            nullable = all(
                column.nullable for column in (item.remote_side if reverse else item.local_columns)
            )
            result.append(
                Relation(
                    item.key,
                    item.mapper.class_,
                    "many_to_many"
                    if item.secondary is not None
                    else "one_to_many"
                    if reverse and item.uselist
                    else "one_to_one"
                    if not item.uselist and (reverse or source and self._unique_fk(model, source))
                    else "many_to_one",
                    source_fields=source,
                    target_fields=target,
                    source_key_fields=self._attribute_names(model, item.local_columns),
                    target_key_fields=self._attribute_names(
                        item.mapper.class_,
                        item.remote_side
                        if item.secondary is None
                        else {left for left, right in item.secondary_synchronize_pairs},
                    ),
                    through=item.secondary.fullname if item.secondary is not None else None,
                    junction=self._junction(item) if item.secondary is not None else None,
                    can_detach=(item.secondary is not None or nullable)
                    and "delete-orphan" not in item.cascade,
                    read_only=item.viewonly or item.lazy in {"dynamic", "write_only"},
                    mutates_target=reverse,
                )
            )
        return tuple(result)

    def _junction(self, relation):

        table = relation.secondary
        junction = Junction(
            table.fullname,
            junction_fields(table),
            tuple(right.name for left, right in relation.synchronize_pairs),
            tuple(right.name for left, right in relation.secondary_synchronize_pairs),
            table,
        )
        return self._normalize_junction(junction)

    def _normalize_junction(self, junction):
        from dataclasses import replace

        table = junction.model
        mapped = [item for item in self.discover() if inspect(item).local_table is table]
        if len(mapped) == 1:
            model = mapped[0]
            junction = replace(
                junction,
                model=model,
                fields=self.describe(model).fields,
                source_fields=self._attribute_names(
                    model, {table.c[name] for name in junction.source_fields}
                ),
                target_fields=self._attribute_names(
                    model, {table.c[name] for name in junction.target_fields}
                ),
            )
        return junction

    @staticmethod
    def _attribute_names(model, columns):
        return tuple(
            attribute.key
            for attribute in inspect(model).column_attrs
            if any(column in columns for column in attribute.columns)
        )

    def schema_relations(self, model):
        # Include physical FKs even when no ORM relationship() was declared.
        from dataclasses import replace

        from ._sql_metadata import SQLRelationMetadata

        result = list(self.relations(model))
        tables = {}
        for item in self.discover():
            tables.setdefault(inspect(item).local_table, []).append(item)
        source_table = inspect(model).local_table
        for link in SQLRelationMetadata()._links(source_table).values():
            targets = tables.get(link.relation.target, ())
            if len(targets) != 1:
                continue
            target = targets[0]
            source_fields = self._attribute_names(
                model, {source_table.c[name] for name in link.local}
            )
            target_fields = self._attribute_names(
                target, {link.relation.target.c[name] for name in link.remote}
            )
            result.append(
                replace(
                    link.relation,
                    target=target,
                    source_key_fields=source_fields,
                    target_key_fields=target_fields,
                    junction=self._normalize_junction(link.relation.junction)
                    if link.relation.junction is not None
                    else None,
                )
            )
        return tuple(result)

    def _unique_fk(self, model: type, names: tuple[str, ...]) -> bool:
        table = inspect(model).local_table
        columns = {inspect(model).column_attrs[name].columns[0].name for name in names}
        return _unique(table, columns)

    async def related(
        self, model: type, name: str, key: Mapping[str, Any], query: Query
    ) -> RecordPage:
        prop = inspect(model).relationships[name]
        target = prop.mapper.class_
        self.describe(model).validate_key(key)
        schema = self.describe(target)
        query.validate(schema)

        def operation(session):
            parent = session.get(model, dict(key))
            if parent is None:
                raise NotFound("Record not found.")
            if prop.direction.name == "MANYTOONE" and any(
                getattr(parent, field) is None
                for field in self._attribute_names(model, prop.local_columns)
            ):
                return RecordPage([], 0)
            statement = (
                select(*(getattr(target, field).label(field) for field in query.columns))
                if query.columns
                else select(target)
            )
            statement = statement.where(with_parent(parent, getattr(model, name)))
            statement = statement.where(*predicates(query, lambda field: getattr(target, field)))
            if query.search and query.search_fields:
                statement = statement.where(
                    or_(
                        *(
                            getattr(target, field)
                            .cast(String)
                            .icontains(query.search, autoescape=True)
                            for field in query.search_fields
                        )
                    )
                )
            total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
            statement = statement.order_by(
                *order_expressions(query, schema, lambda field: getattr(target, field))
            )
            statement = statement.offset(query.offset).limit(query.limit)
            if query.columns:
                return RecordPage(
                    [dict(row) for row in session.execute(statement).mappings()], total
                )
            rows = session.scalars(statement).unique().all()
            return RecordPage(
                [query.project(self._record(target, row, schema=schema)) for row in rows], total
            )

        return await self._run(operation, read=True)

    async def save_relations(
        self,
        model: type,
        values: Mapping[str, Any],
        selections: Mapping[str, list[Mapping[str, Any]]],
        *,
        key: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.describe(model).validate_values(values, creating=key is None)
        if key is not None:
            self.describe(model).validate_key(key)
        available = validate_selections(self, self.relations(model), selections)

        def operation(session):
            with session.begin():
                sqlite_session_lock(session)
                parent = (
                    session.get(model, dict(key), with_for_update=True)
                    if key is not None
                    else model()
                )
                if parent is None:
                    raise NotFound("Record not found.")
                if key is not None and guarded():
                    check_record(model, self._record(model, parent))
                    for relation_name in selections:
                        prop = inspect(model).relationships[relation_name]
                        linked = getattr(parent, relation_name)
                        previous = (
                            list(linked) if prop.uselist else [linked] if linked is not None else []
                        )
                        target = available[relation_name].target
                        schema = self.describe(target)
                        keys = _target_keys(schema, previous)
                        locked = _lock_targets(session, target, schema, keys)
                        check_relation(model, relation_name, schema, _target_keys(schema, locked))
                session.add(parent)
                with session.no_autoflush:
                    for name, value in values.items():
                        setattr(parent, name, value)
                    for name, keys in selections.items():
                        relation = available[name]
                        if relation.read_only:
                            raise Conflict("This relationship is read only.")
                        prop = inspect(model).relationships[name]
                        if not prop.uselist and len(keys) > 1:
                            raise Conflict("Choose a single related record.")
                        targets = _lock_targets(
                            session, relation.target, self.describe(relation.target), keys
                        )
                        if any(target is None for target in targets):
                            raise NotFound("Related record not found.")
                        current = getattr(parent, name)
                        previous = (
                            list(current)
                            if prop.uselist
                            else [current]
                            if current is not None
                            else []
                        )
                        if (
                            relation.mutates_target
                            and not relation.can_detach
                            and any(item not in targets for item in previous)
                        ):
                            raise Conflict("This relationship cannot be detached.")
                        if (
                            not prop.uselist
                            and not targets
                            and not relation.can_detach
                            and not relation.mutates_target
                        ):
                            raise Conflict("A related record is required.")
                        if (
                            relation.mutates_target
                            and not prop.uselist
                            and current is not None
                            and current not in targets
                        ):
                            # Release a unique child FK before assigning the replacement.
                            # Both flushes remain inside the same transaction.
                            setattr(parent, name, None)
                            session.flush()
                        setattr(
                            parent,
                            name,
                            targets if prop.uselist else targets[0] if targets else None,
                        )
                session.flush()
                session.refresh(parent)
                return self._record(model, parent)

        return await self._run(operation)
