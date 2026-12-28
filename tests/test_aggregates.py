"""Contract for full-selection aggregates, independent of list pagination."""

from dataclasses import replace
from decimal import Decimal
from types import ModuleType

import pytest

from quite_admin import AggregateAdapter, AggregateRow, Filter, Query, RelatedFilter
from quite_admin.aggregates import GROUP_LIMIT

from . import test_relations as relations

related_backend = relations.related_backend


async def test_aggregate_uses_the_entire_filtered_selection(backend, monkeypatch):
    adapter, model = backend
    assert isinstance(adapter, AggregateAdapter)
    first = await adapter.create(model, {"name": "By key", "count": -2})
    for name, count, active in (
        ("Tea 10%", 3, True),
        ("Tea 100", 8, True),
        ("Coffee 5%", 7, False),
        ("Juice 25%", 100, True),
    ):
        await adapter.create(model, {"name": name, "count": count, "active": active})
    query = Query(
        search="%",
        search_fields=("name",),
        search_key={"id": first["id"]},
        filters=(Filter("active", "eq", True), Filter("count", "lt", 10)),
        columns=("name",),
        order_by="name",
        descending=True,
        offset=1,
        limit=1,
    )
    page = await adapter.list(model, query)
    assert page.total == 2 and len(page.records) == 1

    async def forbidden(*args, **kwargs):
        pytest.fail("Aggregation must run on the database without reading pages")

    for method in ("list", "list_slice", "list_window"):
        monkeypatch.setattr(adapter, method, forbidden)
    assert await adapter.aggregate(model, query) == [AggregateRow(count=2)]
    expected = AggregateRow(count=2, non_null=2, sum=1, avg=0.5, min=-2, max=3)
    assert await adapter.aggregate(model, query, field="count") == [expected]
    grouped = await adapter.aggregate(model, query, field="count", group_by="active")
    assert grouped == [replace(expected, group=True)] and grouped[0].group is True


async def test_aggregate_preserves_empty_null_and_large_numeric_values(backend):
    adapter, model = backend
    query = Query()
    assert await adapter.aggregate(model, query) == [AggregateRow(count=0)]
    assert await adapter.aggregate(model, query, field="count") == [
        AggregateRow(count=0, non_null=0)
    ]
    assert await adapter.aggregate(model, query, group_by="note") == []

    large = 2**53 + 1
    await adapter.create(model, {"name": "large", "count": large})
    await adapter.create(model, {"name": "small", "count": 2})
    await adapter.create(model, {"name": "zero", "count": 0, "note": "known"})
    rows = await adapter.aggregate(model, query, field="count", group_by="note")
    assert len(rows) == 2
    missing, known = rows
    assert missing.group is None and missing.count == missing.non_null == 2
    assert missing.min == 2 and missing.max == large and missing.sum == large + 2
    assert known == AggregateRow(count=1, non_null=1, sum=0, avg=0, min=0, max=0, group="known")


async def test_aggregate_reports_overflow_instead_of_rounding_integer_sums(backend):
    from .databases import server_url

    adapter, model = backend
    await adapter.create(model, {"name": "largest", "count": 2**63 - 1})
    await adapter.create(model, {"name": "two", "count": 2})
    if server_url() is None:
        # SQLite's SUM on integer inputs is limited to signed 64-bit results.
        with pytest.raises(OverflowError):
            await adapter.aggregate(model, Query(), field="count")
    else:
        (row,) = await adapter.aggregate(model, Query(), field="count")
        assert row.sum == 2**63 + 1
    assert await adapter.aggregate(model, Query()) == [AggregateRow(count=2)]


async def test_aggregate_limits_groups_by_size_then_value(backend):
    adapter, model = backend
    for index in reversed(range(GROUP_LIMIT + 2)):
        await adapter.create(model, {"name": str(index), "count": index})
    await adapter.create(model, {"name": "another", "count": GROUP_LIMIT + 1})
    rows = await adapter.aggregate(model, Query(limit=1, offset=2), group_by="count")
    assert rows == [
        AggregateRow(count=2, group=GROUP_LIMIT + 1),
        *(AggregateRow(count=1, group=index) for index in range(GROUP_LIMIT)),
    ]


async def test_aggregate_validates_fields_and_query(backend):
    adapter, model = backend
    for options in (
        {"field": "name"},
        {"field": "active"},
        {"field": "count + 1"},
        {"group_by": "note DESC"},
        {"group_by": "__dict__"},
    ):
        with pytest.raises(ValueError):
            await adapter.aggregate(model, Query(), **options)
    for query in (
        Query(filters=(Filter("count", "gt", "0"),)),
        Query(related=(RelatedFilter("missing", {"id": 1}),)),
        Query(search="x", search_fields=("unknown",)),
        Query(columns=("missing",)),
        Query(order_by="missing"),
        Query(limit=0),
    ):
        with pytest.raises(ValueError):
            await adapter.aggregate(model, query, field="count")


async def test_aggregate_respects_related_filters_and_nullable_foreign_keys(related_backend):
    adapter, models = related_backend
    parent, child, _, tags = await relations.seed(adapter, models)
    parents, children = models["parents"], models["children"]
    tagged = relations.relation_to(adapter, parents, models["tags"], "many_to_many")
    owned = relations.relation_to(adapter, parents, children, "one_to_many")
    await adapter.save_relations(
        parents,
        {},
        {
            tagged.name: [relations.key(adapter, models["tags"], tag) for tag in tags],
            owned.name: [relations.key(adapter, children, child)],
        },
        key=relations.key(adapter, parents, parent),
    )
    await adapter.create(parents, {"name": "Other"})
    await adapter.create(children, {"name": "Orphan"})
    selected = Query(related=(RelatedFilter(tagged.name, {"id": tags[0]["id"]}),))
    assert await adapter.aggregate(parents, selected) == [AggregateRow(count=1)]
    excluded = replace(selected, filters=(Filter("name", "eq", "Other"),))
    assert await adapter.aggregate(parents, excluded) == [AggregateRow(count=0)]

    field = next(field.name for field in adapter.describe(children).fields if field.foreign_key)
    value = parent["id"]
    expected = AggregateRow(count=2, non_null=1, sum=value, avg=value, min=value, max=value)
    assert await adapter.aggregate(children, Query(), field=field) == [expected]
    orphan = Query(filters=(Filter(field, "is_null", True),))
    assert await adapter.aggregate(children, orphan, field=field) == [
        AggregateRow(count=1, non_null=0)
    ]
    forward = relations.relation_to(adapter, children, parents, "many_to_one")
    linked = Query(related=(RelatedFilter(forward.name, {"id": value}),))
    assert await adapter.aggregate(children, linked, field=field) == [replace(expected, count=1)]


async def check_decimal_summary(adapter, model, statements):
    # The average needs one more decimal place than the underlying column.
    for value in (Decimal("2.25"), Decimal("10.50"), None):
        await adapter.create(model, {"category": "goods", "amount": value})
    statements.clear()
    rows = await adapter.aggregate(model, Query(), field="amount", group_by="category")
    assert rows == [
        AggregateRow(
            count=3,
            non_null=2,
            sum=Decimal("12.75"),
            avg=Decimal("6.375"),
            min=Decimal("2.25"),
            max=Decimal("10.50"),
            group="goods",
        )
    ]
    (sql,) = [statement.lower() for statement in statements if "select" in statement.lower()]
    for expression in ("count(", "sum(", "avg(", "min(", "max(", "group by", "order by", "limit"):
        assert expression in sql


@pytest.mark.parametrize("reflection", [False, True])
async def test_decimal_aggregate_is_one_timed_sql_read(tmp_path, reflection):
    from unittest.mock import patch

    from sqlalchemy import Integer, Numeric, String, create_engine, event
    from sqlalchemy.orm import DeclarativeBase, mapped_column, sessionmaker

    from quite_admin.adapters import sql, sqlalchemy

    from .databases import sqlalchemy_url

    class Base(DeclarativeBase):
        pass

    class Price(Base):
        __tablename__ = "prices"
        id = mapped_column(Integer, primary_key=True)
        amount = mapped_column(Numeric(12, 2), nullable=True)
        category = mapped_column(String(50))

    engine = create_engine(sqlalchemy_url(f"sqlite:///{tmp_path}/prices.db"))
    Base.metadata.create_all(engine)
    try:
        if reflection:
            module = sql
            adapter = sql.SQLAdapter(engine)
            model = next(iter(await adapter.discover()))
        else:
            module = sqlalchemy
            adapter = sqlalchemy.SQLAlchemyAdapter(sessionmaker(engine))
            model = Price
        statements = []

        @event.listens_for(engine, "before_cursor_execute")
        def capture(conn, cursor, statement, params, context, many):
            if "prices" in statement:
                statements.append(statement)

        adapter.query_timeout = 5
        with patch.object(module, "read_timeout", wraps=module.read_timeout) as timeout:
            await check_decimal_summary(adapter, model, statements)
            assert timeout.call_args.args[1] == 5
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


async def test_peewee_decimal_aggregate_is_one_sql_read(tmp_path, monkeypatch):
    import peewee as pw

    from quite_admin.adapters.peewee import PeeweeAdapter

    from .databases import peewee_database

    db = peewee_database(pw.SqliteDatabase(str(tmp_path / "prices.db")))

    class Price(pw.Model):
        category = pw.CharField()
        amount = pw.DecimalField(max_digits=12, decimal_places=2, null=True)

        class Meta:
            database = db

    statements = []
    execute = db.execute_sql

    def capture(statement, *args, **kwargs):
        statements.append(statement)
        return execute(statement, *args, **kwargs)

    with db.connection_context():
        db.create_tables([Price])
    try:
        monkeypatch.setattr(db, "execute_sql", capture)
        await check_decimal_summary(PeeweeAdapter(models=[Price]), Price, statements)
    finally:
        with db.connection_context():
            db.drop_tables([Price])


async def test_tortoise_decimal_aggregate_is_one_sql_read(monkeypatch):
    from tortoise import Tortoise, fields
    from tortoise.models import Model

    from quite_admin.adapters.tortoise import TortoiseAdapter

    from .databases import drop_tortoise_tables, tortoise_url

    class Price(Model):
        category = fields.CharField(max_length=50)
        amount = fields.DecimalField(max_digits=12, decimal_places=2, null=True)

    module = ModuleType("price_models")
    module.__models__ = [Price]
    await Tortoise.init(db_url=tortoise_url(), modules={"models": [module]})
    await Tortoise.generate_schemas()
    try:
        statements = []
        execute = Price._meta.db.execute_query_dict

        async def capture(statement, *args, **kwargs):
            statements.append(statement)
            return await execute(statement, *args, **kwargs)

        monkeypatch.setattr(Price._meta.db, "execute_query_dict", capture)
        await check_decimal_summary(TortoiseAdapter(), Price, statements)
    finally:
        await Tortoise.close_connections()
        drop_tortoise_tables([Price])
