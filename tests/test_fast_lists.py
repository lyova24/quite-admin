"""HTTP contracts and SQL budgets for large tables."""

from dataclasses import replace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table, create_engine, event

from quite_admin import Admin, DelegatingAdapter, FieldOptions, ModelOptions, ModelSchema, Query
from quite_admin.adapters.sql import SQLAdapter

from .helpers import login


@pytest.fixture
async def tickets(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/data.db")
    metadata = MetaData()
    users = Table(
        "users", metadata, Column("id", Integer, primary_key=True), Column("name", String)
    )
    table = Table(
        "tickets",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String, nullable=False),
        Column("body", String),
        Column("internal", String),
        *(Column(f"user_{i}", ForeignKey("users.id")) for i in range(4)),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(users.insert(), [{"id": i, "name": f"User {i}"} for i in range(1, 41)])
        conn.execute(
            table.insert(),
            [
                {
                    "id": i,
                    "name": f"Ticket {i}",
                    "body": "Large payload",
                    "internal": "Private",
                    "user_0": 1,
                    "user_1": 29,
                    "user_2": 1,
                    "user_3": None,
                }
                for i in range(1, 4)
            ],
        )
    adapter = SQLAdapter(engine)
    tables = {t.name: t for t in await adapter.discover()}
    queries = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, many):
        queries.append(statement.lower())

    try:
        yield adapter, tables["tickets"], queries
    finally:
        engine.dispose()


def mount(auth, adapter, options, framework="fastapi"):
    admin = Admin(
        auth=auth,
        secret_key="s" * 48,
        adapters=[adapter],
        secure_cookies=False,
        history_enabled=False,
    )
    admin.configure("tickets", options=options)
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(app)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


ROOT = "/admin/models/tickets/"
FRAGMENT = {"X-Quite-Admin-List": "1"}
OPTIONS = ModelOptions(
    list_fields=("id", "name", "body"),
    exclude=("internal",),
    deferred_fields=("body",),
    partial_navigation=True,
    show_total=False,
)


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_deferred_cells_are_projected_and_authorized_per_request(
    tickets, auth, framework, monkeypatch
):
    adapter, table, queries = tickets
    url = ROOT + adapter.describe(table).record_key({"id": 1})
    denied = set()
    options = replace(OPTIONS, permission=lambda req, identity, action: action not in denied)
    async with mount(auth, adapter, options, framework) as client:
        await login(client)
        queries.clear()
        page = await client.get(ROOT + "?limit=1")
        assert page.status_code == 200 and "data-admin-shell" in page.text
        assert "1 on this page" in page.text and "page=2" in page.text
        assert "data-deferred-url" in page.text and "Large payload" not in page.text
        assert len(queries) == 1 and "body" not in queries[0] and "count(" not in queries[0]
        part = await client.get(ROOT + "?limit=1&page=2", headers=FRAGMENT)
        assert part.status_code == 200 and "data-list-fragment" in part.text
        assert "data-admin-shell" not in part.text and "Ticket 2" in part.text
        assert "no-store" in part.headers["cache-control"]
        assert (await client.get(ROOT + "?after=bad")).status_code == 400
        last = await client.get(ROOT + "?limit=1&page=3")
        assert "Ticket 3" in last.text and "page=4" not in last.text
        missing = await client.get(ROOT + "?limit=1&page=4&q=Ticket")
        assert missing.status_code == 303 and "page=1" in missing.headers["location"]
        assert "q=Ticket" in missing.headers["location"]
        value = await client.get(url + "/field/body")
        assert value.json() == {"text": "Large payload"}
        assert "no-store" in value.headers["cache-control"]
        for field in ("internal", "name", "missing"):
            assert (await client.get(url + "/field/" + field)).status_code == 404
        assert (await client.get(url + "/inline/body")).status_code == 403
        inline = await client.get(url + "/inline/name")
        assert inline.status_code == 200 and "Large payload" not in inline.text
        export = await client.get(ROOT + "?export=csv&columns=body")
        assert export.status_code == 200 and export.text.count("Large payload") == 3
        for action in ("view", "list"):
            denied.add(action)
            assert (await client.get(url + "/field/body")).status_code == 403
            if action == "view":
                assert "data-deferred-url" not in (await client.get(ROOT)).text
            else:
                assert (await client.get(ROOT, headers=FRAGMENT)).status_code == 403
            denied.clear()

        async def hidden(model, key):
            return None

        monkeypatch.setattr(adapter, "get", hidden)
        assert (await client.get(url + "/field/body")).status_code == 404


async def test_deferred_fields_do_not_enter_signed_cursors(tickets, auth):
    adapter, table, queries = tickets
    async with mount(auth, adapter, replace(OPTIONS, pagination="cursor")) as client:
        await login(client)
        queries.clear()
        page = await client.get(ROOT + "?limit=1&sort=name")
        assert page.status_code == 200 and "after=" in page.text
        assert "sort=body" not in page.text and "Large payload" not in page.text
        assert "body" not in queries[0]
        assert (await client.get(ROOT + "?sort=body")).status_code == 400
    schema = adapter.describe(table)
    for opts in (
        replace(OPTIONS, deferred_fields=("id",)),
        replace(OPTIONS, deferred_fields="body"),
        replace(OPTIONS, deferred_fields=("internal",)),
        replace(OPTIONS, deferred_fields=("user_1",)),
        replace(OPTIONS, record_label="body"),
        replace(OPTIONS, list_fields=("id", "name")),
        replace(OPTIONS, show_total="no"),
        replace(OPTIONS, partial_navigation=1),
    ):
        with pytest.raises(ValueError):
            opts.validate(schema)


async def test_offset_count_is_exact_on_every_boundary(tickets):
    adapter, table, queries = tickets
    for offset, counts in ((0, 1), (2, 0), (3, 1), (9, 1)):
        queries.clear()
        page = await adapter.list(table, Query(limit=2, offset=offset))
        assert page.total == 3
        assert sum("count(" in sql for sql in queries) == counts
    queries.clear()
    page = await adapter.list(table, Query(limit=4))
    assert page.total == 3 and len(queries) == 1


async def test_changed_list_policy_cannot_be_bypassed(tickets, auth):
    adapter, table, queries = tickets

    class Scoped(DelegatingAdapter):
        async def list(self, model, query):
            raise AssertionError("A slice requires an explicit policy.")

    async with mount(auth, Scoped(adapter), OPTIONS) as client:
        await login(client)
        assert (await client.get(ROOT)).status_code == 400


@pytest.mark.parametrize("editable", [True, False])
async def test_shared_foreign_keys_use_bounded_reads_for_list_and_form(
    tickets, auth, editable, monkeypatch
):
    adapter, table, queries = tickets
    url = ROOT + adapter.describe(table).record_key({"id": 1})
    fields = {f"user_{i}": FieldOptions(relation_label="name") for i in range(4)}
    options = ModelOptions(list_fields=("id", *fields), fields=fields, can_edit=editable)
    async with mount(auth, adapter, options) as client:
        await login(client)
        queries.clear()
        keys = []
        record_key = ModelSchema.record_key

        def track(schema, record):
            keys.append(schema.name)
            return record_key(schema, record)

        monkeypatch.setattr(ModelSchema, "record_key", track)
        page = await client.get(ROOT, headers=FRAGMENT)
        assert keys.count("tickets") == 3 and keys.count("users") == 2
        assert "User 29" in page.text and "data-list-fragment" not in page.text
        assert len(queries) == 2 and " in (" in queries[1]
        queries.clear()
        form = await client.get(url)
        assert form.status_code == 200 and "User 29" in form.text
        assert len(queries) == (3 if editable else 2)
        assert not any("count(" in sql for sql in queries)
        queries.clear()
        create = await client.get(ROOT + "new")
        assert create.status_code == 200 and "User 1" in create.text
        assert len(queries) == 1 and "count(" not in queries[0]

        native_related = adapter.related
        calls = []

        async def related(*args, **kwargs):
            calls.append(args[1])
            return await native_related(*args, **kwargs)

        monkeypatch.setattr(adapter, "related", related)
        assert (await client.get(url)).status_code == 200
        assert len(calls) == 4
