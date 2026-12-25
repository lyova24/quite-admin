import {test, expect} from '@playwright/test';

async function preview(page, header, rows) {
  const form = page.locator('.import-form');
  await form.locator('[name=create]').check();
  await form.locator('[name=overwrite]').check();
  await form.getByLabel('CSV or XLSX file').setInputFiles({
    name:'changes.csv', mimeType:'text/csv', buffer:Buffer.from([header, ...rows].join('\r\n')),
  });
  await form.getByRole('button', {name:'Preview changes'}).click();
  await expect(page.locator('[data-import-browser][data-import-ready]')).toBeVisible({timeout:15000});
  return page.locator('.import-results tbody tr');
}

async function goToPage(page, number) {
  const input = page.locator('#import-page');
  await input.fill(String(number));
  await input.press('Enter');
  await expect(input).toHaveValue(String(number));
}

test('server preview searches every row without changing the approved selection', async ({page}) => {
  await page.goto('/fast/login');
  await page.getByLabel('Username').fill('admin');
  await page.getByLabel('Password', {exact:true}).fill('browser-test-password');
  await page.getByRole('button', {name:'Sign in', exact:true}).click();
  await expect(page).toHaveURL('/fast/');
  await page.goto('/fast/models/entries/actions/import');

  // Three valid records on the last page. The 100 duplicate keys must all be rejected.
  const rows = await preview(page, 'entries.id,entries.count', [
    ...Array(100).fill('901779,1'), '1,769824', ',302', ',303',
  ]);
  const count = page.locator('#import-count');
  const search = page.locator('#import-search');
  const status = page.locator('#import-status');
  const apply = page.getByRole('button', {name:'Apply changes (3)', exact:true});
  await expect(rows).toHaveCount(25);
  await expect(count).toHaveText('Rows 1–25 of 103');
  await expect(page.locator('#import-prev')).toBeDisabled();
  await expect(page.locator('.import-summary')).toContainText('To create: 2');
  await expect(page.locator('.import-summary')).toContainText('To update: 1');
  await expect(page.locator('.import-summary')).toContainText('Failed: 100');
  await expect(apply).toBeVisible();

  await goToPage(page, 5);
  await expect(count).toHaveText('Rows 101–103 of 103');
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toHaveAttribute('data-row', '102');
  await expect(page.locator('#import-next')).toBeDisabled();
  await search.fill('901779'); // key
  await expect(count).toHaveText('Rows 1–25 of 100');
  await expect(page.locator('#import-page')).toHaveValue('1');
  await search.fill('769824'); // new value
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toHaveAttribute('data-status', 'update');
  await search.fill('104'); // source line, including the header
  await expect(rows.first()).toHaveAttribute('data-row', '104');
  await expect(rows.first()).toContainText('303');
  await search.fill('entries.count');
  await expect(rows).toHaveCount(3);
  await status.selectOption('create');
  await expect(rows).toHaveCount(2);
  await status.selectOption('error');
  await expect(page.locator('#import-empty')).toBeVisible();
  await expect(rows).toHaveCount(0);
  await expect(count).toHaveText('Rows 0–0 of 0');
  await expect(apply).toBeVisible();
  await search.fill('');
  await status.selectOption('all');
  await expect(page.locator('#import-empty')).toBeHidden();
  await expect(count).toHaveText('Rows 1–25 of 103');
  await expect(rows.first()).toHaveAttribute('data-row', '2');
  await page.getByRole('link', {name:'Choose another file'}).click();
  await expect(page.locator('#import-file')).toHaveValue('');
  await expect(page.locator('.import-form :checked')).toHaveCount(0);
});

test.describe('browser demo', () => {
  test.use({baseURL:'http://127.0.0.1:8128', viewport:{width:360, height:800}});

  test('10,000 rows stay paginated and searchable on a narrow screen', async ({page}) => {
    await page.goto('/?lang=en#/models/products/');
    await page.getByLabel('Username', {exact:true}).fill('admin');
    await page.getByLabel('Password', {exact:true}).fill('admin');
    await page.getByRole('button', {name:'Sign in'}).click();
    const open = page.getByRole('link', {name:'Import data'});
    await open.waitFor();
    const consent = page.locator('[data-tour-consent]');
    if (await consent.isVisible()) await consent.getByRole('button', {name:'Not now'}).click();
    await open.click();

    const literal = '</script><b data-import-probe>Second page</b>';
    const data = Array(10000).fill(',Pen,Desk,3');
    data[0] = '1,,,19.75'; // update
    data[1] = '2,,,42.00'; // unchanged
    data[2] = '987654321,,,9'; // unknown ID
    data[25] = ',' + literal + ',Desk,3';
    data.fill(',Pen,Desk,-1', 9973, 9999); // 26 invalid prices
    data[9999] = ',Last sample,Desk,4';
    const rows = await preview(page, 'products.id,products.name,products.category,products.price', data);
    const count = page.locator('#import-count');
    const errors = page.locator('#import-errors');
    const next = page.locator('#import-next');
    const apply = page.getByRole('button', {name:'Apply changes (9972)', exact:true});
    const summary = page.locator('.import-summary');
    await expect(summary).toContainText('Ready: 9972');
    await expect(summary).toContainText('To create: 9971');
    await expect(summary).toContainText('Unchanged: 1');
    await expect(summary).toContainText('Failed: 27');
    await expect(count).toHaveText('Rows 1–25 of 10000');
    await expect(rows).toHaveCount(25);
    await expect(page.locator('#import-page')).toHaveAttribute('max', '400');
    await next.click();
    await expect(count).toHaveText('Rows 26–50 of 10000');
    await expect(rows.first()).toHaveAttribute('data-row', '27');
    await expect(rows.first()).toContainText(literal);
    await expect(page.locator('[data-import-probe]')).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await goToPage(page, 400);
    await expect(rows.last()).toContainText('Last sample');
    await expect(next).toBeDisabled();

    await errors.click();
    await expect(errors).toHaveAttribute('aria-pressed', 'true');
    await expect(count).toHaveText('Rows 1–25 of 27');
    await expect(page.locator('.import-results tr[data-status=error]')).toHaveCount(25);
    await next.click();
    await expect(count).toHaveText('Rows 26–27 of 27');
    await expect(rows).toHaveCount(2);
    await expect(next).toBeDisabled();
    await expect(apply).toBeVisible();
    await page.locator('#import-prev').click();
    await expect(count).toHaveText('Rows 1–25 of 27');
    await errors.click();
    await expect(page.locator('#import-status')).toHaveValue('all');
    await expect(count).toHaveText('Rows 1–25 of 10000');
    await page.locator('#import-search').fill('Last sample');
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toHaveAttribute('data-row', '10001');
    await expect(summary).toContainText('Ready: 9972');
    await expect(apply).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
});

test.describe('server fallback', () => {
  test.use({javaScriptEnabled:false});
  test('large previews keep the rest of the report available without scripts', async ({page}) => {
    await page.goto('/fast/login');
    await page.getByLabel('Username').fill('admin');
    await page.getByLabel('Password', {exact:true}).fill('browser-test-password');
    await page.getByRole('button', {name:'Sign in', exact:true}).click();
    await expect(page).toHaveURL('/fast/');
    await page.goto('/fast/models/entries/actions/import');
    const data = ['entries.id,entries.count', ...Array(25).fill('111111,5'), ',360212'];
    await page.locator('.import-form [name=create]').check();
    await page.locator('#import-file').setInputFiles({
      name:'list.csv', mimeType:'text/csv', buffer:Buffer.from(data.join('\n')),
    });
    await page.getByRole('button', {name:'Preview changes'}).click();
    await expect(page.locator('.import-results tbody tr')).toHaveCount(25);
    const summary = page.locator('details.import-fallback > summary');
    await expect(summary).toHaveText('Rows 26–26 of 26');
    await summary.click();
    await expect(page.locator('details.import-fallback p')).toContainText('360212');
    await expect(page.getByRole('button',{name:'Apply changes (1)'})).toBeVisible();
  });
});
