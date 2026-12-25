import {test, expect} from '@playwright/test';
import {execFileSync} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {readFile} from 'node:fs/promises';

const base = '/fast/models/entries/';

async function template(page, format) {
  const pending = page.waitForEvent('download');
  await page.getByRole('link', {name:format + ' template'}).click();
  const file = await pending;
  expect(file.suggestedFilename()).toBe('entries-template.' + format.toLowerCase());
  return readFile(await file.path());
}

function fillWorkbook(template, id) {
  return execFileSync('uv', ['run', '--no-sync', 'python', '-c', `
import io, sys, zipfile
from xml.etree import ElementTree as ET
from quite_admin import exports

with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as archive:
    sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
rows = sheet.findall(".//{*}row")
assert len(rows) == 1
headers = [cell.text for cell in rows[0].findall(".//{*}t")]
assert headers == ["entries.id", "entries.count"]
sys.stdout.buffer.write(exports.download("entries", "xlsx", headers, [[sys.argv[1], "7"]]).body)
`, id], {input:template});
}

async function previewFile(page, file, {overwrite = false} = {}) {
  const form = page.locator('.import-form');
  for (const name of [
    'Allow creating new records',
    'Allow updating existing records',
    'Allow empty cells to clear fields',
  ]) {
    const flag = form.getByRole('checkbox', {name, exact:true});
    await expect(flag).toBeVisible();
    await expect(flag).not.toBeChecked();
  }
  if (overwrite) await form.getByRole('checkbox', {name:'Allow updating existing records'}).check();
  await form.getByLabel('CSV or XLSX file').setInputFiles(file);
  await form.getByRole('button', {name:'Preview changes'}).click();
  const preview = page.getByRole('table', {name:'Preview changes'});
  await expect(preview).toBeVisible();
  return preview;
}

async function applyFile(page, file, before, after, javaScriptEnabled) {
  const preview = await previewFile(page, file, {overwrite:true});
  await expect(preview).toContainText('Before ' + before);
  await expect(preview).toContainText('After ' + after);
  await expect(preview).toContainText('Ready to update');
  const summary = page.getByRole('status');
  await expect(summary).toContainText('Ready: 1');
  await expect(summary).toContainText('To create: 0');
  await expect(summary).toContainText('To update: 1');
  await page.getByRole('button', {name:'Apply changes (1)'}).click();
  await expect(page.getByRole('heading', {name:'Background job', exact:true})).toBeVisible();
  await expect(page.locator('.job-panel h2')).toContainText('Data import');
  const results = page.getByRole('link', {name:'Import results', exact:true});
  if (!javaScriptEnabled) {
    await expect.poll(async () => {
      await page.getByRole('link', {name:'Refresh', exact:true}).click();
      return results.isVisible();
    }, {timeout:10000}).toBe(true);
  }
  await expect(results).toBeVisible({timeout:10000});
  await expect(page.locator('.job-target')).toContainText('Completed');
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '1');
  await expect(page.locator('.job-stats dd')).toHaveText(['1', '0', '0']);
  await results.click();
  await expect(page.getByRole('heading', {name:'Import results'})).toBeVisible();
  await expect(summary).toContainText('Succeeded: 1');
  await expect(page.getByRole('table', {name:'Import results'})).toContainText('Updated');
  await page.getByRole('link', {name:'Back to records'}).click();
  await expect(page.locator('[data-list-field=count] [data-cell-value]')).toHaveText(after);
}

for (const javaScriptEnabled of [true, false]) {
  test.describe(javaScriptEnabled ? 'with JavaScript' : 'without JavaScript', () => {
    test.use({javaScriptEnabled});
    test('CSV and XLSX import templates require explicit permission to update existing records', async ({page}) => {
      await page.goto('/fast/login');
      await page.getByLabel('Username').fill('admin');
      await page.getByLabel('Password', {exact:true}).fill('browser-test-password');
      await page.getByRole('button', {name:'Sign in', exact:true}).click();
      await expect(page).toHaveURL('/fast/');
      const name = randomUUID();
      const csrf = await page.locator('[name=__csrf]').first().inputValue();
      const response = await page.request.post(base + 'new', {
        form:{__csrf:csrf, name, count:'7'}
      });
      expect(response.ok()).toBeTruthy();
      const listing = base + '?q=' + name;
      await page.goto(listing);
      const id = (await page.locator('[data-list-field=id] .record-id').innerText()).trim();

      await page.getByRole('link', {name:'Import data'}).click();
      await expect(page.locator('.import-form textarea')).toHaveCount(0);
      const csv = await template(page, 'CSV');
      expect(csv.toString('utf8').trim()).toBe('entries.id,entries.count');
      const workbook = await template(page, 'XLSX');
      const changes = {
        name:'entries.csv', mimeType:'text/csv',
        buffer:Buffer.concat([csv, Buffer.from(id + ',29\r\n')])
      };

      const skipped = await previewFile(page, changes);
      await expect(skipped).toContainText('Existing record skipped');
      await expect(page.getByRole('status')).toContainText('Skipped: 1');
      await expect(page.getByRole('button', {name:/Apply changes/})).toHaveCount(0);
      const chooseAnother = page.getByRole('link', {name:'Choose another file'});
      await chooseAnother.click();

      // Discard a preview with updates enabled. The next upload must require a fresh opt-in.
      await previewFile(page, changes, {overwrite:true});
      await expect(page.getByRole('button', {name:'Apply changes (1)'})).toBeVisible();
      await chooseAnother.click();
      await applyFile(page, changes, '7', '29', javaScriptEnabled);
      await expect(page).toHaveURL(listing);

      await page.getByRole('link', {name:'Import data'}).click();
      await applyFile(page, {
        name:'entries.xlsx', mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        buffer:fillWorkbook(workbook, id)
      }, '29', '7', javaScriptEnabled);
      await expect(page).toHaveURL(listing);
    });
  });
}
