import {test, expect} from '@playwright/test';

const defaultFor = (page, name) => page.locator('[name="__default__' + name + '"]');
const create = page => page.getByRole('button', {name:'Create record', exact:true}).click();

test.beforeEach(async ({page}) => {
  await page.goto('/defaults/');
  await page.locator('[name=username]').fill('admin');
  await page.locator('[name=password]').fill('browser-test-password');
  await Promise.all([
    page.waitForURL(url => url.pathname === '/defaults/'),
    page.getByRole('button', {name:'Sign in', exact:true}).click(),
  ]);
  await page.goto('/defaults/models/defaults/new');
});

test.describe('touch controls', () => {
  test.use({hasTouch:true, viewport:{width:320, height:568}});
  test('the switch and default label can be tapped separately', async ({page}) => {
    const toggle = page.locator('#field-active-switch');
    const label = page.locator('.checkbox-label').filter({has:defaultFor(page, 'active')});
    expect((await toggle.boundingBox()).height).toBeGreaterThanOrEqual(24);
    expect((await label.boundingBox()).height).toBeGreaterThanOrEqual(32);
    await toggle.tap();
    await expect(defaultFor(page, 'active')).not.toBeChecked();
    await label.tap();
    await expect(defaultFor(page, 'active')).toBeChecked();
  });
});

test('explicit edits override only their defaults and survive validation errors', async ({page}) => {
  await expect(page.locator('#field-active-switch + .field-help')).toHaveText('Default');
  for (const name of ['title','active','approved','day','moment','count','payload'])
    await expect(defaultFor(page, name)).toBeChecked();
  await page.locator('#field-active-switch').click();
  await expect(page.locator('#field-active-switch + .field-help')).toHaveText('True');
  await page.locator('#field-title').fill('Ignored');
  await expect(defaultFor(page, 'title')).not.toBeChecked();
  await defaultFor(page, 'title').check();
  await page.locator('#field-count').fill('0');
  await page.locator('#field-day').fill('2026-10-01');
  await page.locator('#field-moment-date').fill('2026-11-01');
  await page.locator('#field-payload').fill('{"bad":');
  await page.locator('#field-body').fill('\nFirst\nSecond');
  await create(page);
  await expect(page.locator('#error-payload')).toBeVisible();
  for (const name of ['active','day','moment','count','payload'])
    await expect(defaultFor(page, name)).not.toBeChecked();
  for (const name of ['title','approved']) await expect(defaultFor(page, name)).toBeChecked();
  await expect(page.locator('#field-body')).toHaveValue('\nFirst\nSecond');
  await page.locator('#field-payload').fill('{"ok":true}');
  await create(page);
  await expect(page.getByRole('button', {name:'Save changes'})).toBeVisible();
  await expect(page.locator('#field-title')).toHaveValue('Untitled');
  await expect(page.locator('#field-count')).toHaveValue('0');
  await expect(page.locator('#field-active')).toHaveValue('true');
  await expect(page.locator('#field-approved')).toHaveValue('true');
  await expect(page.locator('#field-day')).toHaveValue('2026-10-01');
  await expect(page.locator('#field-moment')).toHaveValue(/^2026-11-01T/);
  expect(JSON.parse(await page.locator('#field-payload').inputValue())).toEqual({ok:true});
  await expect(page.locator('#field-body')).toHaveValue('\nFirst\nSecond');
  await page.locator('#field-title').fill('Edited');
  await page.getByRole('button', {name:'Save changes'}).click();
  await expect(page.locator('#field-body')).toHaveValue('\nFirst\nSecond');
});

test('switching back to defaults discards browser validation errors', async ({page}) => {
  await page.locator('#field-moment-time').fill('12:34:56');
  await expect(defaultFor(page, 'moment')).not.toBeChecked();
  await defaultFor(page, 'moment').check();
  await page.locator('#field-count').fill('1.5');
  await defaultFor(page, 'count').check();
  await page.locator('#field-approved-switch').click();
  await expect(defaultFor(page, 'approved')).not.toBeChecked();
  await page.locator('#field-approved-switch').click();
  await create(page);
  await expect(page.getByRole('button', {name:'Save changes'})).toBeVisible();
  await expect(page.locator('#field-count')).toHaveValue('15');
  await expect(page.locator('#field-moment')).toHaveValue(/^2026-01-02T12:00/);
  await expect(page.locator('#field-approved')).toHaveValue('false');
});

test.describe('native form', () => {
  test.use({javaScriptEnabled:false});
  test('the default checkbox remains an explicit choice without JavaScript', async ({page}) => {
    await expect(page.getByText('Clear this checkbox to save your own value.').first()).toBeVisible();
    await page.locator('#field-count').fill('42');
    await defaultFor(page, 'count').uncheck();
    await page.locator('#field-title').fill('Ignored');
    await page.locator('#field-body').fill('\nNative');
    await create(page);
    await expect(page.getByRole('button', {name:'Save changes'})).toBeVisible();
    await expect(page.locator('#field-title')).toHaveValue('Untitled');
    await expect(page.locator('#field-count')).toHaveValue('42');
    await expect(page.locator('#field-body')).toHaveValue('\nNative');
  });
});
