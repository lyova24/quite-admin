"""Read one bounded tabular file. Never evaluate spreadsheet formulas or follow links."""

import codecs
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

_XML_CHUNK = 32 * 1024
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


class _SheetXML:
    """Parse metadata trees, but only one worksheet row or shared string at a time."""

    def __init__(self, root: str):
        self.root = root
        self.nodes = 0
        self.depth = 0
        self.names = {}
        self.found_table = self.in_table = False
        self.tree: ET.TreeBuilder | None = None
        self.ready: list[ET.Element] = []

    def doctype(self, name, pubid, system):
        raise ValueError

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        _limit(self.depth > 64 or self.nodes > 300_000)
        if self.tree is None:
            name = tag.rpartition("}")[2]
            if self.depth == 1 and name != self.root:
                raise ValueError
            # Only direct items in the first sheetData or the shared string table count.
            if self.root == "worksheet":
                if self.depth == 2 and name == "sheetData" and not self.found_table:
                    self.found_table = self.in_table = True
                if not self.in_table or self.depth != 3 or name != "row":
                    return
            elif self.root == "sst" and (self.depth != 2 or name != "si"):
                return
            self.tree = ET.TreeBuilder()
            self.item_depth = self.depth
        self.tree.start(tag, attrs)

    def data(self, text):
        if self.tree is not None:
            self.tree.data(text)

    def end(self, tag):
        # Match local element names once. Keep relationship attributes namespaced.
        name = self.names.get(tag)
        if name is None:
            name = tag.rpartition("}")[2]
            if len(self.names) < 64:
                self.names[tag] = name
        # Reject formulas anywhere in the worksheet, including after sheetData.
        if self.root == "worksheet" and name == "f":
            raise ValueError
        if self.tree is not None:
            element = self.tree.end(tag)
            element.tag = name
            if self.depth == self.item_depth:
                self.ready.append(self.tree.close())
                self.tree = None
        if self.depth == 2:
            self.in_table = False
        self.depth -= 1

    def close(self):
        if self.root == "worksheet" and not self.found_table:
            raise ValueError


def _xml_chunks(archive: ZipFile, path: str) -> Iterator[str]:
    # Bound the inflater even when a corrupt directory understates a member's size.
    info = archive.getinfo(path)
    with archive.open(info) as member:
        remaining = info.file_size
        raw = member.read(min(remaining + 1, _XML_CHUNK))
        if raw.startswith((b"\xff\xfe", b"<\x00")):
            encoding = "utf-16le"
        elif raw.startswith((b"\xfe\xff", b"\x00<")):
            encoding = "utf-16be"
        else:
            encoding = "utf-8"
        decoder = codecs.getincrementaldecoder(encoding)()
        prolog = []
        while raw:
            first = remaining == info.file_size
            remaining -= len(raw)
            if remaining < 0:
                raise ValueError
            text = decoder.decode(raw, final=remaining == 0)
            if "\x00" in text:
                raise ValueError
            if first:
                text = text.removeprefix("\ufeff")
            # The declaration, including its encoding, may span several reads.
            if prolog or (first and text.startswith("<?xml")):
                prolog.append(text)
            if prolog and (">" in text or not remaining):
                declaration = re.match(
                    r"""<\?xml\s[^?]*\bencoding\s*=\s*['"]([^'"]+)['"]""", "".join(prolog)
                )
                if declaration and declaration[1].lower() not in {
                    encoding,
                    encoding.removesuffix("le").removesuffix("be"),
                }:
                    raise ValueError
                prolog.clear()
            yield text
            raw = member.read(min(remaining + 1, _XML_CHUNK))
        if remaining:
            raise ValueError


def _xml(archive: ZipFile, path: str, root: str) -> Iterator[ET.Element]:
    target = _SheetXML(root)
    parser = ET.XMLParser(target=target)
    for chunk in _xml_chunks(archive, path):
        parser.feed(chunk)
        # Drain each batch before inflating more data, even for empty rows.
        yield from target.ready
        target.ready.clear()
    parser.close()
    yield from target.ready


def _workbook(archive: ZipFile) -> tuple[str, str]:
    (workbook,) = _xml(archive, "xl/workbook.xml", "workbook")
    first = workbook.find("sheets/sheet")
    if first is None:
        raise ValueError
    sheet_id = next(
        (first.get(f"{{{ns}}}id") for ns in _OFFICE if f"{{{ns}}}id" in first.attrib), None
    )
    if not sheet_id:
        raise ValueError
    (links,) = _xml(archive, "xl/_rels/workbook.xml.rels", "Relationships")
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
            strings = [_string(item) for item in _xml(archive, shared, "sst")]
        previous = 0
        for row in _xml(archive, sheet, "worksheet"):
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
