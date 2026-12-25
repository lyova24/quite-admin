// The standalone demo reads user-selected files locally. Match the Python
// import limits and retain exact cell strings, including large integer keys.
const MAX_FILE = 768 * 1024, MAX_ZIP = 8 * 1024 * 1024, MAX_TEXT = 384 * 1024;
const MAX_COLUMNS = 100, MAX_ROWS = 10_000, MAX_CSV_CELL = 128 * 1024;
const INVALID = "Invalid CSV or XLSX file.", LARGE = "Spreadsheet too large.";
const utf8 = new TextDecoder("utf-8", {fatal: true});
const encoder = new TextEncoder();
function check(ok) { if (!ok) throw new Error(INVALID); }
function limit(ok) { if (!ok) throw new Error(LARGE); }

export async function readSheet(file) {
  try {
    limit(file.size <= MAX_FILE);
    const dot = file.name.lastIndexOf(".");
    const suffix = file.name.slice(dot + 1).toLowerCase();
    check(dot > 0 && !file.name.includes("\0") && ["csv", "xlsx"].includes(suffix));
    const bytes = new Uint8Array(await file.arrayBuffer());
    limit(bytes.length <= MAX_FILE);
    const rows = [];
    let remaining = MAX_TEXT;
    function append(number, cells) {
      if (!cells.some(value => value !== "")) return;
      limit(rows.length <= MAX_ROWS && cells.length <= MAX_COLUMNS); // first row is the header
      for (const value of cells) {
        limit(value.length <= remaining);
        const size = encoder.encode(value).length;
        remaining -= size;
        limit(remaining >= 0 && (suffix !== "csv" || size <= MAX_CSV_CELL));
      }
      if (suffix === "xlsx" && rows.length) {
        while (cells.length < rows[0].cells.length) cells.push("");
      }
      rows.push({number, cells});
    }
    if (suffix === "csv") readCSV(utf8.decode(bytes), append);
    else await readXLSX(bytes, append);
    check(rows.length);
    return rows;
  } catch (error) {
    // Never surface parser diagnostics containing values from the user's file.
    throw new Error(error.message === LARGE ? LARGE : INVALID);
  }
}

function readCSV(text, append) {
  check(!text.includes("\0"));
  // The separator follows the first (possibly quoted) header name.
  const delimiter = /^[\r\n]*(?:"(?:[^"]|"")*"|[^",;\r\n]*)([,;])/.exec(text)?.[1] || ",";
  let index = 0, line = 1;
  function newline() {
    if (text[index++] === "\r" && text[index] === "\n") index++;
    line++;
  }
  while (index < text.length) {
    const number = line, cells = [];
    for (;;) {
      limit(cells.length < MAX_COLUMNS);
      if (text[index] === '"') {
        const start = ++index;
        for (;;) {
          check(index < text.length);
          if (text[index] === '"') {
            if (text[index + 1] !== '"') break;
            index += 2;
          } else if (text[index] === "\r" || text[index] === "\n") newline();
          else index++;
        }
        cells.push(text.slice(start, index++).replaceAll('""', '"'));
      } else {
        const start = index;
        while (index < text.length && ![delimiter, "\r", "\n"].includes(text[index])) {
          check(text[index] !== '"');
          index++;
        }
        cells.push(text.slice(start, index));
      }
      if (index >= text.length) break;
      if (text[index] === "\r" || text[index] === "\n") { newline(); break; }
      check(text[index++] === delimiter);
    }
    append(number, cells);
  }
}

const crcTable = Uint32Array.from({length: 256}, (_, value) => {
  for (let bit = 0; bit < 8; bit++) value = (value >>> 1) ^ ((value & 1) ? 0xedb88320 : 0);
  return value;
});
function checksum(bytes) {
  let crc = 0xffffffff;
  for (const byte of bytes) crc = crcTable[(crc ^ byte) & 255] ^ (crc >>> 8);
  return ~crc >>> 0;
}

// Feed the decompressor in small pieces and stop at the declared length even
// if a forged directory understates the real size. Never inflate unused parts.
async function inflate(bytes, size) {
  let position = 0;
  const stream = new ReadableStream({
    pull(controller) {
      if (position === bytes.length) return controller.close();
      const chunk = bytes.subarray(position, position + 4096);
      position += chunk.length;
      controller.enqueue(chunk);
    },
  });
  const reader = stream.pipeThrough(new DecompressionStream("deflate-raw")).getReader();
  const result = new Uint8Array(size);
  let length = 0;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    if (length + value.length > size) {
      await reader.cancel();
      throw new Error(LARGE);
    }
    result.set(value, length);
    length += value.length;
  }
  check(length === size);
  return result;
}

function archive(bytes) {
  const view = new DataView(bytes.buffer);
  const u16 = at => view.getUint16(at, true), u32 = at => view.getUint32(at, true);
  check(u32(0) === 0x04034b50);
  let end = bytes.length - 22;
  const earliest = Math.max(0, end - 65535);
  while (end >= earliest && (u32(end) !== 0x06054b50 || end + 22 + u16(end + 20) !== bytes.length)) end--;
  check(end >= earliest && u32(end + 4) === 0);
  const count = u16(end + 10), start = u32(end + 16);
  check(u16(end + 8) === count && start + u32(end + 12) === end);
  limit(count <= 512);
  const parts = new Map();
  let at = start, total = 0;
  for (let i = 0; i < count; i++) {
    check(at + 46 <= end && u32(at) === 0x02014b50 && u16(at + 34) === 0);
    const flags = u16(at + 8), method = u16(at + 10), crc = u32(at + 16);
    const compressed = u32(at + 20), size = u32(at + 24);
    const length = u16(at + 28), local = u32(at + 42);
    const name = utf8.decode(bytes.subarray(at + 46, at + 46 + length));
    check(name && !parts.has(name) && !name.includes("\0") && !(flags & 1));
    check(!name.startsWith("/") && !name.includes("\\") && !name.split("/").includes(".."));
    check(method === 8 || (method === 0 && compressed === size));
    total += size;
    limit(total <= MAX_ZIP);
    check(local + 30 <= start && u32(local) === 0x04034b50);
    check(u16(local + 6) === flags && u16(local + 8) === method);
    const nameEnd = local + 30 + u16(local + 26);
    const data = nameEnd + u16(local + 28);
    check(data + compressed <= start && utf8.decode(bytes.subarray(local + 30, nameEnd)) === name);
    parts.set(name, {method, size, crc, bytes: bytes.subarray(data, data + compressed)});
    at += 46 + length + u16(at + 30) + u16(at + 32);
  }
  check(at === end);
  return async function xml(name, root, optional = false) {
    const part = parts.get(name);
    if (!part && optional) return null;
    check(part);
    const content = part.method === 0 ? part.bytes : await inflate(part.bytes, part.size);
    check(checksum(content) === part.crc);
    return parseXML(content, root);
  };
}

function parseXML(bytes, root) {
  const head = bytes[0] * 256 + bytes[1];
  const encoding = head === 0xfffe || head === 0x3c00 ? "utf-16le"
    : head === 0xfeff || head === 0x003c ? "utf-16be" : "utf-8";
  const text = new TextDecoder(encoding, {fatal: true}).decode(bytes);
  const declared = text.match(/^<\?xml\s[^?]*\bencoding\s*=\s*['"]([^'"]+)['"]/i)?.[1]?.toLowerCase();
  check(!declared || declared === encoding || (declared === "utf-16" && encoding.startsWith("utf-16")));
  check(!/<!\s*(doctype|entity)|<\?xml-stylesheet|\0/i.test(text));
  // Bound allocation before DOMParser creates a tree of tiny elements.
  let nodes = 0;
  for (let at = text.indexOf("<"); at >= 0; at = text.indexOf("<", at + 1)) {
    if (!["/", "!", "?"].includes(text[at + 1])) limit(++nodes <= 300000);
  }
  const document = new DOMParser().parseFromString(text, "application/xml");
  check(!document.doctype && !document.getElementsByTagNameNS("*", "parsererror").length);
  check(document.documentElement.localName === root);
  const walker = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_ELEMENT);
  let depth = 1;
  for (;;) {
    if (walker.firstChild()) { limit(++depth <= 64); continue; }
    while (!walker.nextSibling()) {
      if (!walker.parentNode()) return document.documentElement;
      depth--;
    }
  }
}

function children(node, name) {
  return node ? Array.from(node.children).filter(item => item.localName === name) : [];
}
function child(node, name) { return children(node, name)[0]; }
function stringValue(node) {
  const plain = child(node, "t");
  if (plain) return plain.textContent;
  return children(node, "r").map(run => child(run, "t")?.textContent ?? "").join("");
}
function cellValue(cell, strings) {
  const raw = child(cell, "v")?.textContent ?? "";
  switch (cell.getAttribute("t") ?? "n") {
    case "inlineStr": return stringValue(child(cell, "is"));
    case "s":
      check(/^\d+$/.test(raw) && Number(raw) < strings.length);
      return strings[Number(raw)];
    case "b":
      check(["0", "1", "true", "false"].includes(raw));
      return raw === "1" || raw === "true" ? "true" : "false";
    case "str": case "n": case "d": return raw;
    default: throw new Error(INVALID);
  }
}

async function readXLSX(bytes, append) {
  const xml = archive(bytes);
  const workbook = await xml("xl/workbook.xml", "workbook");
  const sheet = child(child(workbook, "sheets"), "sheet");
  const namespaces = [
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "http://purl.oclc.org/ooxml/officeDocument/relationships",
  ];
  const id = namespaces.map(ns => sheet?.getAttributeNS(ns, "id")).find(Boolean);
  check(id);
  const links = await xml("xl/_rels/workbook.xml.rels", "Relationships");
  let sheetPath, sharedPath;
  for (const link of children(links, "Relationship")) {
    const kind = link.getAttribute("Type");
    const selected = link.getAttribute("Id") === id;
    if (!selected && !namespaces.some(ns => kind === ns + "/sharedStrings")) continue;
    check((link.getAttribute("TargetMode") ?? "Internal") === "Internal");
    const target = link.getAttribute("Target");
    check(target);
    const path = target.startsWith("/") ? target.slice(1) : "xl/" + target.replace(/^\.\//, "");
    check(path.startsWith("xl/") && !/[\\:#?]|\.\./.test(path));
    if (selected) {
      check(!sheetPath && path.startsWith("xl/worksheets/") && namespaces.some(ns => kind === ns + "/worksheet"));
      sheetPath = path;
    } else {
      check(!sharedPath);
      sharedPath = path;
    }
  }
  check(sheetPath);
  const shared = await xml(sharedPath || "xl/sharedStrings.xml", "sst", true);
  const strings = children(shared, "si").map(stringValue);
  const worksheet = await xml(sheetPath, "worksheet");
  check(!worksheet.getElementsByTagNameNS("*", "f").length);
  let previous = 0;
  for (const row of children(child(worksheet, "sheetData"), "row")) {
    const explicit = row.getAttribute("r");
    check(explicit === null || /^\d+$/.test(explicit));
    let number = Number(explicit ?? previous + 1);
    const cells = [];
    for (const cell of children(row, "c")) {
      if (cell.hasAttribute("r")) {
        const ref = /^([A-Z]+)([1-9]\d{0,6})$/.exec(cell.getAttribute("r"));
        check(ref);
        if (!cells.length && explicit === null) number = Number(ref[2]);
        check(Number(ref[2]) === number);
        let column = 0;
        for (const letter of ref[1]) {
          column = column * 26 + letter.charCodeAt(0) - 64;
          limit(column <= MAX_COLUMNS);
        }
        check(column > cells.length);
        while (cells.length + 1 < column) cells.push("");
      }
      limit(cells.length < MAX_COLUMNS);
      cells.push(cellValue(cell, strings));
    }
    check(number > previous && number <= 1048576);
    previous = number;
    append(number, cells);
  }
}
