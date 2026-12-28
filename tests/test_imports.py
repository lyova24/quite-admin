"""Authenticated preview/confirmation workflows through the actual framework mounts."""

import csv
import io
import re
from contextvars import ContextVar
from dataclasses import replace
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine

from quite_admin import (
    Admin,
    Field,
    FieldOptions,
    ModelOptions,
    OperationHooks,
    Query,
    current_operation,
    exports,
)
from quite_admin.adapters.sql import SQLAdapter
from quite_admin.errors import ValidationError
from quite_admin.schema import ModelSchema

from . import test_bulk_jobs
from .helpers import BACKENDS, apply_import, confirm_import, confirmation, csrf, login

queue = test_bulk_jobs.queue

LIST = "/admin/models/items/"
IMPORT = LIST + "actions/import"
OPTIONS = ModelOptions(
    import_fields=("count", "note", "active"), exclude=("internal",), partial_navigation=True
)


@pytest.fixture(params=["fastapi", "litestar"])
async def import_client(request, web_admin):
    web_admin.configure("items", options=OPTIONS)
    app = FastAPI() if request.param == "fastapi" else Litestar()
    getattr(web_admin, "mount_" + request.param)(app)
    async with (
        web_admin.lifespan(),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get(IMPORT)).status_code == 303
        assert (await client.get(IMPORT + "?template=xlsx")).status_code == 303
        await login(client)
        yield client


async def preview(client, content, filename="sheet.csv", **flags):
    form = {"__csrf": csrf(await client.get(IMPORT)), **flags}
    return await client.post(IMPORT, data=form, files={"file": (filename, content)})


async def test_import_templates_only_include_key_and_allowed_headers(import_client, web_backend):
    adapter, model = web_backend
    await adapter.create(model, {"name": "Private record", "note": "Exclude from blank template"})
    form = await import_client.get(IMPORT)
    expected = [["items.id", "items.count", "items.note", "items.active"]]
    for extension in ("csv", "xlsx"):
        url = IMPORT + "?template=" + extension
        assert f'href="{url}"' in form.text and f"{extension.upper()} template" in form.text
        response = await import_client.get(url)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith(exports.FORMATS[extension])
        attachment = response.headers["content-disposition"]
        assert attachment.startswith("attachment;") and attachment.endswith(f'.{extension}"')
        if extension == "csv":
            assert list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")))) == expected
        else:
            with ZipFile(io.BytesIO(response.content)) as archive:
                sheet = fromstring(archive.read("xl/worksheets/sheet1.xml"))
            assert [
                [cell.text for cell in row.findall(".//{*}t")] for row in sheet.findall(".//{*}row")
            ] == expected
    assert form.text.count(" download") >= 2
    for query in ("?template=xls", "?template=csv&template=xlsx"):
        assert (await import_client.get(IMPORT + query)).status_code == 400
    assert (await import_client.post(IMPORT + "?template=csv")).status_code == 400


async def test_import_has_no_writes_enabled_by_default(import_client, web_admin, web_backend):
    adapter, model = web_backend
    options = replace(OPTIONS, import_fields=("name", "count"))
    web_admin.configure("items", options=options)
    row = await adapter.create(model, {"name": "untouched", "count": 7})
    form = await import_client.get(IMPORT)
    for name in ("create", "overwrite", "clear_empty"):
        control = re.search(rf'<input[^>]*name="{name}"[^>]*>', form.text)
        assert control and 'type="checkbox"' in control[0] and 'value="true"' in control[0]
        assert "checked" not in control[0]
    sheet = f"items.id,items.name,items.count\n{row['id']},changed,9\n,new,3"
    skipped = await preview(import_client, sheet)
    assert skipped.status_code == 200 and "Skipped: 2" in skipped.text
    assert "Existing record skipped" in skipped.text and "New record skipped" in skipped.text
    assert "__confirmation" not in skipped.text
    assert (await adapter.list(model, Query())).records == [row]

    page = await preview(import_client, sheet, overwrite="true")
    assert "Ready to update" in page.text and "New record skipped" in page.text
    result = await apply_import(import_client, page)
    assert "Updated" in result.text and "Succeeded: 1" in result.text
    assert (await adapter.list(model, Query())).total == 1
    assert (await adapter.get(model, {"id": row["id"]}))["count"] == 9


@pytest.mark.parametrize("web_backend", BACKENDS, indirect=True)
async def test_import_creates_only_new_rows_and_rejects_replay(
    import_client, web_admin, web_backend
):
    adapter, model = web_backend
    web_admin.configure("items", options=replace(OPTIONS, import_fields=("name", "count")))
    row = await adapter.create(model, {"name": "existing", "count": 7})
    sheet = (
        f"items.id,items.name,items.count\n{row['id']},ignored,9\n"
        ",first,1\n,second,2\n999999,unknown,3"
    )
    page = await preview(import_client, sheet, create="true")
    assert page.status_code == 200 and "To create: 2" in page.text and "To update: 0" in page.text
    assert "Existing record skipped" in page.text and "Record missing or unavailable" in page.text
    assert "Ready to create" in page.text and "Skipped: 1" in page.text and "Failed: 1" in page.text
    assert (await adapter.list(model, Query())).total == 1
    for name in ("create", "overwrite", "clear_empty"):
        assert f'name="{name}"' not in page.text
        fields = {"__csrf": csrf(page), "__confirmation": confirmation(page), name: "true"}
        assert (await import_client.post(IMPORT, data=fields)).status_code == 422
    result = await apply_import(import_client, page)
    assert "Created" in result.text and "Succeeded: 2" in result.text and "Failed: 0" in result.text
    assert (await confirm_import(import_client, page)).status_code == 400
    records = (await adapter.list(model, Query())).records
    assert [(r["name"], r["count"]) for r in records] == [
        ("existing", 7),
        ("first", 1),
        ("second", 2),
    ]
    events = (await web_admin.storage.activities()).events
    assert len(events) == 2 and all(e.action == "create" and e.outcome == "success" for e in events)


async def test_import_checks_create_permission_at_upload_and_apply(
    import_client, web_admin, web_backend
):
    adapter, model = web_backend
    options = replace(OPTIONS, import_fields=("name",))
    sheet = "items.id,items.name\n,not allowed"
    for denied in (
        replace(options, can_create=False),
        replace(options, permission=lambda req, identity, action: action != "create"),
    ):
        web_admin.configure("items", options=options)
        page = await preview(import_client, sheet, create="true")
        assert "Ready to create" in page.text
        web_admin.configure("items", options=denied)
        assert 'name="create"' not in (await import_client.get(IMPORT)).text
        assert (await confirm_import(import_client, page)).status_code == 403
        assert (await preview(import_client, sheet, create="true")).status_code == 403
    assert (await adapter.list(model, Query())).total == 0


async def test_import_creation_respects_create_fields_and_uses_the_service(
    import_client, web_admin, web_backend
):
    adapter, model = web_backend
    calls = []

    async def create(operation, payload):
        assert current_operation() is operation and operation.action == "create"
        assert operation.key is None
        calls.append(payload)
        return await adapter.create(model, payload)

    web_admin.configure(
        "items",
        options=replace(
            OPTIONS, import_fields=("name", "count"), create_fields=("name",), create_handler=create
        ),
    )
    sheet = "items.id,items.name,items.count\n,valid,\n,forbidden,9"
    page = await preview(import_client, sheet, create="true")
    assert "Ready: 1" in page.text and "Failed: 1" in page.text and not calls
    assert "Succeeded: 1" in (await apply_import(import_client, page)).text
    assert calls == [{"name": "valid"}]


async def test_import_clears_nullable_cells_only_with_explicit_opt_in(import_client, web_backend):
    adapter, model = web_backend
    key = (await adapter.create(model, {"name": "item", "count": 8, "note": "keep"}))["id"]
    sheet = f"items.id,items.count,items.note,items.active\n{key},0,,false"
    for invalid in (
        {"clear_empty": "true"},
        {"overwrite": "false"},
        {"overwrite": ["true", "true"]},
        {"unknown": "true"},
    ):
        assert (await preview(import_client, sheet, **invalid)).status_code == 422
    page = await preview(import_client, sheet, overwrite="true")
    assert "Succeeded: 1" in (await apply_import(import_client, page)).text
    record = await adapter.get(model, {"id": key})
    assert record["count"] == 0 and not record["active"] and record["note"] == "keep"
    clear = {"overwrite": "true", "clear_empty": "true"}
    invalid = await preview(import_client, f"items.id,items.count,items.note\n{key},,", **clear)
    assert "Invalid values in count" in invalid.text and "__confirmation" not in invalid.text
    page = await preview(import_client, sheet, create="true", **clear)
    assert "Succeeded: 1" in (await apply_import(import_client, page)).text
    assert (await adapter.get(model, {"id": key}))["note"] is None


async def test_import_xlsx_preview_and_commit_preserve_unicode_and_integers(
    import_client, web_backend
):
    adapter, model = web_backend
    key = (await adapter.create(model, {"name": "Workbook"}))["id"]
    note = "Заметка, <b>один</b> & два"
    workbook = exports.download(
        "items",
        "xlsx",
        ["items.id", "items.count", "items.note", "items.active"],
        [[str(key), "9007199254740993", note, "false"]],
    ).body
    page = await preview(import_client, workbook, "items.xlsx", overwrite="true")
    assert page.status_code == 200 and "Ready: 1" in page.text
    assert "&lt;b&gt;" in page.text and "<b>один</b>" not in page.text
    assert (await adapter.get(model, {"id": key}))["count"] == 0
    result = await apply_import(import_client, page)
    assert "Succeeded: 1" in result.text
    assert "Заметка" not in result.text and "9007199254740993" not in result.text
    saved = await adapter.get(model, {"id": key})
    assert saved["note"] == note and saved["count"] == 9007199254740993
    assert not saved["active"]


async def test_import_rejects_non_spreadsheets_or_multiple_uploads(import_client):
    content = b"items.id,items.count\n1,2\n"
    for filename in ("items.txt", "items.xls", "items.xlsx", "items.csv.exe"):
        response = await preview(import_client, content, filename)
        assert response.status_code == 422 and "__confirmation" not in response.text
    duplicated = await import_client.post(
        IMPORT,
        data={"__csrf": csrf(await import_client.get(IMPORT))},
        files=[("file", ("items.csv", content)), ("file", ("other.csv", content))],
    )
    assert duplicated.status_code == 422
    for headers, rows, status in (
        (["items.id", "items.internal"], [["1", "other"]], 422),
        (["items.id", "items.count"], [["1", "2"]] * 10_001, 413),
    ):
        workbook = exports.download("items", "xlsx", headers, rows).body
        response = await preview(import_client, workbook, "items.xlsx")
        assert response.status_code == status and "__confirmation" not in response.text


@pytest.mark.parametrize("web_backend", BACKENDS, indirect=True)
async def test_import_previews_before_checked_scalar_updates(import_client, web_backend, web_admin):
    adapter, model = web_backend
    created = [
        await adapter.create(model, {"name": name, "count": 7, "active": True})
        for name in ("one", "two", "three")
    ]
    first, second, third = (row["id"] for row in created)
    listing = await import_client.get(LIST + "?q=two", headers={"X-Quite-Admin-List": "1"})
    assert 'aria-label="Import data"' in listing.text
    form = await import_client.get(IMPORT, params={"return_to": LIST + "?q=two"})
    assert 'href="/admin/models/items/?q=two"' in form.text
    assert 'enctype="multipart/form-data"' in form.text and 'type="file"' in form.text
    assert "CSV or XLSX file" in form.text and 'name="data"' not in form.text
    page = await preview(
        import_client,
        f'\ufeffitems.note,items.id,items.count,items.active\r\n"one,<em>\r\n""test""",{first},8,false\r\n'
        f",{second},7,true\r\n,{third},bad,0\r\n,999999,3,false\r\n",
        overwrite="true",
    )
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "Ready: 1" in page.text and "Unchanged: 1" in page.text and "Failed: 2" in page.text
    assert "Invalid values in count" in page.text and "Record missing or unavailable" in page.text
    assert "&lt;em&gt;" in page.text and "<em>" not in page.text
    assert "Apply changes (1)" in page.text and "Choose another file" in page.text
    plan = web_admin._import_signer.loads(confirmation(page))
    assert len(plan["rows"]) == 1 and plan["header"] == [
        "items.note",
        "items.id",
        "items.count",
        "items.active",
    ]
    assert (await adapter.get(model, {"id": first}))["count"] == 7
    assert not (await web_admin.storage.activities()).events
    result = await apply_import(import_client, page)
    assert "Import results" in result.text
    assert "Succeeded: 1" in result.text and "Failed: 0" in result.text
    updated = await adapter.get(model, {"id": first})
    assert updated["count"] == 8 and not updated["active"]
    assert updated["note"] == 'one,<em>\r\n"test"'
    for key in (second, third):
        assert (await adapter.get(model, {"id": key}))["count"] == 7
    events = (await web_admin.storage.activities()).events
    assert len(events) == 1 and events[0].action == "edit" and events[0].details
    assert (await confirm_import(import_client, page)).status_code == 400


async def test_import_rechecks_permissions_validates_and_guards_each_save(
    import_client, web_backend, web_admin
):
    adapter, model = web_backend
    schema = adapter.describe(model)
    rows = [
        await adapter.create(model, {"name": name})
        for name in ("old", "race", "blocked", "denied", "good")
    ]
    old, race, blocked, denied, good = (row["id"] for row in rows)
    rejected = set()
    hooks = []

    async def before(operation):
        assert current_operation() is operation and operation.action == "edit"
        hooks.append(operation.key["id"])
        if operation.key["id"] == blocked:
            raise ValidationError({"count": "invalid"})
        if operation.key["id"] == race:
            await adapter.update(model, {"id": race}, {"count": 5})

    def permission(request, identity, action):
        return request.path_params.get("key") not in rejected

    web_admin.configure("items", options=replace(OPTIONS, permission=permission))
    web_admin.hooks = OperationHooks(before_write=before)
    web_admin.history_level = "audit"
    sheet = "items.id,items.count\n" + "".join(f"{row['id']},9\n" for row in rows)
    page = await preview(import_client, sheet, overwrite="true")
    assert "Ready: 5" in page.text and not hooks
    await adapter.update(model, {"id": old}, {"note": "edited"})
    rejected.add(schema.record_key({"id": denied}))
    result = await apply_import(import_client, page)
    assert "Succeeded: 1" in result.text and "Failed: 4" in result.text
    assert result.text.count("Record changed since preview") == 2
    assert hooks == [race, blocked, good]
    assert [(await adapter.get(model, {"id": row["id"]}))["count"] for row in rows] == [
        0,
        5,
        0,
        0,
        9,
    ]
    events = [
        entry for entry in (await web_admin.storage.activities()).events if entry.action == "edit"
    ]
    assert len(events) == 5 and sum(entry.outcome == "success" for entry in events) == 1
    assert current_operation() is None


async def test_import_limits_and_invalid_or_duplicate_keys(import_client, web_backend):
    adapter, model = web_backend
    key = (await adapter.create(model, {"name": "example"}))["id"]
    for header in (
        "id,count",
        "items.id,count",
        "missing.id,missing.count",
        "items.id",
        "items.count",
        "items.id,items.internal",
        "items.id,items.name",
        "items.id,items.count,items.count",
        "items.id,items.__csrf",
    ):
        invalid = await preview(import_client, header + "\n1,2")
        assert invalid.status_code == 422 and "__confirmation" not in invalid.text
    for data in (
        'items.id,items.note\n1,"unterminated',
        "items.id,items.count\n",
        b"items.id,items.note\n1,\xff",
    ):
        assert (await preview(import_client, data)).status_code == 422
    # Exercise both the file limit and the entire request limit on both mounts.
    for size in (768 * 1024 + 1, 1024 * 1024 + 1):
        assert (await preview(import_client, b"x" * size)).status_code == 413
    # Duplicate keys exercise the full preview without writing a large table.
    sheet = "items.id,items.count\n" + "1,1\n" * 10_000
    full = await preview(import_client, sheet, overwrite="true")
    assert full.status_code == 200 and "Failed: 10000" in full.text
    assert "__confirmation" not in full.text
    assert (await preview(import_client, sheet + "1,1\n")).status_code == 413
    page = await preview(
        import_client, f"items.id,items.count\n{key},1\n0{key},bad\nx,2\n99,2,3", overwrite="true"
    )
    assert page.text.count("Duplicate key") == 2
    assert "Wrong number of columns" in page.text and "Invalid key" in page.text
    assert "__confirmation" not in page.text


async def test_import_rejects_tampering_and_stale_permissions(
    import_client, web_backend, web_admin
):
    adapter, model = web_backend
    key = (await adapter.create(model, {"name": "example"}))["id"]
    data = f"items.id,items.count\n{key},1"
    page = await preview(import_client, data, overwrite="true")
    token = confirmation(page)
    for post, status in (
        ({"__csrf": csrf(page), "data": data}, 422),
        ({"__csrf": csrf(page), "file": data}, 422),
        ({"__csrf": "bad", "__confirmation": token}, 403),
        ({"__csrf": csrf(page), "__confirmation": token + "tampered"}, 400),
        ({"__csrf": csrf(page), "__confirmation": token, "data": data}, 422),
    ):
        assert (await import_client.post(IMPORT, data=post)).status_code == status
    files = {"file": ("sheet.csv", data)}
    unrelated = await import_client.post(LIST + "new", data={"__csrf": csrf(page)}, files=files)
    assert unrelated.status_code == 415
    for extra, status in (
        ({"__csrf": "bad"}, 403),
        ({"__csrf": csrf(page), "__confirmation": token}, 422),
        ({"__csrf": csrf(page), "data": data}, 422),
    ):
        assert (await import_client.post(IMPORT, data=extra, files=files)).status_code == status
    web_admin.configure("items", options=replace(OPTIONS, import_fields=("note",)))
    assert (await confirm_import(import_client, page)).status_code == 422
    for options in (
        ModelOptions(),
        replace(OPTIONS, can_edit=False),
        replace(OPTIONS, permission=lambda req, identity, action: action != "view"),
    ):
        web_admin.configure("items", options=options)
        assert IMPORT not in (await import_client.get(LIST)).text
        assert (await confirm_import(import_client, page)).status_code == 403
        assert (await import_client.get(IMPORT + "?template=csv")).status_code == 403
        denied = await import_client.post(IMPORT, data={"__csrf": csrf(page)}, files=files)
        assert denied.status_code == 403
    web_admin.configure("items", options=OPTIONS)
    await login(import_client)
    response = await import_client.post(
        IMPORT, data={"__csrf": csrf(await import_client.get(IMPORT)), "__confirmation": token}
    )
    assert response.status_code == 400
    assert (await adapter.get(model, {"id": key}))["count"] == 0


def test_import_fields_must_be_safe_writable_model_fields():
    schema = ModelSchema(
        "items",
        (
            Field("id", int, primary_key=True),
            Field("name"),
            Field("api_key"),
            Field("owner", int, foreign_key="users"),
            Field("data", dict),
            Field("notes", read_only=True),
            Field("form_secret", kind="password"),
        ),
    )
    for name in ("id", "api_key", "owner", "data", "notes", "form_secret", "unknown"):
        with pytest.raises(ValueError, match="import_fields"):
            ModelOptions(import_fields=(name,), expose_sensitive_fields=("api_key",)).validate(
                schema
            )
    for options in (
        replace(OPTIONS, import_fields=("name",), exclude=("id",)),
        ModelOptions(
            import_fields=("name",), fields={"name": FieldOptions(template="control.html")}
        ),
        ModelOptions(import_fields=("name",), edit_fields=()),
        ModelOptions(input_fields=(Field("custom"),), import_fields=("custom",)),
    ):
        with pytest.raises(ValueError, match="import_fields"):
            options.validate(schema)


async def test_import_batches_native_previews_and_preserves_custom_reads(
    import_client, web_backend, web_admin, monkeypatch
):
    adapter, model = web_backend
    created = [await adapter.create(model, {"name": f"item-{i}"}) for i in range(26)]
    sheet = "items.id,items.count\n" + "".join(f"{row['id']},1\n" for row in created)
    calls = []
    read = adapter._list

    async def count_reads(model, query, **kwargs):
        calls.append(query.limit)
        return await read(model, query, **kwargs)

    monkeypatch.setattr(adapter, "_list", count_reads)
    assert "Ready: 26" in (await preview(import_client, sheet, overwrite="true")).text
    assert calls == [26]

    calls.clear()
    web_admin.configure("items", options=replace(OPTIONS, deferred_fields=("note",)))
    assert "Ready: 26" in (await preview(import_client, sheet, overwrite="true")).text
    assert calls == [25, 1]

    async def restricted_get(model, key):
        return None

    monkeypatch.setattr(adapter, "get", restricted_get)
    denied = await preview(import_client, sheet, overwrite="true")
    assert "Failed: 26" in denied.text and "__confirmation" not in denied.text
    assert calls == [25, 1]


@pytest.mark.parametrize(
    ("extra_columns", "length", "expected"),
    [(1, 120, [250, 1]), (62, 120, [128, 123]), (1, 65536, [25] * 10 + [1])],
)
async def test_import_sizes_reads_for_the_full_revision(
    tmp_path, auth, monkeypatch, extra_columns, length, expected
):
    engine = create_engine(f"sqlite:///{tmp_path}/inventory.db")
    items = Table(
        "items",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("stock", Integer),
        *(Column(f"extra{i}", String(length)) for i in range(extra_columns)),
    )
    try:
        items.create(engine)
        with engine.begin() as connection:
            connection.execute(items.insert(), [{"id": i, "stock": 1} for i in range(1, 252)])
        adapter = SQLAdapter(engine)
        admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
        admin.configure("items", options=ModelOptions(import_fields=("stock",)))
        host = FastAPI()
        admin.mount_fastapi(host)
        sizes = []
        read = adapter._list

        async def count_reads(model, query, **kwargs):
            sizes.append(query.limit)
            assert query.columns is None  # The worker reads the whole record with get().
            return await read(model, query, **kwargs)

        monkeypatch.setattr(adapter, "_list", count_reads)
        async with (
            admin.lifespan(),
            AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client,
        ):
            await login(client)
            sheet = "items.id,items.stock\n" + "".join(f"{i},2\n" for i in range(1, 252))
            page = await preview(client, sheet, overwrite="true")
            assert "Ready: 251" in page.text
            assert sizes == expected
    finally:
        engine.dispose()


async def test_import_prepares_create_fields_once_per_preview_and_worker_batch(
    import_client, web_admin, web_backend, monkeypatch
):
    from quite_admin._admin.worker import _BATCH

    prepared = parsed = 0
    original = ModelOptions.writable_fields

    def count_fields(self, schema, creating):
        nonlocal prepared
        if creating:
            prepared += 1
        return original(self, schema, creating)

    def parse(value):
        nonlocal parsed
        parsed += 1
        return value

    monkeypatch.setattr(ModelOptions, "writable_fields", count_fields)
    adapter, model = web_backend
    key = (await adapter.create(model, {"name": "existing"}))["id"]
    options = replace(
        OPTIONS,
        import_fields=("name", "count"),
        create_fields=("name",),
        fields={"name": FieldOptions(parser=parse)},
    )
    web_admin.configure("items", options=options)
    count = _BATCH + 1
    # count is only writable on edits. Never reuse that mapping for creation.
    sheet = f"items.id,items.name,items.count\n{key},,7\n"
    sheet += "".join(f",new-{i},\n" for i in range(count))
    for attempt in (1, 2):
        page = await preview(import_client, sheet, create="true", overwrite="true")
        assert f"Ready: {count + 1}" in page.text
        assert (prepared, parsed) == (attempt, attempt * count)
    result = await apply_import(import_client, page)
    assert f"Succeeded: {count + 1}" in result.text
    assert (await adapter.get(model, {"id": key}))["count"] == 7
    assert (prepared, parsed) == (4, 3 * count)


@pytest.mark.parametrize("dynamic", [True, False])
async def test_import_rechecks_field_restrictions_inside_a_batch(
    import_client, web_backend, web_admin, dynamic, queue
):
    adapter, model = web_backend
    keys = [(await adapter.create(model, {"name": name}))["id"] for name in ("first", "second")]
    protected = adapter.describe(model).record_key({"id": keys[1]})
    restricted = ContextVar("restricted", default=False)
    applying = False

    def permission(request, identity, action):
        restricted.set(applying and request.path_params.get("key") == protected)
        return True

    class DynamicFields(dict):
        def get(self, name, default=None):
            if name == "count":
                return FieldOptions(read_only=restricted.get())
            return super().get(name, default)

    fields = {}

    def restrict_next_row(operation, saved):
        fields["count"] = FieldOptions(read_only=True)

    if dynamic:
        options = replace(OPTIONS, fields=DynamicFields(), permission=permission)
    else:
        options = replace(OPTIONS, fields=fields)
        web_admin.hooks = OperationHooks(after_write=restrict_next_row)
    web_admin.configure("items", options=options)
    sheet = "items.id,items.count\n" + "".join(f"{key},3\n" for key in keys)
    review = await preview(import_client, sheet, overwrite="true")
    assert "Ready: 2" in review.text
    applying = True
    assert (await confirm_import(import_client, review)).status_code == 303
    await web_admin.run_bulk_job(queue.pop())
    assert (await adapter.get(model, {"id": keys[0]}))["count"] == 3
    assert (await adapter.get(model, {"id": keys[1]}))["count"] == 0


async def test_import_preserves_custom_parsing_and_rechecks_writable_fields(
    import_client, web_admin, web_backend
):
    adapter, model = web_backend
    denied = False

    class RestrictedOptions(ModelOptions):
        def parse_values(self, schema, data, creating, **kwargs):
            if data.get("name") == "forbidden":
                raise ValidationError({"name": "Invalid value"})
            return super().parse_values(schema, data, creating, **kwargs)

        def writable_fields(self, schema, creating):
            fields = super().writable_fields(schema, creating)
            if creating and denied:
                fields.pop("name")
            return fields

    web_admin.configure("items", options=RestrictedOptions(import_fields=("name",)))
    sheet = "items.id,items.name\n,accepted\n,forbidden"
    page = await preview(import_client, sheet, create="true")
    assert "Ready: 1" in page.text and "Failed: 1" in page.text
    denied = True
    result = await apply_import(import_client, page)
    assert "Failed: 1" in result.text and "Succeeded: 0" in result.text
    assert (await adapter.list(model, Query())).total == 0


async def test_import_revalidates_normalized_edits_and_supplies_the_guard(
    import_client, web_backend, web_admin
):
    adapter, model = web_backend
    key = (await adapter.create(model, {"name": "item"}))["id"]
    calls = []

    async def service(operation, payload, *, guard):
        calls.append(payload)
        return await adapter.save_checked(model, operation.key, operation.values, {}, guard=guard)

    options = replace(OPTIONS, update_handler=service)
    web_admin.configure("items", options=options)
    sheet = f"items.id,items.note\n{key},text"
    page = await preview(import_client, sheet, overwrite="true")
    web_admin.configure(
        "items", options=replace(options, fields={"note": FieldOptions(parser=str.upper)})
    )
    denied = await apply_import(import_client, page)
    assert "Failed: 1" in denied.text and not calls
    updated = await apply_import(
        import_client, await preview(import_client, sheet, overwrite="true")
    )
    assert "Succeeded: 1" in updated.text and calls == [{"note": "TEXT"}]
    assert (await adapter.get(model, {"id": key}))["note"] == "TEXT"


async def test_import_template_requires_every_part_of_a_composite_key(tmp_path, auth):
    engine = create_engine(f"sqlite:///{tmp_path}/inventory.db")
    items = Table(
        "items",
        MetaData(),
        Column("region", String, primary_key=True),
        Column("sku", String, primary_key=True),
        Column("stock", Integer),
    )
    try:
        items.create(engine)
        adapter = SQLAdapter(engine)
        admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
        admin.configure("items", options=ModelOptions(import_fields=("stock",)))
        model = next(iter(await adapter.discover()))
        for region in ("west", "east"):
            await adapter.create(model, {"region": region, "sku": "A/1", "stock": 1})
        host = FastAPI()
        admin.mount_fastapi(host)
        async with (
            admin.lifespan(),
            AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client,
        ):
            await login(client)
            template = await client.get(IMPORT + "?template=csv")
            assert template.content.decode("utf-8-sig").splitlines() == [
                "items.region,items.sku,items.stock"
            ]
            assert (await preview(client, "items.sku,items.stock\nA/1,5")).status_code == 422
            page = await preview(
                client,
                template.content + b"east,A/1,5\nnorth,A/1,7\n",
                overwrite="true",
                create="true",
            )
            assert "To create: 1" in page.text and "To update: 1" in page.text
            result = await apply_import(client, page)
            assert "Succeeded: 2" in result.text and "A/1" not in result.text
        assert (await adapter.get(model, {"region": "west", "sku": "A/1"}))["stock"] == 1
        assert (await adapter.get(model, {"region": "east", "sku": "A/1"}))["stock"] == 5
        assert (await adapter.get(model, {"region": "north", "sku": "A/1"}))["stock"] == 7
    finally:
        engine.dispose()
