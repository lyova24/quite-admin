import {readFile} from 'node:fs/promises';
import {test, expect} from '@playwright/test';

test.use({baseURL:'http://127.0.0.1:8128'});

test.beforeEach(async ({page}) => {
  await page.goto('/?lang=en');
  await page.getByLabel('Username',{exact:true}).fill('admin');
  await page.getByLabel('Password',{exact:true}).fill('admin');
  await page.getByRole('button',{name:'Sign in',exact:true}).click();
  await page.locator('[data-tour-consent]').getByRole('button',{name:'Not now',exact:true}).click();
});

async function preview(page, query = '') {
  await page.goto('/?lang=en#/models/products/' + query);
  await page.locator('[data-bulk-panel] > summary').click();
  await page.locator('#bulk-action').selectOption('action:deactivate');
  await page.getByRole('button',{name:'All matching records',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Confirm background job'})).toBeVisible();
}

test('demo jobs work across pages and preserve progress across navigation and reload', async ({page}) => {
  await preview(page, '?f.active.eq=true&page=2');
  await expect(page.locator('.job-target')).toHaveText('Matching records: 7');
  await expect(page.locator('.job-criteria')).toContainText('Active');
  await page.getByRole('button',{name:'Start job'}).click();
  await page.getByRole('button',{name:'Pause'}).click();
  await expect(page.locator('.job-target')).toContainText('Paused');
  await page.reload();
  await expect(page.locator('.job-target')).toContainText('Paused');
  await page.getByRole('button',{name:'Resume'}).click();
  await page.getByRole('link',{name:'Background jobs'}).click();
  const result = page.locator('.job-history tbody tr').first();
  await expect(result).toContainText('Completed', {timeout:12000});
  await expect(result).toContainText('7 / 7');
  await page.goto('/?lang=en#/models/products/?f.active.eq=true');
  await expect(page.locator('tr.record-row')).toHaveCount(0);
  await page.getByRole('link',{name:'Background jobs'}).click();
  await result.getByRole('link').click();
  await expect(page.locator('.job-stats dd')).toHaveText(['7','0','0']);
});

test('demo jobs respect concurrent changes and retry failures only', async ({page,context}) => {
  await preview(page, '?q=Everyday');
  await expect(page.locator('.job-target')).toHaveText('Matching records: 1');
  const other = await context.newPage();
  await other.goto('/?lang=en#/models/products/');
  await other.getByLabel('Username',{exact:true}).fill('admin');
  await other.getByLabel('Password',{exact:true}).fill('admin');
  await other.getByRole('button',{name:'Sign in',exact:true}).click();
  await other.locator('.record-row-link').first().click();
  await other.locator('#field-name').fill('Edited in another tab');
  const revision = await other.locator('[name=__revision]').inputValue();
  await other.getByRole('button',{name:'Save changes',exact:true}).click();
  await expect(other.locator('[name=__revision]')).not.toHaveValue(revision);
  await page.getByRole('button',{name:'Start job'}).click();
  await expect(page.locator('.job-stats dd')).toHaveText(['0','1','0']);
  const downloaded = page.waitForEvent('download');
  await page.getByRole('button',{name:'Download errors (CSV)'}).click();
  expect(await readFile(await (await downloaded).path(),'utf8')).toBe('row,status\r\n1,409\r\n');
  await page.getByRole('button',{name:'Retry failed records'}).click();
  await expect(page.locator('.job-stats dd')).toHaveText(['0','1','0']);
  await other.reload();
  await expect(other.locator('#field-name')).toHaveValue('Edited in another tab');
});

test('Russian demo warns before whole-table deletion and can cancel on mobile', async ({page}) => {
  await page.setViewportSize({width:360,height:800});
  await page.goto('/?lang=ru#/models/products/');
  await page.locator('[data-bulk-key]').first().check();
  await page.locator('[data-bulk-panel] > summary').click();
  await page.locator('#bulk-action').selectOption('delete');
  await page.getByRole('button',{name:'Все записи по фильтру'}).click();
  await expect(page.getByRole('heading',{name:'Удалить все подходящие записи'})).toBeVisible();
  await expect(page.locator('.job-warning').first()).toContainText('всю таблицу');
  await expect(page.locator('.job-target')).toHaveText('Подходящих записей: 8');
  await page.getByRole('button',{name:'Запустить задачу'}).click();
  await page.getByRole('button',{name:'Приостановить'}).click();
  await page.getByRole('button',{name:'Отменить задачу'}).click();
  await expect(page.locator('.job-target')).toContainText('Отменена');
  expect(await page.locator('.job-panel').evaluate(panel => panel.scrollWidth <= panel.clientWidth)).toBe(true);
});
