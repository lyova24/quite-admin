import {test, expect} from '@playwright/test';

async function openDraft(page) {
  await page.goto('/admin/');
  await page.getByLabel('Username', {exact: true}).fill('admin');
  await page.getByLabel('Password', {exact: true}).fill('browser-test-password');
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Sign in', exact: true})).toHaveCount(0);
  await page.goto('/admin/models/entries/new');
  await page.locator('#field-name').fill('Draft entry');
  return page.locator('[data-relation-picker]').filter({has: page.locator('[name="__relation__to_customers_by_customer_id"]')});
}

test('related create and edit preserve the draft and refresh the selected custom label', async ({page}) => {
  const picker = await openDraft(page);
  const drawer = page.locator('dialog.relation-drawer');
  const create = picker.getByRole('button', {name: 'Create related record'});
  await create.click();
  await expect(drawer).toBeVisible();
  await expect(drawer.locator('form')).toHaveCount(1);
  await expect(page.locator('form form')).toHaveCount(0);
  await expect(drawer.locator('.picker-create,.picker-edit')).toHaveCount(0);
  const caption = drawer.locator('#drawer-field-caption');
  await expect(caption).toBeFocused();
  await caption.fill('Drawer customer');
  await drawer.getByRole('button', {name: 'Create record', exact: true}).click();
  await expect(drawer).toHaveCount(0);
  await expect(create).toBeFocused();
  await expect(picker.locator('.picker-chip > span')).toHaveText('Drawer customer');
  const key = await picker.locator('select').inputValue();
  expect(key).toBeTruthy();
  await picker.getByRole('button', {name: 'Edit: Drawer customer'}).click();
  await expect(caption).toHaveValue('Drawer customer');
  await caption.fill('My draft');
  const other = await page.request.post('/admin/models/customers/' + key, {
    form: {
      __csrf: await drawer.locator('[name=__csrf]').inputValue(),
      __revision: await drawer.locator('[name=__revision]').inputValue(),
      caption: 'Edited elsewhere',
    },
    maxRedirects: 0,
  });
  expect(other.status()).toBe(303);
  await drawer.getByRole('button', {name: 'Save changes'}).click();
  await expect(drawer.getByRole('alert')).toBeVisible();
  await expect(caption).toHaveValue('My draft');
  await drawer.getByRole('button', {name: 'Reload record'}).click();
  await expect(caption).toHaveValue('Edited elsewhere');
  await expect(page.locator('#field-name')).toHaveValue('Draft entry');
  await caption.fill('Updated <tag>');
  await drawer.getByRole('button', {name: 'Save changes'}).click();
  await expect(drawer).toHaveCount(0);
  await expect(picker.locator('select')).toHaveValue(key);
  await expect(picker.locator('.picker-chip > span')).toHaveText('Updated <tag>');
  await expect(picker.locator('.picker-trigger')).toBeFocused();
  await expect(page.locator('#field-name')).toHaveValue('Draft entry');
  await expect(page).toHaveURL(/\/entries\/new$/);
  await page.getByRole('button', {name: 'Create record', exact: true}).click();
  await expect(page).not.toHaveURL(/\/entries\/new$/);
  await expect(picker.locator('select')).toHaveValue(key);
  await expect(picker.locator('.picker-chip > span')).toHaveText('Updated <tag>');
});

test('narrow drawer can be dismissed and survives a rejected request without navigating', async ({page}) => {
  await page.setViewportSize({width: 360, height: 640});
  const picker = await openDraft(page);
  const drawer = page.locator('dialog.relation-drawer');
  const create = picker.locator('.picker-create');
  await create.click();
  await expect(drawer.locator('form')).toHaveCount(1);
  expect(await drawer.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  await page.keyboard.press('Escape');
  await expect(create).toBeFocused();
  await create.click();
  await drawer.locator('#drawer-field-caption').fill('Unsubmitted name');
  await drawer.locator('[name=__csrf]').evaluate(input => { input.value = 'invalid'; });
  await drawer.getByRole('button', {name: 'Create record', exact: true}).click();
  await expect(drawer.getByRole('alert')).toContainText('Could not confirm');
  await expect(drawer.locator('#drawer-field-caption')).toHaveValue('Unsubmitted name');
  await drawer.getByRole('button', {name: 'Cancel'}).click();
  await expect(drawer).toHaveCount(0);
  await expect(picker.locator('select')).toHaveValue('');
  await expect(page.locator('#field-name')).toHaveValue('Draft entry');
});
