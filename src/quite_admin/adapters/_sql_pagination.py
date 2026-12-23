"""Sorted pages for SQLAlchemy Core, ORM and the isolated GINO adapter."""

from sqlalchemy import Table, and_

from quite_admin.pagination import window_fields, window_ordering

from ._queries import ordering, paginate


def sorted_page(
    projection,
    statement,
    table,
    query,
    schema,
    column,
    *,
    after,
    before,
    window,
    simple=False,
    legacy=False,
):
    """Sort a narrow projection, then fetch the requested columns in the same statement."""

    def limited(selection):
        return paginate(
            selection,
            query,
            schema,
            column,
            after=after,
            before=before,
            window=window,
            simple=simple,
        )

    if not query.order_by or not isinstance(table, Table):
        return limited(statement)

    fields = window_fields(schema, query)
    order = fields[0]
    if order.primary_key or order.read_only:
        return limited(statement)

    boundary = after if after is not None else before
    reverse = before is not None
    if (
        window
        and boundary is not None
        and not order.nullable
        and order.kind in {"date", "datetime", "time", "integer", "number"}
    ):
        # The strict cursor test includes an OR for ties. Give the planner an
        # inclusive range it can seek to without scanning all preceding keys.
        value = boundary[order.name]
        key = column(order.name)
        statement = statement.where(key <= value if query.descending != reverse else key >= value)

    # Only ordinary table projections with a unique, complete identity can be
    # joined back safely. Keep entity queries and large export batches unchanged.
    if (
        not query.columns
        or query.limit > 100
        or len(table.primary_key) != len(schema.primary_keys)
        or not set(query.columns).difference(field.name for field in fields)
        or any(field.nullable for field in schema.primary_keys)
    ):
        return limited(statement)

    keys = [column(field.name).label(field.name) for field in fields]
    narrow = statement.with_only_columns(keys) if legacy else statement.with_only_columns(*keys)
    page = limited(narrow).alias()
    join = and_(*(column(field.name) == page.c[field.name] for field in schema.primary_keys))
    # SQL does not guarantee that a join preserves the order of its input.
    page_order = (
        window_ordering(schema, query, reverse, page.c.__getitem__)
        if window
        else ordering(query, schema, page.c.__getitem__)
    )
    return projection.select_from(table.join(page, join)).order_by(*page_order)
