import {test, expect} from '@playwright/test';

test('summary distinguishes pending settings from calculated results after Back', async ({page}) => {
  await page.goto('/fast/login');
  const username = page.getByLabel('Username', {exact:true});
  // Wait for native autofocus before moving to the password field in WebKit.
  await expect(username).toBeFocused();
  await username.fill('admin');
  await page.getByLabel('Password', {exact:true}).fill('browser-test-password');
  await page.getByRole('button', {name:'Sign in', exact:true}).click();
  await expect(page).toHaveURL('/fast/');

  const listing = '/fast/models/entries/?q=Alex&f.active.eq=true&limit=1';
  await page.goto(listing);
  await expect(page.locator('tr.record-row')).toHaveCount(1);
  await page.getByRole('link', {name:'Selection summary'}).click();
  const field = page.locator('#aggregate-field');
  const group = page.locator('#aggregate-group');
  const pending = page.locator('.aggregate-pending');
  await expect(field).toHaveValue('count');
  await expect(group).toHaveValue('');
  await expect(pending).toBeHidden();
  const summary = page.url();

  await group.selectOption('active');
  await expect(pending).toBeVisible();
  await group.selectOption('');
  await expect(pending).toBeHidden();
  await field.selectOption('');
  await expect(pending).toBeVisible();
  await group.selectOption('active');
  await page.getByRole('button', {name:'Calculate'}).click();
  // Both active Alex records match, although the listing shows only one per page.
  await expect(page.getByRole('table').locator('tbody td')).toHaveText(['2']);
  await expect(pending).toBeHidden();
  expect(new URL(page.url()).searchParams.get('f.active.eq')).toBe('true');
  expect(new URL(page.url()).searchParams.get('q')).toBe('Alex');

  await page.goBack();
  await expect(page).toHaveURL(summary);
  // Browsers may restore the submitted controls over the previous result.
  const changed = await field.inputValue() !== 'count' || await group.inputValue() !== '';
  if (changed) await expect(pending).toBeVisible();
  else await expect(pending).toBeHidden();
  await field.selectOption('count');
  await group.selectOption('');
  await expect(pending).toBeHidden();
  await page.getByRole('link', {name:'Back to records'}).click();
  await expect(page).toHaveURL(listing);
  await expect(page.locator('tr.record-row')).toContainText('Alex');
});
