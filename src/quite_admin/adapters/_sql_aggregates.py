"""Use the same SQL predicates for lists and full-selection aggregates."""

from sqlalchemy import String, func, select
from sqlalchemy.exc import DBAPIError

from quite_admin.aggregates import GROUP_LIMIT, AggregateRow
from quite_admin.errors import ValidationError

from ._queries import numeric_overflow, predicates, search_predicate


def filtered_statement(statement, query, column, related):
    def text_column(name):
        return column(name).cast(String)

    # SQLAlchemy 1.3 (GINO) accepts one expression per where() call.
    for expression in predicates(query, column, text_column=text_column):
        statement = statement.where(expression)
    for expression in related:
        statement = statement.where(expression)
    search = search_predicate(query, column, text_column=text_column)
    if search is not None:
        statement = statement.where(search)
    return statement


def aggregate_statement(table, column, field, group_by, *, legacy=False):
    count = func.count()
    metrics = [count]
    if field is not None:
        value = column(field)
        metrics.extend(
            (func.count(value), func.sum(value), func.avg(value), func.min(value), func.max(value))
        )
    if group_by is not None:
        group = column(group_by)
        metrics.append(group)
    statement = (select(metrics) if legacy else select(*metrics)).select_from(table)
    if group_by is not None:
        statement = (
            statement.group_by(group).order_by(count.desc(), group.asc()).limit(GROUP_LIMIT + 1)
        )
    return statement


def aggregate_rows(rows, group_by):
    if group_by is None:
        return [AggregateRow(*row) for row in rows]
    return [AggregateRow(*row[:-1], group=row[-1]) for row in rows]


async def read_aggregates(read):
    """Keep integer overflow explicit instead of casting exact sums to floats."""
    try:
        return await read
    except (DBAPIError, ValidationError) as exc:
        # _run wraps DataError and driver conversion errors in ValidationError.
        cause = exc.__cause__ if isinstance(exc, ValidationError) else exc
        error = cause.orig if isinstance(cause, DBAPIError) else cause
        if numeric_overflow(error):
            raise OverflowError from exc
        raise
