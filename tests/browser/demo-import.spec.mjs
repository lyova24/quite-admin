import {execFileSync} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import {test, expect} from '@playwright/test';
test.use({baseURL:'http://127.0.0.1:8128'});

async function login(page) {
  await page.goto('/?lang=en#/models/products/?q=Everyday');
  await page.getByLabel('Username', {exact:true}).fill('admin');
  await page.getByLabel('Password', {exact:true}).fill('admin');
  await page.getByRole('button', {name:'Sign in'}).click();
  const consent = page.locator('[data-tour-consent]');
  await page.getByRole('link', {name:'Import data'}).waitFor();
  if (await consent.isVisible()) await consent.getByRole('button', {name:'Not now'}).click();
}

async function downloadTemplate(page, format) {
  const pending = page.waitForEvent('download');
  await page.getByRole('link', {name:format.toUpperCase() + ' template', exact:true}).click();
  const file = await pending;
  expect(file.suggestedFilename()).toBe('products-template.' + format);
  return readFile(await file.path());
}

const csvFile = text => ({name:'changes.csv', mimeType:'text/csv', buffer:Buffer.from(text)});

async function runImport(page, count) {
  await page.getByRole('button', {name:`Apply changes (${count})`, exact:true}).click();
  await expect(page).toHaveURL(/#\/jobs\/products\/[^/]+$/);
  await expect(page.getByRole('heading', {name:'Background job', exact:true})).toBeVisible();
  await expect(page.locator('.job-panel h2')).toContainText('Data import');
  await expect(page.locator('.job-target')).toContainText('Completed', {timeout:10000});
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', String(count));
  await page.getByRole('link', {name:'Import results'}).click();
  await expect(page.getByRole('heading', {name:'Import results'})).toBeVisible();
}

test('demo downloads a blank CSV, checks revisions on import and keeps the original query', async ({page, context}) => {
  await login(page);
  await page.getByRole('link', {name:'Import data'}).click();
  await expect(page.locator('.import-form textarea')).toHaveCount(0);
  const data = page.getByLabel('CSV or XLSX file');
  const template = (await downloadTemplate(page, 'csv')).toString('utf8');
  expect(template).toBe('\uFEFFproducts.id,products.name,products.category,products.price,products.stock,products.active\r\n');
  await data.setInputFiles(csvFile('id,price\n1,30'));
  await page.getByRole('button', {name:'Preview changes'}).click();
  await expect(page.getByRole('alert')).toContainText('Check the header');
  await data.setInputFiles(csvFile(template + '1,,,19.75,124,true\r\n2,,,42,38,true\r\n3,,,-1,86,true\r\n4,,,39.50,52,true'));
  await page.getByLabel('Allow updating existing records').check();
  await page.getByRole('button', {name:'Preview changes'}).click();
  const summary = page.getByRole('status');
  await expect(summary).toHaveText('Ready: 2 To create: 0 To update: 2 Skipped: 0 Unchanged: 1 Failed: 1');
  await expect(page.locator('.import-diff').first()).toContainText('18.00');
  await expect(page.locator('.import-diff').first()).toContainText('19.75');
  const other = await context.newPage();
  await login(other);
  await other.locator('.record-row-link').first().click();
  await expect(other.locator('#field-price')).toHaveValue('18.00');
  const revision = await other.locator('[name=__revision]').inputValue();
  await other.locator('#field-price').fill('21.50');
  await other.getByRole('button', {name:'Save changes'}).click();
  await expect(other.locator('[name=__revision]')).not.toHaveValue(revision);
  await page.bringToFront();
  await runImport(page, 2);
  await expect(summary).toHaveText('Succeeded: 1 Failed: 1');
  await expect(page.locator('.import-results')).toContainText('Record changed since preview');
  await page.getByRole('link', {name:'Back to records'}).click();
  await expect(page).toHaveURL(/#\/models\/products\/\?q=Everyday$/);
  await expect(page.locator('[data-list-field=price]')).toContainText('21.50');
  await page.goto('/#/models/products/?q=Desk');
  await expect(page.locator('[data-list-field=price]')).toContainText('39.50');
  await page.goto('/#/history?collection=products');
  await expect(page.locator('.activity-journal')).toContainText('39.50');
});

test('demo localizes spreadsheet controls and allows cancellation without writing', async ({page}) => {
  await login(page);
  await page.setViewportSize({width:360,height:800});
  await page.goto('/?lang=ru#/models/products/');
  await page.getByRole('link', {name:'Загрузить данные'}).click();
  await expect(page.getByRole('link', {name:'Шаблон CSV'})).toBeVisible();
  await expect(page.getByRole('link', {name:'Шаблон XLSX'})).toBeVisible();
  const data = page.getByLabel('Файл CSV или XLSX');
  await data.setInputFiles(csvFile('products.id,products.stock'));
  await page.getByRole('button', {name:'Предпросмотр'}).click();
  await expect(page.getByRole('alert')).toHaveText('Загрузите от 1 до 10 000 строк данных.');
  await expect(data).toHaveAttribute('aria-invalid', 'true');
  await page.getByLabel('Разрешить обновление существующих записей').check();
  await data.setInputFiles(csvFile('products.id,products.stock\n1,210\n2,-1'));
  await page.getByRole('button', {name:'Предпросмотр'}).click();
  await expect(page.locator('.import-results')).toContainText('Некорректные значения полей products.stock');
  expect(await page.locator('.import-results').evaluate(panel => panel.scrollWidth <= panel.clientWidth)).toBe(true);
  await expect(page.getByRole('button', {name:'Применить изменения (1)'})).toBeVisible();
  await page.getByRole('button', {name:'Выбрать другой файл'}).click();
  await expect(page.locator('#import-file')).toHaveValue('');
  await page.locator('[data-import-back]').click();
  await expect(page.locator('[data-list-field=stock]').first()).toContainText('124');
});

test('demo downloads an XLSX header without records and imports the completed workbook', async ({page}) => {
  await login(page);
  await page.getByRole('link', {name:'Import data'}).click();
  const template = await downloadTemplate(page, 'xlsx');
  // Check the generated template independently of the browser reader, then fill the first row.
  const buffer = execFileSync('uv', ['run', '--no-sync', 'python', '-c', `
import io, sys, zipfile
from xml.etree import ElementTree as ET

output = io.BytesIO()
with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as source, zipfile.ZipFile(output, "w") as target:
    for entry in source.infolist():
        content = source.read(entry)
        if entry.filename == "xl/worksheets/sheet1.xml":
            rows = ET.fromstring(content).findall(".//{*}row")
            assert len(rows) == 1
            assert [v.text for v in rows[0].findall(".//{*}t")] == ["products.id", "products.name", "products.category", "products.price", "products.stock", "products.active"]
            row = b'<row><c><v>1</v></c><c/><c/><c><v>20.50</v></c><c><v>125</v></c><c t="b"><v>0</v></c></row>'
            content = content.replace(b"</sheetData>", row + b"</sheetData>")
        target.writestr(entry, content)
sys.stdout.buffer.write(output.getvalue())
  `], {input:template});
  await page.getByLabel('Allow updating existing records').check();
  await page.getByLabel('CSV or XLSX file').setInputFiles({
    name:'products.xlsx', mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', buffer,
  });
  await page.getByRole('button', {name:'Preview changes'}).click();
  await expect(page.locator('.import-diff')).toHaveCount(3);
  await runImport(page, 1);
  await expect(page.getByRole('status')).toHaveText('Succeeded: 1 Failed: 0');
  await page.getByRole('link', {name:'Back to records'}).click();
  await expect(page.locator('[data-list-field=price]')).toContainText('20.50');
  await expect(page.locator('[data-list-field=stock]')).toContainText('125');
  await expect(page.getByRole('switch')).not.toBeChecked();
});

test('spreadsheet creation is opt-in and does not change existing products', async ({page}) => {
  await login(page);
  await page.getByRole('link', {name:'Import data'}).click();
  const file = csvFile('products.id,products.name,products.category,products.price\n1,Overwritten,Other,5\n,Travel mug,Kitchen,15.50');
  const input = page.getByLabel('CSV or XLSX file');
  const preview = page.getByRole('button', {name:'Preview changes'});
  await expect(page.locator('.import-form input[type=checkbox]')).toHaveCount(3);
  await expect(page.locator('.import-form :checked')).toHaveCount(0);
  await input.setInputFiles(file);
  await preview.click();
  const results = page.locator('.import-results');
  await expect(results).toContainText('Existing record skipped');
  await expect(results).toContainText('New record skipped');
  await expect(page.getByRole('status')).toContainText('Skipped: 2');
  await expect(page.locator('#demo-import-apply')).toHaveCount(0);
  await page.getByRole('button', {name:'Choose another file'}).click();
  await input.setInputFiles(file);
  await page.getByLabel('Allow creating new records').check();
  await preview.click();
  await expect(page.getByRole('status')).toContainText('To create: 1');
  await expect(results).toContainText('Ready to create');
  await expect(page.locator('#demo-import-apply input[type=checkbox]')).toHaveCount(0);
  await runImport(page, 1);
  await expect(results).toContainText('Created');
  await page.getByRole('link', {name:'Back to records'}).click();
  await expect(page.locator('[data-list-field=name]')).toContainText('Everyday notebook');
  await page.goto('/#/models/products/?q=Travel');
  await page.reload();
  await expect(page.locator('[data-list-field=name]')).toHaveCount(1);
  await expect(page.locator('[data-list-field=name]')).toContainText('Travel mug');
  await expect(page.locator('[data-list-field=stock]')).toContainText('0');
  await expect(page.getByRole('switch')).toBeChecked();
});

test('clearing a field requires both update and clear permissions', async ({page}) => {
  await login(page);
  await page.getByRole('link', {name:'Import data'}).click();
  await page.getByLabel('CSV or XLSX file').setInputFiles(csvFile('products.id,products.category\n1,'));
  await page.getByLabel('Allow empty cells to clear fields').check();
  const preview = page.getByRole('button', {name:'Preview changes'});
  await preview.click();
  await expect(page.getByRole('alert')).toHaveText('Allow updates before clearing fields.');
  await page.getByLabel('Allow updating existing records').check();
  await preview.click();
  await expect(page.locator('.import-diff')).toContainText('Empty string');
  await expect(page.locator('.import-results')).toContainText('Ready to update');
  await runImport(page, 1);
  await expect(page.locator('.import-results')).toContainText('Updated');
  await page.getByRole('link', {name:'Back to records'}).click();
  await page.locator('.record-row-link').first().click();
  await expect(page.locator('#field-category')).toHaveValue('');
});

test('a large import resumes after a reload and keeps its complete report', async ({page}) => {
  test.setTimeout(45000);
  await login(page);
  await page.getByRole('link', {name:'Import data'}).click();
  await page.getByLabel('Allow creating new records').check();
  const lines = Array.from({length:1000}, (_, i) => `,Batch item ${i},Stationery,12.50`);
  const file = csvFile(['products.id,products.name,products.category,products.price', ...lines].join('\r\n'));
  await page.getByLabel('CSV or XLSX file').setInputFiles(file);
  await page.getByRole('button', {name:'Preview changes'}).click();
  await expect(page.locator('#import-count')).toHaveText('Rows 1–25 of 1000');
  await page.getByRole('button', {name:'Apply changes (1000)'}).click();
  await expect(page.getByRole('heading', {name:'Background job', exact:true})).toBeVisible();
  const bar = page.getByRole('progressbar');
  const status = page.locator('.job-target');
  await expect(bar).toHaveAttribute('max', '1000');
  await expect(bar).toHaveAttribute('value', /^[1-9]\d*$/);
  await page.getByRole('button', {name:'Pause', exact:true}).click();
  await expect(status).toContainText('Paused');
  await expect(page.getByRole('link', {name:'Import results'})).toHaveCount(0);
  const saved = await bar.getAttribute('value');
  expect(Number(saved)).toBeGreaterThan(0);
  expect(Number(saved)).toBeLessThan(1000);
  await page.reload();
  await expect(status).toContainText('Paused');
  await expect(bar).toHaveAttribute('value', saved);
  await page.getByRole('button', {name:'Resume', exact:true}).click();
  await expect(status).toContainText('Completed', {timeout:25000});
  await expect(page.locator('.job-stats dd')).toHaveText(['1000','0','0']);
  await page.getByRole('link', {name:'Import results'}).click();
  await expect(page.locator('.import-summary')).toContainText('Succeeded: 1000');
  await expect(page.locator('#import-count')).toHaveText('Rows 1–25 of 1000');
  await page.locator('#import-page').fill('40');
  await page.locator('#import-page').press('Enter');
  await expect(page.locator('#import-count')).toHaveText('Rows 976–1000 of 1000');
  await expect(page.locator('.import-results tbody tr').last()).toContainText('Created');
  await page.goto('/?lang=en#/models/products/?q=Batch%20item%20999');
  await expect(page.locator('[data-list-field=name]')).toContainText('Batch item 999');
});
