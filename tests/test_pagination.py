import csv
import html
import io
import re
from dataclasses import replace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from sqlalchemy import Boolean, Column, Integer, MetaData, String, Table, create_engine, event

from quite_admin import Admin, Filter, ModelOptions, PasswordAuth, Query, exports
from quite_admin.pagination import RecordWindow, WindowAdapter

from .helpers import csrf, login


@pytest.mark.parametrize("descending", [False, True])
async def test_keyset_pages_match_filtered_order_and_support_previous_pages(backend, descending):
    adapter, model = backend
    assert isinstance(adapter, WindowAdapter)
    for value in range(7):
        await adapter.create(model, {"name": f"Keep {value}", "count": value})
    query = Query(
        limit=2,
        descending=descending,
        search="Keep",
        search_fields=("name",),
        filters=(Filter("count", "gte", 1),),
        columns=("id", "name"),
    )
    expected = (await adapter.list(model, replace(query, limit=100))).records
    pages = []
    after = None
    for _ in range(10):
        page = await adapter.list_window(model, query, after=after)
        assert isinstance(page, RecordWindow)
        pages.append(page)
        if not page.has_next:
            break
        after = page.next_key
    assert [record for page in pages for record in page.records] == expected
    assert not pages[0].has_previous
    assert not pages[-1].has_next
    for index in range(len(pages) - 1, 0, -1):
        previous = await adapter.list_window(model, query, before=pages[index].previous_key)
        assert previous.records == pages[index - 1].records
        assert previous.has_previous == (index > 1)
    for invalid in (
        Query(offset=1),
        Query(order_by="name", columns=("id",)),
        Query(columns=("name",)),
    ):
        with pytest.raises(ValueError):
            await adapter.list_window(model, invalid)
    with pytest.raises(ValueError):
        await adapter.list_window(model, query, after={"id": 1}, before={"id": 2})


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_cursor_navigation_is_signed_filter_bound_and_permission_checked(
    backend, auth, framework
):
    adapter, model = backend
    for value in range(3):
        await adapter.create(model, {"name": f"Visible {value}"})
    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    admin.configure("items", options=ModelOptions(pagination="cursor"))
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        page = await client.get("/admin/models/items/", params={"limit": "1", "q": "Visible"})
        assert page.status_code == 200
        assert "1 on this page" in page.text
        assert "Visible 0" in page.text
        match = re.search(r'href="([^"]+)">Next', page.text)
        assert match is not None
        next_url = html.unescape(match[1])
        second = await client.get(next_url)
        assert second.status_code == 200
        assert "Visible 1" in second.text
        previous = re.search(r'href="([^"]+)">← Previous', second.text)
        assert previous is not None
        first = await client.get(html.unescape(previous[1]))
        assert first.status_code == 200
        assert "Visible 0" in first.text
        assert (await client.get(next_url + "tampered")).status_code == 400
        assert (await client.get(next_url.replace("Visible", "Hidden"))).status_code == 400
        assert (
            await client.get("/admin/models/items/", params={"sort": "name"})
        ).status_code == 200
        assert (await client.get("/admin/models/items/", params={"page": "2"})).status_code == 400
        admin.auth = PasswordAuth({**auth.users, "another": auth.users["admin"]})
        login_form = await client.get("/admin/login")
        logged_in = await client.post(
            "/admin/login",
            data={
                "__csrf": csrf(login_form),
                "username": "another",
                "password": "correct horse battery staple",
            },
        )
        assert logged_in.status_code == 303
        assert (await client.get(next_url)).status_code == 400
        admin.configure(
            "items",
            options=ModelOptions(pagination="cursor", permission=lambda r, i, action: False),
        )
        assert (await client.get(next_url)).status_code == 403


async def test_keyset_reads_execute_one_select_without_counting_or_deep_offset(tmp_path):
    from quite_admin.adapters.sql import SQLAdapter

    engine = create_engine(f"sqlite:///{tmp_path}/window.db")
    metadata = MetaData()
    table = Table(
        "records", metadata, Column("id", Integer, primary_key=True), Column("name", String)
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(table.insert(), [{"id": i, "name": str(i)} for i in range(1000)])
    adapter = SQLAdapter(engine)
    statements = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        page = await adapter.list_window(table, Query(limit=2), after={"id": 990})
        assert [row["id"] for row in page.records] == [991, 992]
        assert len(statements) == 1
        assert "count(" not in statements[0][0].lower()
        assert "records.id >" in statements[0][0]
        assert statements[0][1][-1] == 0  # SQLite's LIMIT syntax binds only a zero offset.
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        engine.dispose()


@pytest.mark.parametrize("reflection", [False, True])
@pytest.mark.parametrize("descending", [False, True])
async def test_composite_keyset_order_is_stable_in_both_directions(
    tmp_path, reflection, descending
):
    from sqlalchemy.orm import DeclarativeBase, mapped_column, sessionmaker

    from quite_admin.adapters.sql import SQLAdapter
    from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

    class Base(DeclarativeBase):
        pass

    class Entry(Base):
        __tablename__ = "entries"
        tenant = mapped_column(String, primary_key=True)
        code = mapped_column(Integer, primary_key=True)

    engine = create_engine(f"sqlite:///{tmp_path}/composite-window.db")
    Base.metadata.create_all(engine)
    adapter = (
        SQLAdapter(engine) if reflection else SQLAlchemyAdapter(sessionmaker(engine), base=Base)
    )
    model = next(iter(await adapter.discover())) if reflection else Entry
    try:
        for tenant, code in (("a", 1), ("a", 2), ("b", 1), ("b", 2)):
            await adapter.create(model, {"tenant": tenant, "code": code})
        query = Query(limit=1, descending=descending)
        expected = (await adapter.list(model, replace(query, limit=100))).records
        page = await adapter.list_window(model, query)
        seen = [page.records[0]]
        previous_pages = []
        while page.has_next:
            previous_pages.append(page)
            page = await adapter.list_window(model, query, after=page.next_key)
            seen.extend(page.records)
        assert seen == expected
        for expected_page in reversed(previous_pages):
            page = await adapter.list_window(model, query, before=page.previous_key)
            assert page.records == expected_page.records
    finally:
        engine.dispose()


@pytest.mark.parametrize("order", ["count", "note", "active"])
@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("projection", [False, True])
async def test_sorted_keysets_cover_ties_nulls_empty_values_and_backwards(
    backend, order, descending, projection
):
    from functools import cmp_to_key

    adapter, model = backend
    records = [
        await adapter.create(
            model, {"name": str(index), "count": index % 3, "active": index % 2 == 0, "note": note}
        )
        for index, note in enumerate(["z", None, "a", "", None, "z", "a"])
    ]

    def compare(left, right):
        a, b = left[order], right[order]
        if (a is None) != (b is None):
            return 1 if a is None else -1
        result = 0 if a is None else (a > b) - (a < b)
        return (-result if descending else result) or (left["id"] > right["id"]) - (
            left["id"] < right["id"]
        )

    expected = sorted(records, key=cmp_to_key(compare))
    if projection:
        expected = [{"id": row["id"], order: row[order]} for row in expected]
    query = Query(
        limit=2,
        order_by=order,
        descending=descending,
        columns=("id", order) if projection else None,
    )
    pages = [await adapter.list_window(model, query)]
    while pages[-1].has_next:
        assert len(pages) < 10
        pages.append(await adapter.list_window(model, query, after=pages[-1].next_key))
    assert [row for page in pages for row in page.records] == expected
    for index in range(len(pages) - 1, 0, -1):
        previous = await adapter.list_window(model, query, before=pages[index].previous_key)
        assert previous.records == pages[index - 1].records
    with pytest.raises(ValueError):
        await adapter.list_window(model, query, after={"id": records[0]["id"]})


@pytest.mark.parametrize("descending", [False, True])
async def test_sorted_cursor_http_keeps_empty_and_null_boundaries_and_resets_on_sort(
    web_admin, web_backend, descending
):
    adapter, model = web_backend
    for index, note in enumerate(["", "a", None, "a", "z"]):
        await adapter.create(model, {"name": f"Cursor {index}", "note": note})
    web_admin.configure("items", options=ModelOptions(pagination="cursor", list_fields=("name",)))
    app = FastAPI()
    web_admin.mount_fastapi(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        url = "/admin/models/items/?sort=note&limit=1&direction=" + (
            "desc" if descending else "asc"
        )
        names = []
        for _ in range(6):
            page = await client.get(url)
            assert page.status_code == 200
            names.append(re.search(r'data-cell-value[^>]*title="[^"]*">(Cursor \d+)', page.text)[1])
            reset = re.search(r'<th[^>]*><a href="([^"]*sort=name[^"]*)"', page.text)
            assert reset and "after=" not in reset[1] and "before=" not in reset[1]
            next_link = re.search(r'href="([^"]+)">Next', page.text)
            if not next_link:
                break
            url = html.unescape(next_link[1])
        assert names == (
            ["Cursor 4", "Cursor 1", "Cursor 3", "Cursor 0", "Cursor 2"]
            if descending
            else ["Cursor 0", "Cursor 1", "Cursor 3", "Cursor 4", "Cursor 2"]
        )
        assert (await client.get(url.replace("sort=note", "sort=name"))).status_code == 400


@pytest.mark.parametrize("descending", [False, True])
async def test_timestamp_sort_with_uuid_identity_and_http_cursor_round_trip(
    tmp_path, auth, descending
):
    from datetime import datetime, timedelta
    from uuid import UUID

    from sqlalchemy import DateTime, Uuid
    from sqlalchemy.orm import DeclarativeBase, mapped_column, sessionmaker

    from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

    class Base(DeclarativeBase):
        pass

    class Link(Base):
        __tablename__ = "links"
        id = mapped_column(Uuid(as_uuid=True), primary_key=True)
        name = mapped_column(String)
        created_at = mapped_column(DateTime, nullable=False)

    engine = create_engine(f"sqlite:///{tmp_path}/dated-links.db")
    Base.metadata.create_all(engine)
    adapter = SQLAlchemyAdapter(sessionmaker(engine), base=Base)
    moments = [2, 0, 1, 1, 2]
    for index, day in enumerate(moments):
        await adapter.create(
            Link,
            {
                "id": UUID(int=index + 1),
                "name": f"Link {index}",
                "created_at": datetime(2026, 11, 1) + timedelta(days=day),
            },
        )
    statements = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        if "FROM links" in statement:
            statements.append(statement)

    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    admin.register(
        Link, options=ModelOptions(pagination="cursor", list_fields=("name", "created_at"))
    )
    app = FastAPI()
    admin.mount_fastapi(app)
    try:
        event.listen(engine, "before_cursor_execute", capture)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await login(client)
            url = "/admin/models/links/?sort=created_at&limit=2&direction=" + (
                "desc" if descending else "asc"
            )
            pages = []
            for _ in range(4):
                page = await client.get(url)
                assert page.status_code == 200
                pages.append(re.findall(r'data-cell-value[^>]*title="[^"]*">(Link \d+)', page.text))
                next_link = re.search(r'href="([^"]+)">Next', page.text)
                if next_link is None:
                    break
                url = html.unescape(next_link[1])
            assert [name for names in pages for name in names] == (
                ["Link 0", "Link 4", "Link 2", "Link 3", "Link 1"]
                if descending
                else ["Link 1", "Link 2", "Link 3", "Link 0", "Link 4"]
            )
            previous = re.search(r'href="([^"]+)">← Previous', page.text)
            back = await client.get(html.unescape(previous[1]))
            assert (
                re.findall(r'data-cell-value[^>]*title="[^"]*">(Link \d+)', back.text) == pages[-2]
            )
        assert len(statements) == 4  # One source query per page, including Previous.
        assert all("count(" not in statement.lower() for statement in statements)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
        engine.dispose()


async def test_existing_custom_window_adapters_keep_primary_key_contract(web_backend, auth):
    from quite_admin import DelegatingAdapter

    native, model = web_backend
    await native.create(model, {"name": "Legacy window"})

    class PrimaryKeyWindows(DelegatingAdapter):
        supports_window_sorting = False

    adapter = PrimaryKeyWindows(native)
    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    admin.configure("items", options=ModelOptions(pagination="cursor"))
    app = FastAPI()
    admin.mount_fastapi(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        page = await client.get("/admin/models/items/")
        assert page.status_code == 200
        assert "sort=id" in page.text and "sort=name" not in page.text
        assert (await client.get("/admin/models/items/?sort=name")).status_code == 400


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_nullable_boolean_cursor_and_export_keep_the_same_order(
    tmp_path, auth, framework, monkeypatch
):
    from quite_admin.adapters.sql import SQLAdapter

    engine = create_engine(f"sqlite:///{tmp_path}/flags.db")
    metadata = MetaData()
    flags = Table(
        "flags",
        metadata,
        Column("group_id", Integer, primary_key=True),
        Column("number", Integer, primary_key=True),
        Column("name", String),
        Column("active", Boolean, nullable=True),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            flags.insert(),
            [
                {"group_id": i % 2, "number": i // 2, "name": f"Flag {i}", "active": value}
                for i, value in enumerate([None, True, True, False, None, False])
            ],
        )
    admin = Admin(
        auth=auth, secret_key="s" * 32, adapters=[SQLAdapter(engine)], secure_cookies=False
    )
    admin.configure("flags", options=ModelOptions(pagination="cursor", list_fields=("name",)))
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host)
    try:
        async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
            await login(client)
            for direction, order in (("asc", [3, 5, 2, 1, 0, 4]), ("desc", [2, 1, 3, 5, 0, 4])):
                first = f"/admin/models/flags/?sort=active&limit=1&direction={direction}"
                page = await client.get(first)
                for index, expected in enumerate(order):
                    if index:
                        link = re.search(r'href="([^"]+)">Next', page.text)
                        page = await client.get(html.unescape(link[1]))
                    assert page.status_code == 200 and f"Flag {expected}" in page.text
                assert ">Next →" not in page.text
                for expected in reversed(order[:-1]):
                    link = re.search(r'href="([^"]+)">← Previous', page.text)
                    page = await client.get(html.unescape(link[1]))
                    assert page.status_code == 200 and f"Flag {expected}" in page.text
                download = first + "&export=csv&columns=name"
                response = await client.get(download)
                assert response.status_code == 200
                rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
                assert rows == [["name"], *[[f"Flag {i}"] for i in order]]
            monkeypatch.setattr(exports, "MAX_ROWS", 5)
            assert (await client.get(download)).status_code == 413
    finally:
        engine.dispose()


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
@pytest.mark.parametrize("pagination", ["offset", "cursor"])
async def test_delete_sole_row_on_last_page_preserves_the_filtered_list(
    web_admin, web_backend, framework, pagination
):
    adapter, model = web_backend
    for index in range(6):
        await adapter.create(model, {"name": f"Row {index}", "active": index != 5})
    web_admin.configure("items", options=ModelOptions(pagination=pagination))
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(web_admin, "mount_" + framework)(host, "/nested/admin")
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client, "/nested/admin")
        path = "/nested/admin/models/items/"
        params = {
            "q": "Row",
            "f.active.eq": "true",
            "sort": "name",
            "direction": "desc",
            "limit": "2",
        }
        page = await client.get(path, params=params)
        for _ in range(2):
            link = re.search(r'href="([^"]+)">Next', page.text)
            page = await client.get(html.unescape(link[1]))
        assert "Row 0" in page.text and "Row 1" not in page.text
        delete = re.search(r'class="[^"]*delete-action"[^>]+href="([^"]+)"', page.text)
        url = html.unescape(delete[1])
        confirmation = await client.get(url)
        result = await client.post(url, data={"__csrf": csrf(confirmation)}, follow_redirects=True)
        assert result.status_code == 200
        assert result.url.path == path
        if pagination == "offset":
            params["page"] = "2"
            expected = ["Row 2", "Row 1"]
        else:
            expected = ["Row 4", "Row 3"]
        assert dict(result.url.params) == params
        assert all(name in result.text for name in expected)
        assert "Row 0" not in result.text and "Row 5" not in result.text


@pytest.mark.parametrize("reflection", [False, True])
@pytest.mark.parametrize("descending", [False, True])
async def test_sorted_page_fetches_only_matching_composite_keys_before_loading_text(
    tmp_path, reflection, descending
):
    from sqlalchemy import Text
    from sqlalchemy.orm import DeclarativeBase, mapped_column, sessionmaker

    from quite_admin import Filter
    from quite_admin.adapters.sql import SQLAdapter
    from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

    class Base(DeclarativeBase):
        pass

    class Entry(Base):
        __tablename__ = "events"
        tenant = mapped_column(Integer, primary_key=True)
        number = mapped_column("event_no", Integer, primary_key=True)
        rank = mapped_column("priority", Integer, nullable=True)
        message = mapped_column(Text, nullable=False)
        active = mapped_column(Boolean, nullable=False)
        hidden = mapped_column(String)

    engine = create_engine(f"sqlite:///{tmp_path}/sorted.db")
    Base.metadata.create_all(engine)
    try:
        with engine.begin() as connection:
            connection.execute(
                Entry.__table__.insert(),
                [
                    {
                        "tenant": tenant,
                        "event_no": key,
                        "priority": priority,
                        "message": f"Item {tenant}-{key}" if key != 5 else "Other",
                        "active": key != 4,
                    }
                    for tenant in (1, 2)
                    for key, priority in enumerate([2, 1, None, 1, 0, 3])
                ],
            )
        if reflection:
            adapter = SQLAdapter(engine)
            (model,) = await adapter.discover()
            number, rank = "event_no", "priority"
        else:
            adapter = SQLAlchemyAdapter(sessionmaker(engine), base=Base)
            model, number, rank = Entry, "number", "rank"
        queries = []

        def capture(conn, cursor, statement, params, context, many):
            queries.append(" ".join(statement.split()))

        event.listen(engine, "before_cursor_execute", capture)
        q = Query(
            limit=3,
            columns=("message", "tenant", number, rank),
            filters=(Filter("active", "eq", True),),
            search="Item",
            search_fields=("message",),
            order_by=rank,
            descending=descending,
        )
        expected = [
            f"Item {tenant}-{key}"
            for keys in ([(0,), (1, 3), (2,)] if descending else [(1, 3), (0,), (2,)])
            for tenant in (1, 2)
            for key in keys
        ]
        first = await adapter.list_window(model, q)
        second = await adapter.list_window(model, q, after=first.next_key)
        last = await adapter.list_window(model, q, after=second.next_key)
        previous = await adapter.list_window(model, q, before=last.previous_key)
        assert [row["message"] for row in first.records + second.records + last.records] == expected
        assert previous.records == second.records
        assert len(queries) == 4
        for sql in queries:
            assert "count(" not in sql.lower() and "hidden" not in sql
            outer, nested = sql.split(" JOIN (SELECT ")
            key_columns = nested.split(" FROM ")[0]
            assert "events.message" in outer and "events.message" not in key_columns
            assert all(f"events.{key}" in key_columns for key in ("tenant", "event_no", "priority"))
            assert " LIMIT " in nested and nested.count("ORDER BY") == 2

        # Numbered pages may omit both the key and sort column from the projection.
        queries.clear()
        offset = await adapter.list(model, replace(q, offset=3, columns=("message",)))
        assert offset.total == 8
        # SQLite's ordinary ascending order places NULLs before the other rows.
        numbered = expected if descending else expected[-2:] + expected[:-2]
        assert offset.records == [{"message": value} for value in numbered[3:6]]
        assert len(queries) == 2 and "count(" in queries[1].lower()
        assert " JOIN (SELECT " in queries[0]
        queries.clear()
        await adapter.list_window(model, replace(q, columns=("tenant", number, rank)))
        await adapter.list_window(model, replace(q, order_by="tenant"))
        assert all(" JOIN " not in sql for sql in queries)
    finally:
        engine.dispose()


async def test_offset_slice_looks_ahead_and_exact_pages_keep_their_totals(backend):
    adapter, model = backend
    for i in range(7):
        await adapter.create(model, {"name": f"Entry {i}", "count": i // 2})
    query = Query(
        limit=2,
        filters=(Filter("count", "gte", 1),),
        order_by="count",
        descending=True,
        columns=("id", "name"),
    )
    expected = (await adapter.list(model, replace(query, limit=100))).records
    assert len(expected) == 5
    for offset in (0, 2, 3, 4, 6):
        part = replace(query, offset=offset)
        window = await adapter.list_slice(model, part)
        exact = await adapter.list(model, part)
        assert window.records == exact.records == expected[offset : offset + 2]
        assert exact.total == len(expected)
        assert window.has_previous == (offset > 0)
        assert window.has_next == (offset + 2 < len(expected))
        assert window.previous_key is window.next_key is None
    with pytest.raises(ValueError):
        await adapter.list_slice(model, replace(query, limit=10001))
    empty = replace(query, filters=(Filter("count", "gt", 10),))
    assert (await adapter.list(model, empty)).total == 0
    assert not (await adapter.list_slice(model, empty)).has_next
