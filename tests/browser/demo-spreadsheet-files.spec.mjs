import {execFileSync} from 'node:child_process';
import {test, expect} from '@playwright/test';

const invalid = 'Invalid CSV or XLSX file.', large = 'Spreadsheet too large.';
test.beforeEach(async ({page}) => {
  await page.goto('http://127.0.0.1:8128/');
});

test('CSV preserves text, physical row numbers and quotes, and limits UTF-8 bytes', async ({page}) => {
  const values = await page.evaluate(async () => {
    const {readSheet} = await import('/spreadsheets.mjs');
    const parse = (data, name = 'data.csv') =>
      readSheet(new File([data], name)).catch(error => error.message);
    return Promise.all([
      parse('\uFEFFid;name\r\n1;"a;""b""\r\nc"\r\n\r\n2; spaced ', 'UPPER.CSV'),
      parse('id,price\r\n1,1.20\r\n'),
      parse('id,price\n1,"unfinished'),
      parse('id,price\n1,2', 'file.csv.txt'),
      parse(new Uint8Array([0xff, 0x00])),
      parse('a,'.repeat(100) + 'b\n'),
      parse(new Uint8Array(768 * 1024 + 1)),
    ]);
  });
  expect(values).toEqual([
    [{number:1, cells:['id', 'name']}, {number:2, cells:['1', 'a;"b"\r\nc']}, {number:5, cells:['2', ' spaced ']}],
    [{number:1, cells:['id', 'price']}, {number:2, cells:['1', '1.20']}],
    invalid, invalid, invalid, large, large,
  ]);
});

test('CSV accepts the exact row, total text and single cell limits, and rejects one extra', async ({page}) => {
  const values = await page.evaluate(async () => {
    const {readSheet} = await import('/spreadsheets.mjs');
    const count = data => readSheet(new File([data], 'items.csv'))
      .then(rows => rows.length - 1, error => error.message);
    const header = 'id,note\n';
    const rows = header + '1,a\n'.repeat(10_000);
    const cell = header + '1,' + 'я'.repeat(64 * 1024);
    // Twelve rows of 32 KiB of UTF-8 text, reserving six bytes for the header.
    const note = 'я'.repeat(16_383) + 'x';
    const total = header + ('1,' + note + '\n').repeat(11) + '1,' + note.slice(3);
    return Promise.all([
      count(rows), count(rows + '1,a\n'),
      count(cell), count(cell + 'x'),
      count(total), count(total + 'x'),
    ]);
  });
  expect(values).toEqual([10_000, large, 1, large, 12, large]);
});

test('XLSX uses the first linked sheet, handles sparse rows and rejects unsafe input', async ({page}) => {
  const files = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c', `
import base64, json, struct, zipfile
from tests.test_spreadsheets import workbook

cells = (
    '<row><c r="A7"><v>1234567890123456789</v></c><c r="C7" t="b"><v>1</v></c></row>'
    '<row><c><v>12</v></c><c t="s"><v>3</v></c></row>'
)
# A corrupt directory can understate the size of a DEFLATED worksheet.
forged = bytearray(workbook(cells))
entry = forged.rindex(b"xl/worksheets/sheet2.xml") - 46
struct.pack_into("<I", forged, entry + 24, 2)
prolog = '<?xml version="1.0" encoding="UTF-16"?>'
files = [
    workbook(cells, encoding="utf-16", declaration=prolog),
    workbook(cells, target="/xl/worksheets/sheet2.xml", compression=zipfile.ZIP_STORED),
    workbook("<row><c><f>1+2</f><v>3</v></c></row>"), workbook('<row><c t="e"><v>#REF!</v></c></row>'),
    workbook(cells, mode="External", target="https://example.invalid/x"),
    workbook(cells, encoding="utf-16-be", declaration=prolog + '<!DOCTYPE worksheet [<!ENTITY x "x">]>'),
    workbook(cells, extra={"unused": b" " * (8 * 1024 * 1024)}), forged,
    workbook("<c>" * 66 + "</c>" * 66),
]
print(json.dumps([base64.b64encode(data).decode() for data in files]))
`]));
  const values = await page.evaluate(async sources => {
    const {readSheet} = await import('/spreadsheets.mjs');
    return Promise.all(sources.map(source => {
      const file = new File([Uint8Array.from(atob(source), c => c.charCodeAt(0))], 'data.xlsx');
      return readSheet(file).catch(error => error.message);
    }));
  }, files);
  const rows = [
    {number:2, cells:['id', 'note', 'active']},
    {number:7, cells:['1234567890123456789', '', 'true']},
    {number:8, cells:['12', 'Café & чай', '']},
  ];
  expect(values).toEqual([rows, rows, invalid, invalid, invalid, invalid, large, large, large]);
});
