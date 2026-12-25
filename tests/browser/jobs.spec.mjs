import {test, expect} from '@playwright/test';
import {randomUUID} from 'node:crypto';

const base = '/dark/models/entries/';

test.beforeEach(async ({page}) => {
  await page.goto('/dark/login');
  await page.getByLabel('Username').fill('admin');
  await page.getByLabel('Password', {exact:true}).fill('browser-test-password');
  await page.getByRole('button', {name:'Sign in', exact:true}).click();
  await expect(page).toHaveURL(/\/dark\/$/);
});

test('background action confirms all matching pages, updates progress and retains history', async ({page}) => {
  const key = randomUUID();
  const csrf = await page.locator('[name=__csrf]').first().inputValue();
  for (const suffix of ['A1', 'A2', 'B']) {
    const response = await page.request.post(base + 'new', {
      form:{__csrf:csrf, name:key + suffix, count:'7'}
    });
    expect(response.ok()).toBeTruthy();
  }

  await page.setViewportSize({width:360, height:800});
  await page.goto(base + '?limit=1&page=2&q=' + key + 'A');
  await expect(page.locator('[data-bulk-key]')).toHaveCount(1);
  await page.locator('[data-bulk-panel] summary').click();
  await page.locator('[data-bulk-form] select').selectOption('action:reset');
  await expect(page.getByRole('button', {name:'Continue'})).toBeDisabled();
  await page.getByRole('button', {name:'All matching records'}).click();
  await expect(page.getByRole('heading', {name:'Confirm background job'})).toBeVisible();
  await expect(page.locator('.job-target')).toHaveText('Matching records: 2');
  await expect(page.locator('.job-criteria')).toContainText(key + 'A');
  await page.getByRole('button', {name:'Start job'}).click();
  await expect(page.locator('[data-job] [role=status]')).toContainText('Completed', {timeout:10000});
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '2');
  await expect(page.locator('.job-stats dd')).toHaveText(['2', '0', '0']);
  expect(await page.locator('.job-panel').evaluate(panel => panel.scrollWidth <= panel.clientWidth)).toBe(true);
  const job = new URL(page.url()).pathname;

  await page.goto(base + '?q=' + key);
  await expect(page.locator('[data-list-field=count]')).toHaveText(['0', '0', '7']);
  await page.goto(base + '?q=' + key + 'missing');
  await page.getByRole('link', {name:'Background jobs'}).click();
  await page.locator('.job-history').locator('a[href="' + job + '"]').click();
  await expect(page.locator('[data-job] [role=status]')).toContainText('Completed');
});

test.describe('without JavaScript', () => {
  test.use({javaScriptEnabled:false});
  test('unfiltered deletion warns about the whole table before starting', async ({page}) => {
    await page.goto(base + '?limit=1');
    await page.locator('[data-bulk-key]').check();
    await page.locator('[data-bulk-panel] summary').click();
    await page.getByRole('button', {name:'All matching records'}).click();
    await expect(page.getByRole('heading', {name:'Delete all matching records'})).toBeVisible();
    await expect(page.locator('.job-panel')).toContainText('This action affects the entire table.');
    await expect(page.locator('.job-panel')).toContainText('Deletion is permanent.');
    await page.getByRole('link', {name:'Cancel', exact:true}).click();
    await expect(page).toHaveURL(base + '?limit=1');
  });
});
