import re
from collections import Counter
from dataclasses import replace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import Admin, FieldOptions, ModelOptions, ModelSchema
from quite_admin import filters as list_filters

from .helpers import login

PREFIX = "/ops/admin"
PATH = PREFIX + "/models/items/"


def mounted(admin, framework):
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host, PREFIX)
    return AsyncClient(transport=ASGITransport(app=host), base_url="http://test")


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_list_prepares_label_fields_once_and_formats_each_row_once(
    web_admin, web_backend, monkeypatch, framework
):
    adapter, model = web_backend
    for index in range(12):
        await adapter.create(model, {"name": f"Row {index}", "note": "note"})
    calls = Counter()
    original_visible = ModelOptions.visible_fields
    original_key = ModelSchema.record_key

    def visible(options, schema):
        calls["visible"] += 1
        return original_visible(options, schema)

    def key(schema, record):
        calls["keys"] += 1
        return original_key(schema, record)

    def name(value):
        calls["name"] += 1
        return f"<{value}>" + "x" * 250

    def note(value):
        calls["note"] += 1
        return f'"{value}"'

    monkeypatch.setattr(ModelOptions, "visible_fields", visible)
    monkeypatch.setattr(ModelSchema, "record_key", key)
    web_admin.configure(
        "items",
        options=ModelOptions(
            exclude=("internal",),
            list_fields=("id", "name", "note", "active"),
            fields={"name": FieldOptions(formatter=name), "note": FieldOptions(formatter=note)},
        ),
    )
    async with mounted(web_admin, framework) as client:
        await login(client, PREFIX)
        counts = []
        for limit in (1, 12):
            calls.clear()
            page = await client.get(PATH, params={"limit": limit})
            assert page.status_code == 200
            counts.append(calls["visible"])
            assert calls["keys"] == calls["name"] == calls["note"] == limit
            body = page.text.split("<tbody>")[1].split("</tbody>")[0]
            assert body.count('title="&#34;note&#34;">&#34;note&#34;') == limit
            assert 'title="&lt;Row 0&gt;' + "x" * 250 + '"' in body
            assert body.count("&lt;Row 0&gt;" + "x" * 193 + '"') == 3
            assert "<Row 0>" not in body
            for row in body.split('<tr class="record-row')[1:]:
                token = re.search(r'name="keys" value="([^"]+)"', row)[1]
                for field in ("name", "active", "note"):
                    assert f'{PATH}{token}/inline/{field}"' in row
        assert counts[0] == counts[1]


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_fallback_groups_filters_in_one_pass_and_keeps_repeated_conditions(
    web_admin, monkeypatch, framework
):
    scans = 0
    original = list_filters.parameters

    class Parameters(dict):
        def items(self):
            nonlocal scans
            scans += 1
            return super().items()

    def parameters(*args, **kwargs):
        return Parameters(original(*args, **kwargs))

    monkeypatch.setattr(list_filters, "parameters", parameters)
    async with mounted(web_admin, framework) as client:
        await login(client, PREFIX)
        page = await client.get(
            PATH,
            params={"f.name.icontains": "Row", "f.name.icontains~2": "A&B", "f.count.gte": "bad"},
        )
        assert page.status_code == 422
        assert scans == 1
        fallback = page.text.split("data-filter-fallback>")[1].split("</fieldset>")[0]
        name = fallback.split('<details class="filter-field" open><summary>Name</summary>')[1]
        name = name.split("</details>")[0]
        assert name.index('name="f.name.icontains"') < name.index('name="f.name.icontains~2"')
        assert 'value="A&amp;B"' in name
        assert 'id="error-f.count.gte"' in fallback
        assert "internal" not in fallback


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_label_fallback_and_existing_custom_template_context(
    auth, web_backend, tmp_path, framework
):
    adapter, model = web_backend
    record = await adapter.create(model, {"name": "Hidden name", "note": None})
    token = adapter.describe(model).record_key(record)
    admin = Admin(
        auth=auth,
        secret_key="s" * 32,
        adapters=[adapter],
        secure_cookies=False,
        templates_dir=tmp_path,
    )
    options = ModelOptions(
        label="Samples",
        exclude=("name", "internal"),
        list_fields=("id", "note", "active"),
        record_label="note",
        fields={"id": FieldOptions(formatter=lambda value: f"Item #{value}")},
    )
    admin.configure("items", options=options)
    async with mounted(admin, framework) as client:
        await login(client, PREFIX)
        page = await client.get(PATH)
        assert page.status_code == 200
        assert f'aria-label="Open record: {record["id"]}"' in page.text
        assert f"Item #{record['id']}" in page.text
        assert "Hidden name" not in page.text
        admin.configure("items", options=replace(options, exclude=("name", "internal", "id")))
        page = await client.get(PATH)
        assert 'aria-label="Select record: Samples"' in page.text
        assert "Hidden name" not in page.text

    # Load a pre-existing override which uses the original two-argument helper.
    templates = tmp_path / "quite_admin"
    templates.mkdir()
    (templates / "list.html").write_text(
        "{% set row = result.records[0] %}{{ resource.record_label(row) }}|"
        "{{ inline_endpoint(row, 'active') }}|{{ filter_parameters['f.active.eq'][1] }}"
    )
    admin.templates.env.cache.clear()
    async with mounted(admin, framework) as client:
        await login(client, PREFIX)
        page = await client.get(PATH)
        assert page.text == f"Samples|{PATH}{token}/inline/active|eq"
    await admin.aclose()
