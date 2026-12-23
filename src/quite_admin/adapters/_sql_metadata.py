"""SQLAlchemy table metadata shared by SQL reflection and GINO 1.x.

Keep this module compatible with SQLAlchemy 1.3 as well as 2.x.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import Column, Integer, Table, and_, exists
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.exc import NoReferencedTableError

from quite_admin.errors import Conflict
from quite_admin.relations import Junction, Relation
from quite_admin.schema import Field


@dataclass(frozen=True)
class _Link:
    relation: Relation
    local: tuple[str, ...]
    remote: tuple[str, ...]
    reverse: bool = False
    through: Table | None = None
    through_local: tuple[str, ...] = ()
    through_remote: tuple[str, ...] = ()


def _unique(table, columns):
    return (
        set(columns) == {c.name for c in table.primary_key.columns}
        or any(
            getattr(c, "__visit_name__", "") == "unique_constraint"
            and set(columns) == {column.name for column in c.columns}
            for c in table.constraints
        )
        or any(
            index.unique
            and all(isinstance(expression, Column) for expression in index.expressions)
            and not any(name.endswith("_where") for name in index.dialect_kwargs)
            and set(columns) == {column.name for column in index.columns}
            for index in table.indexes
        )
    )


def _name(value):
    return re.sub(r"[^a-zA-Z0-9_-]", "_", value)


class SQLRelationMetadata:
    def _links(self, model):
        return self._links_many((model,))[model]

    def _links_many(self, models):
        """Describe all requested tables in one pass over each metadata snapshot."""
        links = {model: [] for model in models}
        metadata = {id(model.metadata): model.metadata for model in links}
        tables = [table for item in metadata.values() for table in item.tables.values()]
        for table in sorted(tables, key=lambda item: item.fullname):
            if not table.primary_key.columns:
                continue
            constraints = sorted(
                table.foreign_key_constraints, key=lambda item: tuple(c.name for c in item.columns)
            )
            resolved = []
            for constraint in constraints:
                try:
                    target = constraint.referred_table
                except NoReferencedTableError:
                    continue
                if not target.primary_key.columns:
                    continue
                local = tuple(element.parent.name for element in constraint.elements)
                remote = tuple(element.column.name for element in constraint.elements)
                resolved.append((target, local, remote))
                if table in links:
                    name = _name("to_" + target.name + "_by_" + "_".join(local))
                    links[table].append(
                        _Link(
                            Relation(
                                name,
                                target,
                                "one_to_one" if _unique(table, local) else "many_to_one",
                                source_fields=local,
                                source_key_fields=local,
                                target_key_fields=remote,
                                can_detach=all(table.c[n].nullable for n in local),
                                read_only=bool(
                                    set(local) & {c.name for c in table.primary_key.columns}
                                ),
                            ),
                            local,
                            remote,
                        )
                    )
                if target in links:
                    name = _name("from_" + table.name + "_by_" + "_".join(local))
                    links[target].append(
                        _Link(
                            Relation(
                                name,
                                table,
                                "one_to_one" if _unique(table, local) else "one_to_many",
                                target_fields=local,
                                source_key_fields=remote,
                                target_key_fields=local,
                                can_detach=all(table.c[n].nullable for n in local),
                                mutates_target=True,
                                read_only=bool(
                                    set(local) & {c.name for c in table.primary_key.columns}
                                ),
                            ),
                            remote,
                            local,
                            reverse=True,
                        )
                    )
            # Only pure junctions have an unambiguous many-to-many write contract.
            if len(resolved) != 2:
                continue
            covered = set(resolved[0][1]) | set(resolved[1][1])
            if covered != {c.name for c in table.columns} or not _unique(table, covered):
                continue
            for left, right in (resolved, resolved[::-1]):
                if left[0] in links:
                    target, target_columns, target_remote = right
                    links[left[0]].append(
                        _Link(
                            Relation(
                                _name(target.name + "_via_" + table.name + "_" + "_".join(left[1])),
                                target,
                                "many_to_many",
                                source_key_fields=left[2],
                                target_key_fields=target_remote,
                                through=table.fullname,
                                junction=Junction(
                                    table.fullname,
                                    junction_fields(table),
                                    left[1],
                                    target_columns,
                                    table,
                                ),
                            ),
                            left[2],
                            target_remote,
                            through=table,
                            through_local=left[1],
                            through_remote=target_columns,
                        )
                    )
        return {
            model: {link.relation.name: link for link in items} for model, items in links.items()
        }


def junction_changes(link, parent, previous, selected):
    """Write only changed pairs. A retained pair can have its own dependent rows."""
    owner = {
        column: parent[local] for column, local in zip(link.through_local, link.local, strict=True)
    }

    def keys(rows):
        return dict.fromkeys(tuple(row[name] for name in link.remote) for row in rows)

    current = keys(previous)
    desired = keys(selected)
    additions = []
    for key in desired:
        # Existing pairs already matched under the database's collation.
        if key in current:
            continue
        target = dict(zip(link.through_remote, key, strict=True))
        # Both composite FKs may include the same physical junction column.
        if any(owner[name] != target[name] for name in owner.keys() & target.keys()):
            raise Conflict("Invalid relationship selection.")
        additions.append(target | owner)
    for key in current:
        if key not in desired:
            values = dict(zip(link.through_remote, key, strict=True)) | owner
            condition = and_(*(link.through.c[name] == value for name, value in values.items()))
            yield link.through.delete().where(condition)
    for values in additions:
        yield link.through.insert().values(values)


def related_predicates(model, query, links):
    """Match related records without duplicating source rows."""
    for item in query.related:
        link = links[item.relation]
        target = link.relation.target.alias()
        conditions = [target.c[name] == value for name, value in item.key.items()]
        statement = target.select()
        # Keep the original column-to-column comparison for collated text keys.
        if (
            link.through is None
            and not link.reverse
            and len(link.local) == 1
            and isinstance(model.c[link.local[0]].type, (Integer, PGUUID))
            and isinstance(target.c[link.remote[0]].type, (Integer, PGUUID))
        ):
            # The validated target PK identifies at most one row. An independent
            # lookup lets PostgreSQL scan/sort the source in parallel. Keep the
            # target read: missing or inaccessible rows must never match.
            remote = target.c[link.remote[0]]
            lookup = statement.where(and_(*conditions)).correlate(None)
            if hasattr(lookup, "scalar_subquery"):
                value = lookup.with_only_columns(remote).scalar_subquery()
            else:  # GINO / SQLAlchemy 1.3
                value = lookup.with_only_columns([remote]).as_scalar()
            yield model.c[link.local[0]] == value
            continue
        if link.through is not None:
            through = link.through.alias()
            statement = statement.select_from(
                target.join(
                    through,
                    and_(
                        *(
                            target.c[remote] == through.c[column]
                            for remote, column in zip(link.remote, link.through_remote, strict=True)
                        )
                    ),
                )
            )
            conditions.extend(
                through.c[column] == model.c[local]
                for column, local in zip(link.through_local, link.local, strict=True)
            )
        else:
            conditions.extend(
                target.c[remote] == model.c[local]
                for local, remote in zip(link.local, link.remote, strict=True)
            )
        yield exists(statement.where(and_(*conditions)).correlate(model))


def junction_fields(table):
    """Physical read-only metadata, also for junctions without a primary key."""
    result = []
    for column in table.columns:
        try:
            python_type = column.type.python_type
        except (AttributeError, NotImplementedError):
            python_type = object
        result.append(
            Field(
                name=column.name,
                python_type=python_type,
                primary_key=column.primary_key,
                nullable=column.nullable,
                foreign_key=next((fk.target_fullname for fk in column.foreign_keys), None),
                choices=tuple(getattr(column.type, "enums", ()) or ())
                if getattr(column.type, "enum_class", None) is None
                else (),
            )
        )
    return tuple(result)
