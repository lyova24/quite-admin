"""Reflected SQL and legacy GINO share these junction-write contracts."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import Admin, Query
from quite_admin.errors import Conflict

from .helpers import csrf, login, revision


@pytest.fixture(params=["sync", "async"])
async def junction_backend(request, tmp_path):
    # Keep modern imports local so GINO can run the contracts with SQLAlchemy 1.3.
    from sqlalchemy import (
        Column,
        ForeignKeyConstraint,
        Integer,
        MetaData,
        String,
        Table,
        create_engine,
        event,
    )
    from sqlalchemy.ext.asyncio import create_async_engine

    from quite_admin.adapters.sql import SQLAdapter

    from .databases import sqlalchemy_url

    metadata = MetaData()
    for table, scope in (("authors", "team"), ("books", "office")):
        Table(
            table,
            metadata,
            Column(scope, Integer, primary_key=True),
            Column("id", Integer, primary_key=True),
            Column("name", String(50)),
        )
    Table(
        "memberships",
        metadata,
        Column("scope", Integer, primary_key=True),
        Column("writer", Integer, primary_key=True),
        Column("volume", Integer, primary_key=True),
        ForeignKeyConstraint(["scope", "writer"], ["authors.team", "authors.id"]),
        ForeignKeyConstraint(["scope", "volume"], ["books.office", "books.id"]),
    )
    Table(
        "notes",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("scope", Integer),
        Column("writer", Integer),
        Column("volume", Integer),
        ForeignKeyConstraint(
            ["scope", "writer", "volume"],
            ["memberships.scope", "memberships.writer", "memberships.volume"],
            ondelete="CASCADE",
        ),
    )
    asynchronous = request.param == "async"
    if asynchronous:
        engine = create_async_engine(
            sqlalchemy_url(f"sqlite+aiosqlite:///{tmp_path}/links.db", asynchronous=True)
        )
    else:
        engine = create_engine(sqlalchemy_url(f"sqlite:///{tmp_path}/links.db"))
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine if asynchronous else engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    adapter = SQLAdapter(engine, include_tables=metadata.tables)
    try:
        if asynchronous:
            async with engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
        else:
            metadata.create_all(engine)
        yield adapter, {model.name: model for model in await adapter.discover()}
    finally:
        if asynchronous:
            async with engine.begin() as conn:
                await conn.run_sync(metadata.drop_all)
            await engine.dispose()
        else:
            metadata.drop_all(engine)
            engine.dispose()


async def _seed(adapter, models):
    for scope in (1, 2):
        for table, field in (("authors", "team"), ("books", "office")):
            for number in (1, 2, 3):
                await adapter.create(
                    models[table], {field: scope, "id": number, "name": "original"}
                )
    for writer, volume in ((1, 1), (1, 2), (2, 1)):
        pair = {"scope": 1, "writer": writer, "volume": volume}
        await adapter.create(models["memberships"], pair)
        await adapter.create(models["notes"], pair)


async def _pairs(adapter, model):
    rows = (await adapter.list(model, Query())).records
    return {(row["scope"], row["writer"], row["volume"]) for row in rows}


def _many(adapter, model):
    return next(rel for rel in adapter.relations(model) if rel.kind == "many_to_many")


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_edit_preserves_retained_pairs_and_rejects_mismatched_scope(
    junction_backend, auth, framework
):
    adapter, models = junction_backend
    await _seed(adapter, models)
    author = models["authors"]
    source = {"team": 1, "id": 1}
    relation = _many(adapter, author)
    admin = Admin(auth=auth, secret_key="s" * 32, secure_cookies=False, adapters=[adapter])
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host)
    path = "/admin/models/authors/" + adapter.describe(author).record_key(source)
    books = adapter.describe(relation.target)
    original = await _pairs(adapter, models["memberships"])
    assert original == await _pairs(adapter, models["notes"])

    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)

        async def submit(name, choices):
            page = await client.get(path)
            assert page.status_code == 200
            assert f'name="__relation__{relation.name}"' in page.text
            return await client.post(
                path,
                data={
                    "__csrf": csrf(page),
                    "__revision": revision(page),
                    "name": name,
                    "__relation_present__" + relation.name: "true",
                    "__relation__" + relation.name: [
                        books.record_key({"office": scope, "id": number})
                        for scope, number in choices
                    ],
                },
            )

        response = await submit("renamed", [(1, 2), (1, 1)])
        assert response.status_code == 303
        assert (await adapter.get(author, source))["name"] == "renamed"
        assert await _pairs(adapter, models["notes"]) == original
        # The same author number exists in the other team, so both FKs would still pass.
        response = await submit("rollback", [(1, 1), (2, 3)])
        assert response.status_code == 409
        assert (await adapter.get(author, source))["name"] == "renamed"
        assert await _pairs(adapter, models["memberships"]) == original
        assert await _pairs(adapter, models["notes"]) == original

        response = await submit("updated", [(1, 1), (1, 3)])
        assert response.status_code == 303
        assert await _pairs(adapter, models["memberships"]) == {(1, 1, 1), (1, 1, 3), (1, 2, 1)}
        assert await _pairs(adapter, models["notes"]) == {(1, 1, 1), (1, 2, 1)}


async def test_reverse_junction_respects_shared_columns_and_rolls_back_creation(junction_backend):
    adapter, models = junction_backend
    await _seed(adapter, models)
    book = models["books"]
    relation = _many(adapter, book)
    invalid = {relation.name: [{"team": 2, "id": 3}]}
    # A mistaken insert in the other scope would satisfy the physical constraints.
    await adapter.create(book, {"office": 2, "id": 4, "name": "other"})
    with pytest.raises(Conflict):
        await adapter.save_relations(book, {"office": 1, "id": 4, "name": "rollback"}, invalid)
    assert await adapter.get(book, {"office": 1, "id": 4}) is None
    source = {"office": 1, "id": 1}
    with pytest.raises(Conflict):
        await adapter.save_relations(book, {}, invalid, key=source)
    await adapter.save_relations(
        book, {}, {relation.name: [{"team": 1, "id": 1}, {"team": 1, "id": 3}]}, key=source
    )
    assert await _pairs(adapter, models["memberships"]) == {(1, 1, 1), (1, 1, 2), (1, 3, 1)}
    assert await _pairs(adapter, models["notes"]) == {(1, 1, 1), (1, 1, 2)}


async def test_retained_pair_respects_sqlite_collation(tmp_path):
    from sqlalchemy import create_engine

    from quite_admin.adapters.sql import SQLAdapter

    engine = create_engine(f"sqlite:///{tmp_path}/collation.db")
    try:
        with engine.begin() as conn:
            for statement in (
                "PRAGMA foreign_keys=ON",
                "CREATE TABLE authors(team TEXT COLLATE NOCASE, id INT, PRIMARY KEY(team,id))",
                "CREATE TABLE books(office TEXT COLLATE NOCASE, id INT, PRIMARY KEY(office,id))",
                "CREATE TABLE links(scope TEXT COLLATE NOCASE, writer INTEGER, volume INTEGER,"
                " PRIMARY KEY(scope,writer,volume),"
                " FOREIGN KEY(scope,writer) REFERENCES authors(team,id),"
                " FOREIGN KEY(scope,volume) REFERENCES books(office,id))",
                "INSERT INTO authors VALUES ('abc',1)",
                "INSERT INTO books VALUES ('ABC',1)",
                "INSERT INTO links VALUES ('abc',1,1)",
            ):
                conn.exec_driver_sql(statement)
        adapter = SQLAdapter(engine)
        author = next(model for model in await adapter.discover() if model.name == "authors")
        name = _many(adapter, author).name
        key = {"team": "abc", "id": 1}
        await adapter.save_relations(author, {}, {name: [{"office": "ABC", "id": 1}]}, key=key)
        assert (await adapter.related(author, name, key, Query())).total == 1
        await adapter.save_relations(author, {}, {name: []}, key=key)
        assert (await adapter.related(author, name, key, Query())).total == 0
    finally:
        engine.dispose()
