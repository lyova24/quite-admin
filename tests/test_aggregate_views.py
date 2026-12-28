"""HTTP contracts for summaries of a filtered selection across every page."""

import html
import re
from dataclasses import replace
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from examples.common import make_demo, seed
from quite_admin import (
    Admin,
    DelegatingAdapter,
    Field,
    FieldOptions,
    ModelOptions,
    ModelSchema,
    RecordPage,
)

from .helpers import login

ITEMS = "/admin/models/items/"
SUMMARY = ITEMS + "actions/aggregate"
OPTIONS = ModelOptions(
    aggregate_fields=("count",),
    group_by_fields=("active",),
    exclude=("internal",),
    search_fields=("name",),
)


def test_summary_settings_only_accept_distinct_visible_safe_columns():
    schema = ModelSchema(
        "entries",
        (
            Field("id", int, primary_key=True),
            Field("price", Decimal),
            Field("name"),
            Field("hidden", int),
            Field("api_token", int),
            Field("details", dict),
            Field("custom", int),
            Field("masked", int),
        ),
    )
    options = ModelOptions(
        exclude=("hidden",),
        expose_sensitive_fields=("api_token",),
        fields={
            "custom": FieldOptions(template="control.html"),
            "masked": FieldOptions(kind="password"),
        },
    )
    replace(options, aggregate_fields=("price",), group_by_fields=("name",)).validate(schema)
    with pytest.raises(ValueError, match="aggregate_fields"):
        replace(options, aggregate_fields=("name",)).validate(schema)
    for setting in ("aggregate_fields", "group_by_fields"):
        for value in (
            None,
            "id",
            ("price", "price"),
            ("unknown",),
            ("hidden",),
            ("api_token",),
            ("details",),
            ("custom",),
            ("masked",),
        ):
            with pytest.raises(ValueError, match=setting):
                replace(options, **{setting: value}).validate(schema)


def client_for(admin, framework):
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(app)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture(params=["fastapi", "litestar"])
async def client(request, web_admin):
    web_admin.configure("items", options=OPTIONS)
    async with client_for(web_admin, request.param) as client:
        await login(client)
        yield client
    await web_admin.aclose()


def links(response):
    return [html.unescape(url) for url in re.findall(r'href="([^"]+)"', response.text)]


def selection_link(response, path, params):
    assert response.status_code == 200
    return next(
        url
        for url in links(response)
        if urlsplit(url).path == path and sorted(parse_qsl(urlsplit(url).query)) == sorted(params)
    )


def text(cell):
    return html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()


def choices(response, name):
    select = re.search(rf'<select\b[^>]* name="{name}"[^>]*>(.*?)</select>', response.text, re.S)
    assert select
    return re.findall(r'<option\b[^>]* value="([^"]*)"', select[1])


def metrics(response):
    assert response.status_code == 200
    entries = re.findall(r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", response.text, re.S)
    return {text(label): text(value) for label, value in entries}


def numbers(response):
    return {label: Decimal(value) for label, value in metrics(response).items()}


def groups(response):
    assert response.status_code == 200
    body = response.text.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return [
        [text(cell) for cell in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.S)]
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, re.S)
    ]


async def test_summary_carries_selection_both_ways_and_ignores_page_and_sort(client, web_backend):
    adapter, model = web_backend
    for name, count, active in (
        ("Sale & A", 5, True),
        ("Sale & B", 10, True),
        ("Sale & C", 1, True),
        ("Sale & D", 40, False),
        ("Other", 100, True),
    ):
        await adapter.create(model, {"name": name, "count": count, "active": active})
    params = {
        "q": "Sale &",
        "f.count.gte": "2",
        "f.active.eq": "true",
        "limit": "1",
        "page": "2",
        "sort": "count",
        "direction": "desc",
    }
    listing = await client.get(ITEMS, params=params)
    assert "Selection summary" in listing.text
    summary = await client.get(selection_link(listing, SUMMARY, params.items()))
    assert "<h1>Selection summary</h1>" in summary.text
    assert "no-store" in summary.headers["cache-control"]
    assert choices(summary, "field") == ["", "count"]
    assert choices(summary, "group_by") == ["", "active"]
    form = summary.text.split('<form class="aggregate-form"', 1)[1].split("</form>", 1)[0]
    hidden = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form)
    assert {key: html.unescape(value) for key, value in hidden} == params
    assert numbers(summary) == {
        "Rows": 2,
        "With a value": 2,
        "Sum": 15,
        "Average": Decimal("7.5"),
        "Minimum": 5,
        "Maximum": 10,
    }
    counts = await client.get(SUMMARY, params={**params, "field": ""})
    assert metrics(counts) == {"Rows": "2"}
    back = await client.get(selection_link(counts, ITEMS, params.items()))
    assert "Sale &amp; A" in back.text and "Sale &amp; B" not in back.text
    far_page = await client.get(SUMMARY, params={**params, "page": "999", "sort": "name"})
    assert metrics(far_page) == metrics(summary)


async def test_summary_overflow_returns_a_safe_validation_error(client, web_backend, monkeypatch):
    adapter, _ = web_backend

    async def overflow(model, query, *, field, group_by):
        raise OverflowError("database detail")

    monkeypatch.setattr(adapter, "aggregate", overflow)
    response = await client.get(SUMMARY)
    assert response.status_code == 422
    assert "The total is too large. Narrow the filters." in response.text
    assert "database detail" not in response.text


async def test_group_only_options_escape_labels_and_distinguish_empty_from_null(
    client, web_admin, web_backend
):
    adapter, model = web_backend
    web_admin.configure("items", options=ModelOptions(group_by_fields=("note",)))
    for i, note in enumerate((None, "", "<em>Unsafe</em>")):
        await adapter.create(model, {"name": f"Item {i}", "note": note})
    summary = await client.get(SUMMARY, params={"group_by": "note"})
    assert 'id="aggregate-field"' not in summary.text
    assert choices(summary, "group_by") == ["", "note"]
    assert "<em>Unsafe</em>" not in summary.text
    assert dict(groups(summary)) == {"NULL": "1", "Empty string": "1", "<em>Unsafe</em>": "1"}
    assert (await client.get(SUMMARY, params={"field": "count"})).status_code == 400


async def test_empty_summary_and_empty_grouped_selection(client):
    assert metrics(await client.get(SUMMARY)) == {
        "Rows": "0",
        "With a value": "0",
        "Sum": "—",
        "Average": "—",
        "Minimum": "—",
        "Maximum": "—",
    }
    grouped = await client.get(SUMMARY, params={"group_by": "active"})
    assert grouped.status_code == 200 and "No matching records" in grouped.text


async def test_summary_rejects_unlisted_fields_duplicates_and_invalid_filters(client):
    assert (await client.get(SUMMARY, params={"unknown": "1"})).status_code == 400
    for name in ("id", "internal", "missing", "active"):
        assert (await client.get(SUMMARY, params={"field": name})).status_code == 400
    for name in ("name", "internal", "missing", "count"):
        assert (await client.get(SUMMARY, params={"group_by": name})).status_code == 400
    for name, value in (
        ("field", "count"),
        ("group_by", "active"),
        ("q", "sale"),
        ("f.active.eq", "false"),
        ("page", "1"),
        ("limit", "2"),
        ("sort", "count"),
        ("direction", "desc"),
    ):
        response = await client.get(SUMMARY, params=[(name, value)] * 2)
        assert response.status_code == 400, name
    for name in ("f.internal.eq", "f.count.unknown", "r.unknown"):
        assert (await client.get(SUMMARY, params={name: "1"})).status_code == 400
    for params in ({"f.count.gte": "bad"}, {"f.count.gte": "9", "f.count.lte": "5"}):
        assert (await client.get(SUMMARY, params=params)).status_code == 422


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_summary_requires_opt_in_authentication_and_both_permissions(web_admin, framework):
    async with client_for(web_admin, framework) as client:
        assert (await client.get(SUMMARY)).status_code == 303
        await login(client)
        assert (await client.get("/admin/models/unknown/actions/aggregate")).status_code == 404
        assert (await client.get(SUMMARY)).status_code == 403
        assert SUMMARY not in (await client.get(ITEMS)).text
        denied = set()
        web_admin.configure(
            "items", options=replace(OPTIONS, permission=lambda r, i, action: action not in denied)
        )
        assert (await client.get(SUMMARY)).status_code == 200
        for permission in ("view", "list"):
            denied.add(permission)
            assert (await client.get(SUMMARY, params={"field": ""})).status_code == 403
            listing = await client.get(ITEMS)
            assert listing.status_code == (200 if permission == "view" else 403)
            assert SUMMARY not in listing.text
            denied.clear()


async def test_delegation_cannot_bypass_a_restricted_list(auth, web_backend):
    adapter, model = web_backend
    await adapter.create(model, {"name": "Private", "count": 73})

    class Restricted(DelegatingAdapter):
        async def list(self, model, query):
            return RecordPage([], 0)

    class RestrictedWindow(DelegatingAdapter):
        async def list_window(self, model, query, *, after=None, before=None):
            raise AssertionError("The summary cannot bypass a custom window reader")

    for wrapper in (DelegatingAdapter, Restricted, RestrictedWindow):
        admin = Admin(
            auth=auth, secret_key="s" * 48, adapters=[wrapper(adapter)], secure_cookies=False
        )
        admin.register(model, options=OPTIONS)
        async with client_for(admin, "fastapi") as client:
            await login(client)
            listing = await client.get(ITEMS)
            assert listing.status_code == 200
            summary = await client.get(SUMMARY)
            if wrapper is DelegatingAdapter:
                assert SUMMARY in listing.text
                assert numbers(summary)["Sum"] == 73
            else:
                assert SUMMARY not in listing.text
                assert summary.status_code == 403


async def test_custom_list_cannot_inherit_an_unrestricted_summary(client, web_backend, monkeypatch):
    adapter, model = web_backend
    await adapter.create(model, {"name": "Private", "count": 73})

    async def restricted(model, query):
        return RecordPage([], 0)

    monkeypatch.setattr(adapter, "list", restricted)
    assert SUMMARY not in (await client.get(ITEMS)).text
    assert (await client.get(SUMMARY)).status_code == 403


async def test_group_limit_orders_by_size_then_value_and_warns_only_when_truncated(
    client, web_admin, web_backend
):
    adapter, model = web_backend
    web_admin.configure("items", options=replace(OPTIONS, group_by_fields=("note",)))
    for index in range(52):
        await adapter.create(
            model, {"name": f"Item {index}", "note": f"Team {index % 51:02d}", "count": index}
        )
    await adapter.create(model, {"name": "Extra", "note": "Team 50", "count": 52})
    params = {"field": "", "group_by": "note"}
    response = await client.get(SUMMARY, params=params)
    assert groups(response) == [
        ["Team 00", "2"],
        ["Team 50", "2"],
        *[[f"Team {i:02d}", "1"] for i in range(1, 49)],
    ]
    assert "Only the first 50 groups are shown" in response.text
    exact = await client.get(SUMMARY, params={**params, "f.count.lt": "50"})
    assert len(groups(exact)) == 50
    assert "Only the first 50 groups are shown" not in exact.text


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_example_products_and_orders_use_the_same_relations_and_cursor_as_the_list(
    tmp_path, monkeypatch, framework
):
    monkeypatch.setenv("QUITE_ADMIN_DEMO_DB", f"sqlite:///{tmp_path}/demo.sqlite3")
    monkeypatch.setenv("QUITE_ADMIN_PASSWORD", "correct horse battery staple")
    monkeypatch.setenv("QUITE_ADMIN_LANGUAGE", "en")
    admin, engine, sessions = make_demo()
    try:
        seed(engine, sessions)
        async with client_for(admin, framework) as client:
            await login(client)
            resources = await admin.resources()
            products = "/admin/models/products/"
            orders = "/admin/models/orders/"
            tag = resources["tags"].schema.record_key({"id": 1})
            params = {"q": "e", "f.active.eq": "true", "r.tags": tag, "limit": "1"}
            page = await client.get(products, params=params)
            path = products + "actions/aggregate"
            summary = await client.get(selection_link(page, path, params.items()))
            assert choices(summary, "field") == ["", "price", "stock"]
            assert choices(summary, "group_by") == ["", "category", "active"]
            assert numbers(summary) == {
                "Rows": 2,
                "With a value": 2,
                "Sum": Decimal("34.50"),
                "Average": Decimal("17.25"),
                "Minimum": Decimal("16.50"),
                "Maximum": Decimal("18.00"),
            }
            stock = await client.get(
                path, params={**params, "field": "stock", "group_by": "category"}
            )
            assert groups(stock) == [
                ["Coffee", "1", "1", "210", "210", "210", "210"],
                ["Stationery", "1", "1", "124", "124", "124", "124"],
            ]
            active = await client.get(path, params={"group_by": "active", "field": ""})
            assert [row[1] for row in groups(active)] == ["7", "1"]
            admin.configure("tags", options=ModelOptions(permission=lambda r, i, a: a != "view"))
            assert (await client.get(path, params=params)).status_code == 400

            first = await client.get(orders, params={"limit": "1"})
            second = await client.get(next(url for url in links(first) if "after=" in url))
            selection = second.request.url.params.multi_items()
            path = orders + "actions/aggregate"
            summary = await client.get(selection_link(second, path, selection))
            assert choices(summary, "field") == ["", "total"]
            assert choices(summary, "group_by") == ["", "status"]
            assert numbers(summary)["Sum"] == 336
            back = await client.get(selection_link(summary, orders, selection))
            assert back.status_code == 200
            grouped = await client.get(path, params={"group_by": "status", "field": "total"})
            assert [(row[0], row[1], Decimal(row[3])) for row in groups(grouped)] == [
                ("completed", "4", 168),
                ("pending", "4", 168),
            ]
            assert (await client.get("/admin/models/notes/actions/aggregate")).status_code == 403
    finally:
        await admin.aclose()
        engine.dispose()
