import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine

from quite_admin import Admin, ModelOptions
from quite_admin.adapters.sql import SQLAdapter

from .helpers import csrf, login, revision


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    note: str | None
    code: str | None
    body: str | None


@pytest.fixture(params=["fastapi", "litestar"])
async def text_admin(request, tmp_path, auth):
    engine = create_engine(f"sqlite:///{tmp_path}/edit.db")
    table = Table(
        "articles",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("title", String(20), nullable=False, server_default="Untitled"),
        Column("note", String(20)),
        Column("code", String(20)),
        Column("body", Text),
        Column("locked", Text),
    )
    table.create(engine)
    adapter = SQLAdapter(engine)
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)

    async def save(operation, payload, *, guard):
        return await adapter.save_checked(
            operation.model, operation.key, payload.model_dump(), {}, guard=guard
        )

    admin.configure(
        "articles",
        options=ModelOptions(readonly_fields=("locked",), update_schema=Edit, update_handler=save),
    )
    host = FastAPI() if request.param == "fastapi" else Litestar()
    getattr(admin, "mount_" + request.param)(host)
    try:
        async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
            await login(client)
            yield client, adapter, table
    finally:
        engine.dispose()


async def test_edit_preserves_native_text_before_full_schema_and_handler(text_admin):
    client, adapter, table = text_admin
    original = {
        "title": "Before",
        "note": "",
        "code": "a\nb",
        "body": "\nFirst\nSecond\rThird\r\n",
        "locked": "",
    }
    row = await adapter.create(table, original)
    path = "/admin/models/articles/" + adapter.describe(table).record_key(row)
    form = await client.get(path)
    for name in ("note", "code", "body"):
        assert f'name="__preserve_text__{name}" value="true"' in form.text
    assert "__preserve_text__locked" not in form.text and "__preserve_text__title" not in form.text
    submitted = {
        "__csrf": csrf(form),
        "__revision": revision(form),
        "title": "After",
        "note": "",
        "code": "ab",
        "body": "\r\nFirst\r\nSecond\r\nThird\r\n",
        "__preserve_text__note": "true",
        "__preserve_text__code": "true",
        "__preserve_text__body": "true",
    }
    for invalid in (
        {"__preserve_text__note": "false"},
        {"__preserve_text__locked": "true"},
        {"__preserve_text__unknown": "true"},
    ):
        assert (await client.post(path, data={**submitted, **invalid})).status_code == 422
    assert (await client.post(path, data=submitted)).status_code == 303
    key = {"id": row["id"]}
    assert await adapter.get(table, key) == {**row, "title": "After"}

    fresh = await client.get(path)
    edited = {**submitted, "__revision": revision(fresh), "code": "changed", "body": ""}
    assert (await client.post(path, data=edited)).status_code == 303
    assert (await client.post(path, data=submitted)).status_code == 409
    assert await adapter.get(table, key) == {
        **row,
        "title": "After",
        "code": "changed",
        "body": None,
    }

    direct = {
        name: value for name, value in edited.items() if not name.startswith("__preserve_text__")
    }
    direct["__revision"] = revision(await client.get(path))
    assert (await client.post(path, data=direct)).status_code == 303
    assert (await adapter.get(table, key))["note"] is None


async def test_default_only_form_loads_enhancements_and_respects_explicit_post(text_admin):
    client, adapter, table = text_admin
    path = "/admin/models/articles/new"
    form = await client.get(path)
    assert "/assets/forms.js" in form.text
    assert "__preserve_text__" not in form.text
    data = {"__csrf": csrf(form), "title": "Custom", "__default__title": "true"}
    invalid = await client.post(path, data={**data, "note": "", "__preserve_text__note": "true"})
    assert invalid.status_code == 422
    for use_default in (True, False):
        if not use_default:
            del data["__default__title"]
        response = await client.post(path, data=data)
        assert response.status_code == 303
        key = adapter.describe(table).parse_key(response.headers["location"].split("/")[-1])
        assert (await adapter.get(table, key))["title"] == ("Untitled" if use_default else "Custom")
