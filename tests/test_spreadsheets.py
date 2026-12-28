"""Small standards-based spreadsheet fixtures, without an Excel runtime dependency."""

import csv
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipExtFile, ZipFile

import pytest
from starlette.exceptions import HTTPException

from quite_admin import exports
from quite_admin._admin import spreadsheets
from quite_admin._admin.spreadsheets import read_sheet

_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_HEADER = '<row r="2"><c t="s"><v>0</v></c><c t="s"><v>1</v></c><c t="s"><v>2</v></c></row>'


def workbook(
    content="",
    *,
    target="worksheets/sheet2.xml",
    mode="Internal",
    encoding="utf-8",
    declaration="",
    trailer="",
    shared=None,
    extra=None,
    compression=ZIP_DEFLATED,
):
    output = BytesIO()
    with ZipFile(output, "w", compression) as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{_NS}" xmlns:r="{_DOC}"><sheets>'
            '<sheet r:id="main" sheetId="2" name="Products"/>'
            '<sheet r:id="other" sheetId="1" name="Other"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{_RELS}">'
            f'<Relationship Id="other" Target="worksheets/sheet1.xml" Type="{_DOC}/worksheet"/>'
            f'<Relationship Id="main" Target="{target}" Type="{_DOC}/worksheet" '
            f'TargetMode="{mode}"/>'
            f'<Relationship Id="text" Target="sharedStrings.xml" Type="{_DOC}/sharedStrings"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/sharedStrings.xml",
            shared
            or f'<sst xmlns="{_NS}"><si><t>id</t></si><si><t>note</t></si>'
            "<si><t>active</t></si><si><r><t>Café </t></r><r><t>&amp; чай</t></r>"
            "<rPh><t>phonetic</t></rPh></si></sst>",
        )
        archive.writestr(
            "xl/worksheets/sheet2.xml",
            (
                declaration + f'<worksheet xmlns="{_NS}"><sheetData>'
                f"{_HEADER}{content}</sheetData>{trailer}</worksheet>"
            ).encode(encoding),
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{_NS}"><sheetData>'
            "<row><c><v>99</v></c></row></sheetData></worksheet>",
        )
        for name, value in (extra or {}).items():
            archive.writestr(name, value)
    return output.getvalue()


def rejected(name, data, status=422):
    with pytest.raises(HTTPException) as error:
        read_sheet(name, data)
    assert error.value.status_code == status
    message = "Spreadsheet too large." if status == 413 else "Invalid CSV or XLSX file."
    assert error.value.detail == message


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_empty_template_and_exported_values_roundtrip(kind):
    header = ["id", "note"]
    rows = [["9007199254740993", 'A "quote", <текст> & more'], ["2", None]]
    name = "Products." + kind.upper()
    template = exports.download("products-template", kind, header, [])
    assert read_sheet(name, template.body) == (header, [])
    export = exports.download("products", kind, header, rows)
    assert read_sheet(name, export.body) == (header, [(2, rows[0]), (3, ["2", ""])])


@pytest.mark.parametrize("delimiter", [",", ";"])
def test_utf8_csv_preserves_quoted_cells_and_source_line_numbers(delimiter):
    source = (
        '\r\n"i,d";note\r\n1;"first; line\r\nnext ""text"""\r\n;\r\n\r\n2; чай \r\n3\r\n'
    ).replace(";", delimiter)
    assert read_sheet("items.csv", source.encode("utf-8-sig")) == (
        ["i,d", "note"],
        [(3, ["1", f'first{delimiter} line\r\nnext "text"']), (7, ["2", " чай "]), (8, ["3"])],
    )


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("prices.xls", b"id,price\r\n1,2"),
        ("prices", b"id,price"),
        ("prices.csv.exe", b"id,price"),
        ("prices.csv", b"\xffid,price"),
        ("prices.csv", b"id,price\n1,\0"),
        ("prices.csv", b'key,note\n1,"broken'),
        ("prices.csv", b'key,note\n1,bro"ken'),
        ("prices.csv", b'key,note\n1,"first ""quoted"" field"\n2,bad"field"'),
        ("prices.csv", b'key;note\n1;"first\nline"\n2,bad"'),
        ("prices.csv", b'key,note\n1,"bad"text'),
        ("prices.csv", b"\r\n,\n"),
        ("prices.csv", exports._xlsx(["id", "price"], [])),
        ("prices.xlsx", b"id,price"),
        ("prices.xlsx", b"PK\x03\x04broken"),
    ],
)
def test_malformed_files(name, content):
    rejected(name, content)


@pytest.mark.parametrize(
    "target", ["worksheets/sheet2.xml", "./worksheets/sheet2.xml", "/xl/worksheets/sheet2.xml"]
)
@pytest.mark.parametrize("compression", [ZIP_STORED, ZIP_DEFLATED])
def test_first_sheet_uses_relationships_rich_strings_sparse_cells_and_real_row_numbers(
    target, compression
):
    book = workbook(
        '<row r="3"/>'
        '<row r="5"><c r="A5"><v>12</v></c><c r="C5" t="b"><v>1</v></c></row>'
        '<row><c t="n"><v>13</v></c><c t="s"><v>3</v></c></row>'
        '<row><c r="A10"><v>14</v></c><c t="inlineStr"><is><r><t>План</t></r>'
        '<r><t> №1</t></r></is></c><c t="b"><v>0</v></c></row>',
        target=target,
        compression=compression,
    )
    assert read_sheet("sample.xlsx", book) == (
        ["id", "note", "active"],
        [(5, ["12", "", "true"]), (6, ["13", "Café & чай", ""]), (10, ["14", "План №1", "false"])],
    )


def test_xlsx_mixed_namespaces_and_late_formula_after_many_distinct_tags():
    extra = "".join(f"<ext{i}/>" for i in range(80))
    row = (
        '<row xmlns="" xmlns:s="urn:sheet"><ext/><s:c><s:v>1</s:v></s:c>'
        '<c t="inlineStr"><is><s:t>ok</s:t></is></c><s:c t="b"><v>0</v></s:c></row>'
    )
    assert read_sheet("sheet.xlsx", workbook(extra + row))[1] == [(3, ["1", "ok", "false"])]
    rejected("sheet.xlsx", workbook(extra + row + '<ext xmlns:q="urn:other"><q:f/></ext>'))


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-16-be"])
def test_xml_encoding_cannot_bypass_doctype_rejection(encoding):
    declared = "UTF-8" if encoding == "utf-8" else "UTF-16"
    prolog = f'<?xml version="1.0" encoding="{declared}"?>'
    valid = workbook(encoding=encoding, declaration=prolog)
    assert read_sheet("sheet.xlsx", valid) == (["id", "note", "active"], [])
    for dtd in ("<!DOCTYPE worksheet>", '<!DOCTYPE worksheet [<!ENTITY name "sample">]>'):
        rejected("sheet.xlsx", workbook(encoding=encoding, declaration=prolog + dtd))


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"])
def test_streamed_xml_decodes_split_declarations_and_shared_or_inline_text(monkeypatch, encoding):
    monkeypatch.setattr(spreadsheets, "_XML_CHUNK", 67)
    declared = "UTF-8" if encoding == "utf-8-sig" else "UTF-16"
    prefix = '<?xml version="1.0"' + " " * 80
    prolog = prefix + f'encoding="{declared}"?>'
    value = "🌱" * 100
    shared = (
        prolog + f'<sst xmlns="{_NS}"><si><t>id</t></si><si/><si/>'
        f"<si><r><t>{value}</t></r><r><t>!</t></r></si></sst>"
    ).encode(encoding)
    row = f'<row><c t="s"><v>3</v></c><c t="inlineStr"><is><t>{value}</t></is></c></row>'
    book = workbook(row, encoding=encoding, declaration=prolog, shared=shared)
    assert read_sheet("sheet.xlsx", book) == (["id", "", ""], [(3, [value + "!", value, ""])])
    rejected("sheet.xlsx", workbook(encoding=encoding, declaration=prefix + 'encoding="latin1"?>'))
    rejected("sheet.xlsx", workbook(encoding=encoding, declaration=prolog + "<!DOCTYPE worksheet>"))


def test_xlsx_consumes_rows_before_reading_the_entire_worksheet(monkeypatch):
    monkeypatch.setattr(spreadsheets, "_XML_CHUNK", 512)
    book = workbook("<row><c><v>1</v></c></row>" * 100)
    read = ZipExtFile.read
    position = 0

    def track(member, n=-1):
        nonlocal position
        data = read(member, n)
        if member.name.endswith("sheet2.xml"):
            position += len(data)
        return data

    monkeypatch.setattr(ZipExtFile, "read", track)
    rows = spreadsheets._xlsx_rows(book)
    assert next(rows)[0] == 2
    first = position
    assert sum(1 for _ in rows) == 100
    assert 0 < first < position


def test_xlsx_checks_the_entire_document_but_only_reads_rows_in_the_first_table():
    extra = "<row/>" * 6_000
    row = "<row><c><v>1</v></c></row>"
    second = f"<sheetData>{row}</sheetData>"
    book = workbook(f"<ext>{row}</ext>{row}", trailer=extra + second)
    assert read_sheet("sheet.xlsx", book)[1] == [(3, ["1", "", ""])]
    for invalid in ("<ext><f/></ext>", "<open>", "\x00"):
        rejected("sheet.xlsx", workbook(row, trailer=extra + invalid))
    rejected("sheet.xlsx", workbook(row, trailer=extra + "<x>" * 64 + "</x>" * 64), 413)
    rejected("sheet.xlsx", workbook(row, trailer="<x/>" * 300_000), 413)


@pytest.mark.parametrize(
    "content",
    [
        "<row><c><f>1+2</f><v>3</v></c></row>",
        "<row><c><f/></c></row>",
        '<row><c t="e"><v>#N/A</v></c></row>',
        '<row><c t="s"><v>-1</v></c></row>',
        '<row><c t="s"><v>99</v></c></row>',
        '<row><c t="b"><v>2</v></c></row>',
        '<row><c r="A3"/><c r="A3"/></row>',
        '<row r="3"><c r="A4"/></row>',
        '<row r="1"/>',
        "<row>",
    ],
)
def test_xlsx_rejects_formula_error_unknown_value_and_ambiguous_coordinates(content):
    rejected("book.xlsx", workbook(content))


def test_external_links_unknown_sheet_and_invalid_zip_entries():
    rejected("book.xlsx", workbook(mode="External"))
    rejected("book.xlsx", workbook(target="/xl/worksheets/missing.xml"))
    rejected("book.xlsx", workbook(target="../other.xml"))
    rejected("book.xlsx", workbook(extra={"../extra.xml": "invalid"}))
    rejected("book.xlsx", workbook(shared=b"<!DOCTYPE sst><sst/>"))
    rejected("book.xlsx", workbook(extra={"extra.xml": "x" * (8 * 1024 * 1024)}), 413)
    rejected("book.xlsx", workbook(extra={f"part-{i}": "" for i in range(510)}), 413)


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_row_limit_excludes_header_and_blank_lines(kind):
    def generate(count):
        if kind == "csv":
            return b"id,note\n\n" + b"1,ok\n" * count
        return workbook("<row><c><v>1</v></c></row>" * count)

    name = "input." + kind
    _, rows = read_sheet(name, generate(10_000))
    assert len(rows) == 10_000 and rows[-1][0] == 10_002
    rejected(name, generate(10_001), 413)


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_total_utf8_text_limit_includes_header_and_ignores_delimiters(kind):
    header = ["id", "note"]
    # Each row has 32 KiB of cell text, with six bytes reserved for the header.
    value = "я" * 16_383 + "x"
    rows = [["1", value] for _ in range(12)]
    rows[-1][1] = value[3:]
    name = "input." + kind
    sheet = exports.download("input", kind, header, rows).body
    assert len(read_sheet(name, sheet)[1]) == 12
    rows[-1][1] += "x"
    rejected(name, exports.download("input", kind, header, rows).body, 413)


@pytest.mark.parametrize("value", [b"x" * (128 * 1024), "я".encode() * (64 * 1024)])
def test_csv_single_cell_limit_preserves_host_settings(value):
    original = csv.field_size_limit()
    data = b"id,note\n1," + value
    assert read_sheet("input.csv", data)[1] == [(2, ["1", value.decode()])]
    rejected("input.csv", data + b"x", 413)
    assert csv.field_size_limit() == original


def test_file_column_and_reused_string_limits():
    rejected("input.csv", b", ".join([b"x"] * 101), 413)
    rejected("input.csv", b"\n" * (768 * 1024 + 1), 413)
    rejected("book.xlsx", workbook('<row><c r="CW3"><v>1</v></c></row>'), 413)
    rejected("book.xlsx", workbook("<row>" + "<c/>" * 101 + "</row>"), 413)
    shared = f'<sst xmlns="{_NS}"><si><t>{"x" * 20000}</t></si><si/><si/></sst>'
    rejected("book.xlsx", workbook('<row><c t="s"><v>0</v></c></row>' * 19, shared=shared), 413)
