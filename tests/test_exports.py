import csv
import io
from decimal import Decimal
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from starlette.exceptions import HTTPException

from quite_admin import Admin, FieldOptions, ModelOptions, exports
from quite_admin.relations import RelationAdapter

from .helpers import login
from .test_relations import related_backend  # noqa: F401, F811


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
@pytest.mark.parametrize("format", ["csv", "xlsx"])
async def test_filtered_export_all_pages_and_literal_cells(admin, backend, framework, format):
    adapter, model = backend
    await adapter.create(model, {"name": '=HYPERLINK("bad")', "count": 9007199254740993})
    await adapter.create(model, {"name": "Other", "count": 3})
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        params = [
            ("export", format),
            ("columns", "name"),
            ("columns", "count"),
            ("f.count.gte", "4"),
            ("limit", "1"),
            ("page", "999"),
        ]
        response = await client.get("/admin/models/items/", params=params)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert f'filename="items.{format}"' in response.headers["content-disposition"]
        if format == "csv":
            rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
            assert rows == [["name", "count"], ['\'=HYPERLINK("bad")', "9007199254740993"]]
        else:
            with ZipFile(io.BytesIO(response.content)) as archive:
                xml = fromstring(archive.read("xl/worksheets/sheet1.xml"))
                ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                assert not xml.findall(".//s:f", ns)
                assert [item.text for item in xml.findall(".//s:t", ns)] == [
                    "name",
                    "count",
                    '=HYPERLINK("bad")',
                    "9007199254740993",
                ]
                for name in archive.namelist():
                    fromstring(archive.read(name))
        for extra in [
            [("columns", "internal")],
            [("columns", "name"), ("columns", "name")],
            [("columns", "missing")],
            [],
        ]:
            invalid = await client.get("/admin/models/items/", params=[("export", format), *extra])
            assert invalid.status_code == 400
        bad_filter = await client.get(
            "/admin/models/items/",
            params={"export": format, "columns": "name", "f.count.gte": "invalid"},
        )
        assert bad_filter.status_code == 422
        unsupported = await client.get(
            "/admin/models/items/", params={"export": "json", "columns": "name"}
        )
        assert unsupported.status_code == 400


async def test_export_requires_auth_view_and_rejects_truncation(admin, backend, monkeypatch):
    adapter, model = backend
    for name in ("One", "Two"):
        await adapter.create(model, {"name": name})
    host = FastAPI()
    admin.mount_fastapi(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        path = "/admin/models/items/?export=csv&columns=name"
        assert (await client.get(path)).status_code == 303
        await login(client)
        monkeypatch.setattr(exports, "MAX_ROWS", 1)
        assert (await client.get(path)).status_code == 413
        admin.configure("items", options=ModelOptions(permission=lambda r, i, a: a != "view"))
        assert (await client.get(path)).status_code == 403
        assert 'class="export-panel' not in (await client.get("/admin/models/items/")).text


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_export_related_columns_and_target_permissions(related_backend, auth, framework):  # noqa: F811
    adapter, models = related_backend
    parent = await adapter.create(models["parents"], {"name": "Parent"})
    fk = next(f.name for f in adapter.describe(models["children"]).fields if f.foreign_key)
    for name in ("Alpha", "Beta"):
        await adapter.create(models["children"], {"name": name, fk: parent["id"]})
    relation = next(
        item for item in adapter.relations(models["parents"]) if item.target is models["children"]
    )
    assert isinstance(adapter, RelationAdapter)
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        params = [("export", "csv"), ("columns", "name"), ("columns", relation.name + ".name")]
        response = await client.get("/admin/models/parents/", params=params)
        assert response.status_code == 200, response.text
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        assert rows[1] == ["Parent", "Alpha\nBeta"]
        admin.configure("children", options=ModelOptions(exclude=("name",)))
        assert (await client.get("/admin/models/parents/", params=params)).status_code == 400
        admin.configure("children", options=ModelOptions(permission=lambda r, i, a: a != "view"))
        assert (await client.get("/admin/models/parents/", params=params)).status_code == 400


class _Label(str):
    """Treat the underlying Unicode text consistently, including custom formatters."""

    def _unexpected(self, *args, **kwargs):
        raise AssertionError("Export used an overridden str method")

    __getitem__ = __len__ = __str__ = __radd__ = encode = isascii = lstrip = _unexpected


def test_export_size_limits_and_csv_formula_escaping(monkeypatch):
    values = ["=1", " +1", "@cmd", "\tdata", "\n=1", "\rdata", "\xa0\t-2", "text,with\nnewline"]
    response = exports.download("items", "csv", ["name"], [[value] for value in values])
    rows = list(csv.reader(io.StringIO(response.body.decode("utf-8-sig"), newline="")))
    assert [row[0] for row in rows[1:]] == ["'" + value for value in values[:-1]] + values[-1:]

    # Together the header and the value take eight bytes before CSV formatting.
    monkeypatch.setattr(exports, "MAX_BYTES", 7)
    monkeypatch.setattr(exports, "_csv", lambda _: pytest.fail("Oversize input reached the writer"))
    with pytest.raises(HTTPException) as exc:
        exports.download("items", "csv", [_Label("name")], [[_Label("🙂")]])
    assert exc.value.status_code == 413


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_csv_preserves_exact_bytes_and_checks_encoded_size(
    web_admin, web_backend, framework, monkeypatch
):
    adapter, model = web_backend
    await adapter.create(model, {"name": "\u2003=1", "note": '"тест",\r\n🙂'})
    await adapter.create(model, {"name": " \tlabel", "note": None})
    web_admin.configure(
        "items",
        options=ModelOptions(fields={"name": FieldOptions(formatter=_Label)}),
    )
    expected = 'name,note\r\n\'\u2003=1,"""тест"",\r\n🙂"\r\n \tlabel,\r\n'.encode("utf-8-sig")
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(web_admin, "mount_" + framework)(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        url = "/admin/models/items/?columns=name&columns=note&export=csv&sort=id"
        monkeypatch.setattr(exports, "MAX_BYTES", len(expected))
        response = await client.get(url)
        assert response.status_code == 200
        assert response.content == expected

        # The BOM, quoting, formula guards and delimiters count towards the output limit.
        monkeypatch.setattr(exports, "MAX_BYTES", len(expected) - 1)
        rejected = await client.get(url)
        assert rejected.status_code == 413
        assert "content-disposition" not in rejected.headers

        # The input budget includes the names of the selected columns.
        payload_bytes = len('\u2003=1"тест",\r\n🙂 \tlabel'.encode())
        monkeypatch.setattr(exports, "MAX_BYTES", payload_bytes + len("namenote") - 1)
        monkeypatch.setattr(exports, "_csv", lambda _: pytest.fail("Oversize input reached writer"))
        assert (await client.get(url)).status_code == 413


def test_csv_matches_python_across_rows_and_chunks(monkeypatch):
    whitespace = (
        "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
        + "".join(chr(i) for i in range(0x2000, 0x200B))
        + "\u2028\u2029\u202f\u205f\u3000"
    )
    rows = [
        [_Label(space + "\t" + prefix + "1"), space, space + "text", None]
        for space in whitespace
        for prefix in "=+-@"
    ]
    rows.extend(
        [
            (),
            [None],
            [""],
            ["\ufeff@literal", "\u200b=literal", " \tdata", "\rdata", "\n", "\t"],
            ['a\0,""\r\n🙂\ufffe', None, "", " "],
            ["x" * (128 * 1024 - 1) + '🙂"', '"' * (128 * 1024), "end"],
        ]
    )
    expected = exports._csv_python(rows)
    monkeypatch.setattr(exports, "MAX_BYTES", len(expected))
    assert exports._csv(iter(rows)) == expected
    monkeypatch.setattr(exports, "MAX_BYTES", len(expected) - 1)
    with pytest.raises(HTTPException) as exc:
        exports._csv(iter(rows))
    assert exc.value.status_code == 413


def test_csv_encoder_does_not_retry_after_failure(monkeypatch):
    def broken(batch, write, remaining):
        write(b"partial")
        raise RuntimeError("Encoder failed")

    monkeypatch.setattr(exports, "_write_csv_rows", broken)
    with pytest.raises(RuntimeError, match="Encoder failed"):
        exports.download("items", "csv", ["name"], [["text"]])


@pytest.mark.skipif(exports._write_csv_rows is None, reason="Native wheel only")
def test_csv_native_limits_types_and_errors():
    write = exports._write_csv_rows
    parts = []
    limit = 128 * 1024
    rows = [("a" * (limit - 1) + "🙂", None)]
    expected = exports._csv_python(rows)[3:]
    write(rows, parts.append, len(expected))
    assert [len(part) for part in parts] == [limit, len(expected) - limit]
    assert b"".join(parts) == expected
    parts.clear()
    with pytest.raises(BufferError):
        write(rows, parts.append, len(expected) - 1)
    assert sum(map(len, parts)) <= len(expected) - 1

    for batch in (None, [None], [[42]], [[b"bytes"]]):
        with pytest.raises(TypeError):
            write(batch, parts.append, 100)
    with pytest.raises(TypeError):
        write(rows, None, 100)
    with pytest.raises(ValueError):
        write(rows, parts.append, -1)
    with pytest.raises(OverflowError):
        write(rows, parts.append, 2**100)
    with pytest.raises(UnicodeEncodeError):
        write([["\ud800"]], parts.append, 100)

    def fail(chunk):
        raise OSError("Write failed")

    with pytest.raises(OSError, match="Write failed"):
        write(rows, fail, len(expected))


def test_xlsx_wide_row_preserves_text_and_utf16_limit():
    # One row exceeds the batch budget by itself. XML escaping expands it further.
    amount = str(Decimal("12345678901234567890.0001200"))
    limit = "🙂" * 16383 + "x"
    wide = ["&" * 32767] * 5
    values = [
        _Label("  left\0right\ufffe\ufffd\uffff  "),
        "\x01\x0b\x1f",
        "",
        None,
        "9007199254740993",
        amount,
        _Label(limit),
        *wide,
    ]
    headers = [f"field_{index}" for index in range(len(values))]
    tail = ["last"] * len(values)
    response = exports.download("items", "xlsx", headers, [values, tail])
    with ZipFile(io.BytesIO(response.body)) as archive:
        sheet = fromstring(archive.read("xl/worksheets/sheet1.xml"))
    expected = ["  leftright\ufffd  ", None, None, None, "9007199254740993", amount, limit, *wide]
    rows = sheet.findall("{*}sheetData/{*}row")
    for row, expected_row in zip(rows, (headers, expected, tail), strict=True):
        for cell, value in zip(row.findall("{*}c"), expected_row, strict=True):
            assert cell.get("t") == "inlineStr"
            text = cell.find("{*}is/{*}t")
            assert text is not None
            assert text.get("{http://www.w3.org/XML/1998/namespace}space") == "preserve"
            assert text.text == value
    for oversized in ("🙂" * 16384, "x" * 32768, _Label("🙂" * 16384)):
        with pytest.raises(HTTPException) as exc:
            exports.download("items", "xlsx", ["name"], [[oversized]])
        assert exc.value.status_code == 413


def test_xlsx_batches_bound_text_and_match_python(monkeypatch):
    rows = [["<>&\0after", None, "🙂"] for _ in range(65)]
    wide = ("&" * 32767,) * 5
    data = [*rows, wide, ["\x01", "  =1+1  ", "\ufffe\uffff"], ["last"]]
    batches = list(exports._batches(data))
    assert [len(batch) for batch in batches] == [64, 1, 1, 2]
    for batch in batches:
        assert exports._encode_xlsx_rows(batch) == exports._encode_xlsx_rows_python(batch)

    # A broken encoder must not silently retry or serve a partial workbook.
    def broken(batch):
        raise RuntimeError("Encoder failed")

    monkeypatch.setattr(exports, "_encode_xlsx_rows", broken)
    with pytest.raises(RuntimeError, match="Encoder failed"):
        exports.download("items", "xlsx", ["name"], [["text"]])
    assert exports.download("items", "csv", ["name"], [["text"]]).status_code == 200


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_xlsx_preserves_rows_across_batches_and_checks_finished_archive(
    web_admin, web_backend, framework, monkeypatch
):
    adapter, model = web_backend
    web_admin.configure(
        "items", options=ModelOptions(fields={"name": FieldOptions(formatter=_Label)})
    )
    # The header and 62 records put the next two rows on either side of a 64-row boundary.
    prefix = [[str(i), None] for i in range(62)]
    for name, note in prefix:
        await adapter.create(model, {"name": name, "note": note})
    await adapter.create(model, {"name": "  A & <B>  ", "note": "Пример\n🙂\x01"})
    await adapter.create(model, {"name": "=1+2", "note": None})
    await adapter.create(model, {"name": "last", "note": "end"})
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(web_admin, "mount_" + framework)(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        url = "/admin/models/items/?columns=name&columns=note&export=xlsx&sort=id"
        response = await client.get(url)
        assert response.status_code == 200
        with ZipFile(io.BytesIO(response.content)) as archive:
            sheet = fromstring(archive.read("xl/worksheets/sheet1.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        assert not sheet.findall(".//s:f", ns)
        assert [
            [cell.text for cell in row.findall("s:c/s:is/s:t", ns)]
            for row in sheet.findall("s:sheetData/s:row", ns)
        ] == [
            ["name", "note"],
            *prefix,
            ["  A & <B>  ", "Пример\n🙂"],
            ["=1+2", None],
            ["last", "end"],
        ]
        # All values fit into this budget, but the complete ZIP exceeds it.
        monkeypatch.setattr(exports, "MAX_BYTES", 512)
        rejected = await client.get(url)
        assert rejected.status_code == 413
        assert "content-disposition" not in rejected.headers
