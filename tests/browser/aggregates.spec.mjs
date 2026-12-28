import {test, expect} from '@playwright/test';

test.use({baseURL:'http://127.0.0.1:8128'});

test.beforeEach(async ({page}) => {
  await page.goto('/?lang=en');
  await page.getByLabel('Username', {exact:true}).fill('admin');
  await page.getByLabel('Password', {exact:true}).fill('admin');
  await page.getByRole('button', {name:'Sign in', exact:true}).click();
  await page.locator('[data-tour-consent]').getByRole('button', {name:'Not now'}).click();
});

test('the summary uses all filtered pages and returns to the original sort and page', async ({page}) => {
  const listing = '/?lang=en#/models/products/?f.active.eq=true&page=2&sort=stock&direction=desc';
  await page.goto(listing);
  const rows = page.locator('tr.record-row');
  await expect(rows).toHaveCount(2);
  await rows.first().locator('[data-bulk-key]').check();
  const link = page.getByRole('link', {name:'Selection summary'});
  await expect(link).toHaveText('Summary');
  await link.press('Enter');
  await expect(page.getByRole('heading', {name:'Selection summary'})).toBeFocused();
  await expect(page.getByRole('group', {name:'Active filters'})).toContainText('Active');
  await expect(page.getByLabel('Numeric field')).toHaveValue('price');
  await expect(page.locator('.aggregate-stats dt')).toHaveText([
    'Rows', 'With a value', 'Sum', 'Average', 'Minimum', 'Maximum',
  ]);
  // Two visible, one checked, seven active and eight in the entire table.
  await expect(page.locator('.aggregate-stats dd')).toHaveText(['7','7','186.5','26.642857','16.5','42']);
  await page.getByLabel('Group by').selectOption('category');
  await expect(page.locator('.aggregate-pending')).toBeVisible();
  await expect(page.locator('.aggregate-caption')).toHaveText('Price · No grouping');
  await page.getByRole('button', {name:'Calculate'}).press('Enter');
  await expect(page.locator('.aggregate-caption')).toHaveText('Price · Category');
  await expect(page.locator('.aggregate-caption')).toBeFocused();
  await expect(page.locator('.aggregate-pending')).toBeHidden();
  const groups = page.getByRole('table', {name:'Selection summary'});
  await expect(groups.locator('tbody tr')).toHaveCount(5);
  await expect(groups.getByRole('row', {name:/Kitchen/}).locator('td')).toHaveText(['2','2','70','35','28','42']);
  await expect(groups.getByRole('row', {name:/Stationery/}).locator('td')).toHaveText(['2','2','40','20','18','22']);
  await page.getByRole('link', {name:'Back to records'}).click();
  await expect(page).toHaveURL(listing);
  await expect(rows).toHaveCount(2);
});

test('narrow cards keep decimal results on one line and tablets show comparable rows', async ({page}) => {
  await page.setViewportSize({width:320, height:720});
  await page.goto('/?lang=ru#/models/products/?f.active.eq=true');
  const link = page.locator('.record-summary').getByRole('link', {name:'Итоги по выборке'});
  await expect(link).toHaveText('Итоги');
  await link.click();
  const mean = page.locator('.aggregate-stats dd').nth(3);
  await expect(mean).toHaveText('26.642857');
  await page.evaluate(() => document.fonts.ready);
  expect(await mean.evaluate(el => el.scrollWidth <= el.clientWidth &&
    el.clientHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight)))).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.setViewportSize({width:768, height:768});
  await page.getByLabel('Группировать по').selectOption('category');
  await page.getByRole('button', {name:'Рассчитать'}).click();
  const table = page.locator('.aggregate-table');
  await expect(table.locator('tbody tr')).toHaveCount(5);
  await expect(table.locator('tbody tr').first()).toHaveCSS('display','table-row');
  expect(await table.evaluate(panel => panel.scrollWidth <= panel.clientWidth)).toBe(true);
});

test('Russian mobile summary keeps grouped totals readable with cursor pagination', async ({page}) => {
  await page.setViewportSize({width:360, height:800});
  const listing = '/?lang=ru#/models/orders/?' + new URLSearchParams({'f.status.in':'["pending","completed"]'});
  await page.goto(listing);
  await expect(page.locator('tr.record-row')).toHaveCount(5);
  await page.getByRole('link', {name:'Итоги по выборке'}).click();
  await expect(page.locator('.aggregate .filter-chip')).toContainText('pending, completed');
  await expect(page.locator('.aggregate-stats dd')).toHaveText(['8','8','336','42','42','42']);
  await page.getByLabel('Группировать по').selectOption('status');
  const calculate = page.getByRole('button', {name:'Рассчитать'});
  await calculate.click();
  const table = page.locator('.aggregate-table');
  await expect(table.locator('tbody th')).toHaveText(['completed', 'pending']);
  await expect(table.locator('tbody tr').first().locator('td')).toHaveText(['4','4','168','42','42','42']);
  await expect(table.locator('tbody td').nth(2)).toHaveAttribute('data-label', 'Сумма');
  expect(await table.evaluate(panel => panel.scrollWidth <= panel.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

  await page.getByLabel('Числовое поле').selectOption('');
  await calculate.click();
  await expect(table.locator('tbody td')).toHaveText(['4','4']);
  await expect(table.locator('thead th')).toHaveCount(2);
  await page.getByRole('link', {name:'Вернуться к записям'}).click();
  await expect(page).toHaveURL(listing);
});
