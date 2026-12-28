"""Read one bounded tabular file. Never evaluate spreadsheet formulas or follow links."""

import csv
import re
import zlib
from collections.abc import Iterator
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from struct import error as StructError
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from starlette.exceptions import HTTPException

_MAX_FILE = 768 * 1024
_MAX_TEXT = 384 * 1024
_MAX_CSV_CELL = 128 * 1024
_MAX_ARCHIVE = 8 * 1024 * 1024
_MAX_COLUMNS = 100
_MAX_ROWS = 10_000
_CELL = re.compile(r"([A-Z]+)([1-9][0-9]{0,6})")
_OFFICE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
)
Rows = Iterator[tuple[int, list[str]]]


def _limit(exceeded):
    if exceeded:
        raise HTTPException(413, "Spreadsheet too large.")


def _csv_rows(data: bytes) -> Rows:
    text = data.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError
    # Look only at the first header field, ignoring separators inside quoted names.
    separator = re.match(r'(?:"(?:[^"]|"")*"|[^",;\r\n]*)([,;])', text.lstrip("\r\n"))
    delimiter = separator[1] if separator else ","
    # Strict csv still permits stray quotes in unquoted cells. Visit only opening
    # quotes, including an unmatched final one. Doubled quotes start another span.
    for span in re.finditer(r'"[^"]*"?', text):
        pos = span.start()
        if pos and text[pos - 1] not in (delimiter, '"', "\r", "\n"):
            raise ValueError
    reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True)
    number = 1
    try:
        for cells in reader:
            yield number, cells
            number = reader.line_num + 1
    except csv.Error as exc:
        # Keep the process-wide csv.field_size_limit unchanged.
        _limit(str(exc).startswith("field larger than field limit"))
        raise ValueError from exc


class _SheetXML(ET.TreeBuilder):
    """Reject declarations in the XML parser itself, independent of byte encoding."""

    def __init__(self):
        super().__init__()
        self.nodes = 0
        self.depth = 0
        self.names = {}

    def doctype(self, name, pubid, system):
        raise ValueError

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        _limit(self.depth > 64 or self.nodes > 300_000)
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        element = super().end(tag)
        # Match local element names once instead of running namespace-wildcard
        # paths for every cell. Relationship attributes keep their namespaces.
        name = self.names.get(tag)
        if name is None:
            name = tag.rpartition("}")[2]
            if len(self.names) < 64:
                self.names[tag] = name
        element.tag = name
        return element


def _xml(archive: ZipFile, path: str, root: str) -> ET.Element:
    # Bound the inflater even when a corrupt directory understates a member's size.
    info = archive.getinfo(path)
    with archive.open(info) as member:
        raw = member.read(info.file_size + 1)
    if len(raw) != info.file_size:
        raise ValueError
    if raw.startswith((b"\xff\xfe", b"<\x00")):
        encoding = "utf-16le"
    elif raw.startswith((b"\xfe\xff", b"\x00<")):
        encoding = "utf-16be"
    else:
        encoding = "utf-8"
    text = raw.decode(encoding).removeprefix("\ufeff")
    del raw
    declaration = re.match(r"""<\?xml\s[^?]*\bencoding\s*=\s*['"]([^'"]+)['"]""", text)
    if declaration and declaration[1].lower() not in {
        encoding,
        encoding.removesuffix("le").removesuffix("be"),
    }:
        raise ValueError
    if "\x00" in text:
        raise ValueError
    element = ET.fromstring(text, parser=ET.XMLParser(target=_SheetXML()))
    if element.tag != root:
        raise ValueError
    return element


def _workbook(archive: ZipFile) -> tuple[str, str]:
    workbook = _xml(archive, "xl/workbook.xml", "workbook")
    first = workbook.find("sheets/sheet")
    if first is None:
        raise ValueError
    sheet_id = next(
        (first.get(f"{{{ns}}}id") for ns in _OFFICE if f"{{{ns}}}id" in first.attrib), None
    )
    if not sheet_id:
        raise ValueError
    links = _xml(archive, "xl/_rels/workbook.xml.rels", "Relationships")
    sheet = strings = None
    for link in links.findall("Relationship"):
        kind = link.get("Type")
        selected = link.get("Id") == sheet_id
        if not selected and kind not in {f"{ns}/sharedStrings" for ns in _OFFICE}:
            continue
        if link.get("TargetMode", "Internal") != "Internal":
            raise ValueError
        target = link.attrib["Target"]
        path = target[1:] if target.startswith("/") else "xl/" + target.removeprefix("./")
        if not path.startswith("xl/") or re.search(r"[:?#]|\.\.", path):
            raise ValueError
        if selected:
            if (
                sheet is not None
                or kind not in {f"{ns}/worksheet" for ns in _OFFICE}
                or not path.startswith("xl/worksheets/")
            ):
                raise ValueError
            sheet = path
        elif strings is None:
            strings = path
        else:
            raise ValueError
    if not sheet:
        raise ValueError
    return sheet, strings or "xl/sharedStrings.xml"


def _string(item: ET.Element) -> str:
    # Preserve whitespace and rich-text runs. Phonetic annotations are not cell text.
    plain = item.find("t")
    if plain is not None:
        return plain.text or ""
    return "".join(node.text or "" for node in item.iterfind("r/t"))


def _value(cell: ET.Element, strings: list[str]) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find("is")
        return _string(inline) if inline is not None else ""
    value = cell.findtext("v", "")
    if kind == "s":
        if not value.isdecimal():
            raise ValueError
        return strings[int(value)]
    if kind == "b":
        return {"1": "true", "0": "false", "true": "true", "false": "false"}[value]
    if kind not in {"str", "d", "n"}:
        raise ValueError
    return value


def _xlsx_rows(data: bytes) -> Rows:
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError
    with ZipFile(BytesIO(data)) as archive:
        members = archive.infolist()
        _limit(len(members) > 512 or sum(item.file_size for item in members) > _MAX_ARCHIVE)
        if len(set(archive.namelist())) != len(members) or any(
            item.flag_bits & 1
            or not item.filename
            or item.orig_filename != item.filename
            or (item.compress_type == ZIP_STORED and item.file_size != item.compress_size)
            or item.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
            or item.filename.startswith("/")
            or "\\" in item.filename
            or ".." in PurePosixPath(item.filename).parts
            for item in members
        ):
            raise ValueError
        sheet, shared = _workbook(archive)
        strings = []
        if shared in archive.namelist():
            strings = [_string(item) for item in _xml(archive, shared, "sst").iterfind("si")]
        worksheet = _xml(archive, sheet, "worksheet")
        if next(worksheet.iter("f"), None) is not None:
            raise ValueError
        table = worksheet.find("sheetData")
        if table is None:
            raise ValueError
        previous = 0
        for row in table.iterfind("row"):
            number = int(row.get("r", previous + 1))
            cells = []
            for cell in row:
                if cell.tag != "c":
                    continue
                coordinate = cell.get("r")
                if coordinate is not None:
                    address = _CELL.fullmatch(coordinate)
                    if not address:
                        raise ValueError
                    cell_row = int(address[2])
                    if not cells and row.get("r") is None:
                        number = cell_row
                    if number != cell_row:
                        raise ValueError
                    column = 0
                    for letter in address[1]:
                        column = 26 * column + ord(letter) - ord("A") + 1
                        _limit(column > _MAX_COLUMNS)
                    if column <= len(cells):
                        raise ValueError
                    if column > len(cells) + 1:
                        cells.extend([""] * (column - len(cells) - 1))
                _limit(len(cells) >= _MAX_COLUMNS)
                cells.append(_value(cell, strings))
            if not previous < number <= 1_048_576:
                raise ValueError
            previous = number
            yield number, cells


def read_sheet(filename: str, data: bytes) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """Return the first nonempty header and nonempty rows with source line numbers."""
    _limit(len(data) > _MAX_FILE)
    try:
        extension = filename.lower().rsplit(".", 1)
        if len(extension) != 2 or not extension[0] or "\x00" in filename:
            raise ValueError
        xlsx = extension[1] == "xlsx"
        source = {"csv": _csv_rows, "xlsx": _xlsx_rows}[extension[1]]
        header = []
        rows = []
        size = 0
        for number, cells in source(data):
            _limit(len(cells) > _MAX_COLUMNS)
            if not any(cells):
                continue
            for cell in cells:
                # csv.field_size_limit counts characters. Apply the UTF-8 byte
                # budget independently, without changing the host's CSV settings.
                cell_size = len(cell) if cell.isascii() else len(cell.encode("utf-8"))
                size += cell_size
                _limit(size > _MAX_TEXT or (not xlsx and cell_size > _MAX_CSV_CELL))
            if not header:
                header = cells
                continue
            _limit(len(rows) >= _MAX_ROWS)
            # Excel may omit empty cells at the end of a row. CSV has explicit separators.
            if xlsx and len(cells) < len(header):
                cells.extend([""] * (len(header) - len(cells)))
            rows.append((number, cells))
        if not header:
            raise ValueError
        return header, rows
    except (
        ValueError,
        LookupError,
        BadZipFile,
        ET.ParseError,
        EOFError,
        StructError,
        RuntimeError,
        zlib.error,
    ):
        raise HTTPException(422, "Invalid CSV or XLSX file.") from None
