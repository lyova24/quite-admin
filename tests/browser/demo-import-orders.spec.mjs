import {execFileSync} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import {test, expect} from '@playwright/test';

test.use({baseURL:'http://127.0.0.1:8128'});
const header = 'orders.id,orders.status,orders.total,orders.customer_id,customers.id,customers.name,customers.email';

test.beforeEach(async ({page}) => {
  await page.goto('/?lang=en#/models/orders/');
  await page.getByLabel('Username',{exact:true}).fill('admin');
  await page.getByLabel('Password',{exact:true}).fill('admin');
  await page.getByRole('button',{name:'Sign in'}).click();
  const consent = page.locator('[data-tour-consent]');
  await page.getByRole('link',{name:'Import data'}).waitFor();
  if (await consent.isVisible()) await consent.getByRole('button',{name:'Not now'}).click();
  await page.getByRole('link',{name:'Import data'}).click();
  await expect(page.locator('.import-permissions input')).toHaveCount(4);
  await expect(page.locator('.import-permissions input:checked')).toHaveCount(0);
});

async function template(page, format) {
  const downloaded = page.waitForEvent('download');
  await page.getByRole('link',{name:format.toUpperCase() + ' template'}).click();
  const file = await downloaded;
  expect(file.suggestedFilename()).toBe('orders-template.' + format);
  return readFile(await file.path());
}

async function preview(page, text, flags = []) {
  for (const flag of flags) await page.locator('[name=' + flag + ']').check();
  await page.getByLabel('CSV or XLSX file').setInputFiles({
    name:'orders.csv', mimeType:'text/csv', buffer:Buffer.from(text),
  });
  await page.getByRole('button',{name:'Preview changes'}).click();
}

async function runImport(page, count) {
  await page.getByRole('button', {name:`Apply changes (${count})`, exact:true}).click();
  await expect(page).toHaveURL(/#\/jobs\/orders\/[^/]+$/);
  await expect(page.getByRole('heading', {name:'Background job', exact:true})).toBeVisible();
  await expect(page.locator('.job-panel h2')).toContainText('Data import');
  await expect(page.locator('.job-target')).toContainText('Completed', {timeout:10000});
  await expect(page.locator('.job-stats dd')).toHaveText([String(count),'0','0']);
  await page.getByRole('link', {name:'Import results'}).click();
  await expect(page.getByRole('heading', {name:'Import results'})).toBeVisible();
}

test('demo CSV links orders to existing customers and creates a shared customer just once', async ({page}) => {
  const csv = (await template(page, 'csv')).toString('utf8');
  expect(csv).toBe('\uFEFF' + header + '\r\n');
  await preview(page, csv + [
    ',import-new,11.50,,,Taylor Example,import@example.com',
    ',import-second,12.25,,,Taylor Example,import@example.com',
    ',import-linked,15.75,2,,,',
    ',import-direct,17.00,,2,,',
    ',import-both,10.00,2,02,,',
    '1,reconciled,99.50,,,,',
    '2,invalid,100,2,,,',
    ',overlap,9.00,2,3,,',
    ',missing,6,,,,',
    ',unknown,6,,9001,,',
    ',id-and-values,7,1,,Included,mail@example.com',
  ].join('\r\n'), ['create','create_related','overwrite']);
  const summary = page.locator('.import-summary');
  await expect(summary).toContainText('To create: 5');
  await expect(summary).toContainText('Related records to create: 1');
  await expect(summary).toContainText('To update: 1');
  await expect(summary).toContainText('Failed: 5');
  await expect(page.locator('.import-results')).toContainText('Cannot change links to existing records.');
  await expect(page.locator('.import-results')).toContainText('Invalid related record.');
  await expect(page.locator('.import-results')).toContainText('A related record is required.');
  await expect(page.locator('.import-results')).toContainText('customers.email');
  await runImport(page, 6);
  await expect(summary).toContainText('Succeeded: 6');
  await expect(summary).toContainText('Related records created: 1');
  await expect(summary).toContainText('Failed: 0');
  await page.goto('/?lang=en#/models/orders/?q=import-');
  await expect(page.locator('[data-list-field=customer_id]')).toHaveText([
    'Taylor Example', 'Taylor Example', 'Jamie Park', 'Jamie Park', 'Jamie Park',
  ]);
  await page.goto('/?lang=en#/models/customers/?q=import%40example.com');
  await expect(page.locator('tr.record-row')).toHaveCount(1);
  await page.goto('/?lang=en#/models/orders/?q=reconciled');
  await expect(page.locator('[data-list-field=total] [data-cell-value]')).toHaveText('99.50');
  await expect(page.locator('[data-list-field=customer_id]')).toHaveText('Alex Morgan');

  // Orders offers imports even though all-matching bulk actions are disabled.
  await page.getByRole('link', {name:'Background jobs'}).click();
  await page.locator('.job-history').getByRole('link', {name:/Data import/}).click();
  await page.getByRole('link', {name:'Import results'}).click();
  await expect(summary).toContainText('Succeeded: 6');
  await expect(summary).toContainText('Related records created: 1');
});

test('demo order imports require explicit creation and overwrite flags', async ({page}) => {
  const csv = header + '\n1,edited,14,,,,\n,new,12,,,Alex Example,alex-import@example.com';
  await preview(page, csv);
  await expect(page.locator('.import-summary')).toContainText('Skipped: 2');
  await expect(page.locator('#demo-import-apply')).toHaveCount(0);
  await page.getByRole('button',{name:'Choose another file'}).click();
  await preview(page, csv, ['create_related']);
  await expect(page.locator('#import-error')).toHaveText('Allow creating new records first.');
  await page.locator('[name=create_related]').uncheck();
  await preview(page, csv, ['create']);
  await expect(page.locator('.import-results')).toContainText('Allow creating related records first.');
  await expect(page.locator('#demo-import-apply')).toHaveCount(0);
  await page.getByRole('button',{name:'Choose another file'}).click();
  await preview(page, 'orders.id,orders.status,orders.total\n1,,17.99', ['overwrite']);
  await expect(page.locator('.import-diff')).toHaveCount(1);
  await expect(page.locator('.import-diff')).toContainText('orders.total');
  await page.getByRole('button',{name:'Choose another file'}).click();
  await preview(page, 'orders.id,orders.status,orders.total\n1,,17.99', ['overwrite','clear_empty']);
  await expect(page.locator('.import-diff')).toHaveCount(2);
  await expect(page.locator('.import-results')).toContainText('Empty string');
});

test('demo XLSX accepts a sparse order and resolves its related ID', async ({page}) => {
  const workbook = await template(page, 'xlsx');
  const buffer = execFileSync('uv', ['run','--no-sync','python','-c', [
    'import io, sys, zipfile',
    'from xml.etree import ElementTree as ET',
    'output = io.BytesIO()',
    'with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as source, zipfile.ZipFile(output, "w") as target:',
    '    for entry in source.infolist():',
    '        content = source.read(entry)',
    '        if entry.filename == "xl/worksheets/sheet1.xml":',
    '            assert [v.text for v in ET.fromstring(content).findall(".//{*}t")] == sys.argv[1].split(",")',
    '            row = b\'<row r="2"><c r="B2" t="inlineStr"><is><t>xlsx-test</t></is></c><c r="C2"><v>9.75</v></c><c r="E2"><v>3</v></c></row>\'',
    '            content = content.replace(b"</sheetData>", row + b"</sheetData>")',
    '        target.writestr(entry, content)',
    'sys.stdout.buffer.write(output.getvalue())',
  ].join('\n'), header], {input:workbook});
  await page.getByLabel('CSV or XLSX file').setInputFiles({
    name:'orders.xlsx', mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', buffer,
  });
  await page.locator('[name=create]').check();
  await page.getByRole('button',{name:'Preview changes'}).click();
  await runImport(page, 1);
  await expect(page.locator('.import-summary')).toHaveText('Succeeded: 1 Failed: 0');
  await page.goto('/?lang=en#/models/orders/?q=xlsx-test');
  await expect(page.locator('[data-list-field=total] [data-cell-value]')).toHaveText('9.75');
  await expect(page.locator('[data-list-field=customer_id]')).toHaveText('Sam Rivera');
});
