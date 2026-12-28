"""Bounded, dependency-free data exports. Spreadsheet cells never contain formulas."""

from __future__ import annotations

import csv
import io
import re
from codecs import BOM_UTF8
from collections.abc import Iterable, Iterator, Sequence
from itertools import chain, islice
from zipfile import ZIP_DEFLATED, ZipFile

from starlette.exceptions import HTTPException
from starlette.responses import Response

MAX_ROWS = 10_000
MAX_JOIN_ROWS = 1_000
MAX_LINKS = 10_000
MAX_BYTES = 32 * 1024 * 1024
_SIZE_ERROR = "Export is too large. Narrow the filters."
FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_BATCH_ROWS = 64
_BATCH_CHARS = 128 * 1024
_Row = Sequence[str | None]


def _batches(rows: Iterable[_Row]) -> Iterator[list[_Row]]:
    """Keep short rows together and write unusually large rows individually."""
    batch = []
    chars = 0
    for row in rows:
        size = sum(str.__len__(value) for value in row if value is not None)
        if batch and (len(batch) == _BATCH_ROWS or chars + size > _BATCH_CHARS):
            yield batch
            batch = []
            chars = 0
        batch.append(row if isinstance(row, (list, tuple)) else tuple(row))
        chars += size
    if batch:
        yield batch


def _encode_xlsx_rows_python(batch: list[_Row]) -> bytes:
    """Only cell text is dynamic. Keep it literal, including formula-like strings."""
    parts = []
    append = parts.append
    clean = _XML_INVALID.sub
    for row in batch:
        if not row:
            append("<row />")
            continue
        append("<row>")
        for value in row:
            text = clean("", value) if value is not None else ""
            if text:
                append('<c t="inlineStr"><is><t xml:space="preserve">')
                append(text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
                append("</t></is></c>")
            else:
                append('<c t="inlineStr"><is><t xml:space="preserve" /></is></c>')
        append("</row>")
    return "".join(parts).encode("utf-8")


try:
    from ._speedups import encode_xlsx_rows as _encode_xlsx_rows
except ImportError:
    _encode_xlsx_rows = _encode_xlsx_rows_python


def _xlsx(headers: Sequence[str], rows: Sequence[Sequence[str | None]]) -> bytes:
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    output = io.BytesIO()
    relns = "http://schemas.openxmlformats.org/package/2006/relationships"
    docrel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    sheettype = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{sheettype}.sheet.main+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" '
            f'ContentType="{sheettype}.worksheet+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{sheettype}.styles+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{relns}">'
            f'<Relationship Id="rId1" Type="{docrel}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{ns}" xmlns:r="{docrel}">'
            '<sheets><sheet name="Export" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{relns}">'
            f'<Relationship Id="rId1" Type="{docrel}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{docrel}/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/styles.xml",
            f'<styleSheet xmlns="{ns}">'
            '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="1"><xf applyAlignment="1"><alignment wrapText="1" '
            'vertical="top"/></xf></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
            "</cellStyles></styleSheet>",
        )
        # Feed bounded XML fragments to the compressor without building a sheet tree.
        with archive.open("xl/worksheets/sheet1.xml", "w") as sheet:
            sheet.write(
                (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    f'<worksheet xmlns="{ns}">'
                    f'<cols><col min="1" max="{len(headers)}" width="24" customWidth="1"/></cols>'
                    "<sheetData>"
                ).encode()
            )
            for batch in _batches(chain((headers,), rows)):
                sheet.write(_encode_xlsx_rows(batch))
            sheet.write(b"</sheetData></worksheet>")
    return output.getvalue()


def _check_size(size: int) -> None:
    if size > MAX_BYTES:
        raise HTTPException(413, _SIZE_ERROR)


try:
    from ._speedups import write_csv_rows as _write_csv_rows
except ImportError:
    _write_csv_rows = None


def _csv_python(rows: Iterable[_Row]) -> bytes:
    # Encode each row directly into the response buffer, including the BOM exactly once.
    output = io.BytesIO()
    with io.TextIOWrapper(output, encoding="utf-8-sig", newline="", write_through=True) as text:
        writer = csv.writer(text)
        for row in rows:
            escaped = []
            for value in row:
                # Match the native encoder even for a str subclass overriding indexing.
                if value is not None and type(value) is not str:
                    value = str.__str__(value)
                if value:
                    first = value[0]
                    if first in "\t\r\n=+-@" or (
                        first.isspace() and value.lstrip().startswith(("=", "+", "-", "@"))
                    ):
                        value = "'" + value
                escaped.append(value)
            writer.writerow(escaped)
            _check_size(output.tell())
        return output.getvalue()


def _csv(rows: Iterable[_Row]) -> bytes:
    if _write_csv_rows is None:
        return _csv_python(rows)
    output = io.BytesIO()
    iterator = iter(rows)
    while batch := list(islice(iterator, _BATCH_ROWS)):
        if not output.tell():
            _check_size(len(BOM_UTF8))
            output.write(BOM_UTF8)
        try:
            _write_csv_rows(batch, output.write, MAX_BYTES - output.tell())
        except BufferError as exc:
            raise HTTPException(413, _SIZE_ERROR) from exc
    return output.getvalue()


def download(slug: str, format: str, headers: list[str], rows: list[list[str | None]]) -> Response:
    """All values are text to preserve Decimal, UUID and large integer precision."""
    size = sum(
        len(value) if type(value) is str and value.isascii() else len(str.encode(value))
        for row in rows
        for value in row
        if value is not None
    )
    return _download(slug, format, headers, rows, size)


def _download(
    slug: str, format: str, headers: list[str], rows: list[list[str | None]], row_bytes: int
) -> Response:
    # The export view already counted row bytes while formatting and enforcing the limit.
    _check_size(row_bytes + sum(len(str.encode(name)) for name in headers))
    # Check before rendering; XLSX has a per-cell text limit of 32767 UTF-16 units.
    if format == "xlsx":
        # Each code point occupies at most two UTF-16 units. Like the native
        # encoder, measure the Unicode data even for custom formatter results.
        if any(
            v is not None and str.__len__(v) > 16_383 and len(str.encode(v, "utf-16-le")) > 65_534
            for row in chain((headers,), rows)
            for v in row
        ):
            raise HTTPException(413, "A cell exceeds the XLSX text limit. Choose CSV.")
        content = _xlsx(headers, rows)
        _check_size(len(content))
    elif format == "csv":
        content = _csv(chain((headers,), rows))
    return Response(
        content,
        media_type=FORMATS[format],
        headers={
            "Content-Disposition": f'attachment; filename="{slug}.{format}"',
        },
    )
