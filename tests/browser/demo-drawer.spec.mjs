import {test, expect} from '@playwright/test';

test.use({baseURL: 'http://127.0.0.1:8128'});

async function login(page) {
  await page.goto('/?lang=en');
  await page.getByLabel('Username', {exact:true}).fill('admin');
  await page.getByLabel('Password', {exact:true}).fill('admin');
  await page.getByRole('button', {name:'Sign in', exact:true}).click();
  await expect(page.locator('[data-dashboard]')).toBeVisible();
}

test.beforeEach(async ({page}) => {
  await login(page);
  await page.getByRole('button', {name:'Not now', exact:true}).click();
});

test('editing a customer saves it separately and leaves the order draft intact', async ({page}) => {
  await page.goto('/#/models/orders/');
  await page.locator('.record-row-link').first().click();
  const picker = page.locator('#demo-record [data-relation="customer"]');
  const dialog = page.locator('dialog.relation-drawer');
  const status = page.locator('#field-status');
  const original = await status.inputValue();
  const url = page.url();
  const key = await picker.locator('select').inputValue();
  await status.fill('draft change');
  const edit = picker.getByRole('button', {name:/^Edit: /});
  await edit.click();
  await expect(dialog.locator('.picker-edit, .picker-create')).toHaveCount(0);
  await dialog.locator('[name=name]').fill('Cancelled name');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(edit).toBeFocused();
  await expect(status).toHaveValue('draft change');
  await edit.click();
  await expect(dialog.locator('[name=name]')).not.toHaveValue('Cancelled name');
  await dialog.locator('[name=name]').fill('Sam <Demo>');
  await dialog.getByRole('button', {name:'Save changes', exact:true}).click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(url);
  await expect(status).toHaveValue('draft change');
  await expect(picker.locator('select')).toHaveValue(key);
  await expect(picker.locator('.picker-selection')).toContainText('Sam <Demo>');
  await page.reload();
  await expect(status).toHaveValue(original);
  await expect(picker.locator('.picker-selection')).toContainText('Sam <Demo>');
});

test('a new tag joins the current selection after validation and persists on product save', async ({page}) => {
  await page.setViewportSize({width:360, height:760});
  await page.goto('/?lang=ru#/models/products/');
  await page.locator('.record-row-link').first().click();
  const picker = page.locator('#demo-record [data-relation="tags"]');
  const selected = picker.locator('select option:checked');
  await expect(selected).not.toHaveCount(0);
  const tags = await selected.allTextContents();
  const revision = await page.locator('#demo-record [name=__revision]').inputValue();
  await page.locator('#field-name').fill('Новый товар');
  await picker.getByRole('button', {name:'Создать связанную запись'}).click();
  const dialog = page.locator('dialog.relation-drawer');
  await expect(dialog).toContainText('Связанная запись сохранится сразу.');
  const close = dialog.getByRole('button', {name:'Закрыть', exact:true});
  expect(await close.evaluate(button => {
    const text = document.createRange();
    text.selectNodeContents(button);
    return new Set([...text.getClientRects()].map(rect => rect.top)).size;
  })).toBe(1);
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  const create = dialog.getByRole('button', {name:'Создать запись', exact:true});
  await dialog.locator('[name=name]').fill(tags[0]);
  await create.click();
  await expect(dialog.getByRole('alert')).toBeVisible();
  await dialog.locator('[name=name]').fill('Коллекция');
  await create.click();
  await expect(dialog).toBeHidden();
  await expect(selected).toHaveText([...tags, 'Коллекция']);
  await expect(page.locator('#field-name')).toHaveValue('Новый товар');
  await page.getByRole('button', {name:'Сохранить изменения', exact:true}).click();
  await expect(page.locator('#demo-record [name=__revision]')).not.toHaveValue(revision);
  await page.reload();
  await expect(selected).toHaveText([...tags, 'Коллекция']);
});

test('a stale drawer reloads only the related form', async ({page, context}) => {
  await page.goto('/#/models/orders/new');
  await page.locator('#field-total').fill('33.42');
  const picker = page.locator('[data-relation="customer"]');
  await picker.locator('summary').click();
  await picker.getByRole('radio').first().check();
  const key = await picker.locator('select').inputValue();
  await picker.getByRole('button', {name:/^Edit: /}).click();
  const dialog = page.locator('dialog.relation-drawer');
  await dialog.locator('[name=name]').fill('Pending change');

  const other = await context.newPage();
  await login(other);
  await other.goto('/#/models/customers/' + key);
  const revision = await other.locator('[name=__revision]').inputValue();
  await other.locator('#field-name').fill('Newer customer name');
  await other.getByRole('button', {name:'Save changes', exact:true}).click();
  await expect(other.locator('[name=__revision]')).not.toHaveValue(revision);

  await dialog.getByRole('button', {name:'Save changes', exact:true}).click();
  await expect(dialog.getByRole('alert')).toContainText('This record changed');
  await expect(dialog.locator('[name=name]')).toHaveValue('Pending change');
  await dialog.getByRole('button', {name:'Reload record', exact:true}).click();
  await expect(dialog.locator('[name=name]')).toHaveValue('Newer customer name');
  await dialog.getByRole('button', {name:'Cancel', exact:true}).click();
  await expect(page.locator('#field-total')).toHaveValue('33.42');
  await expect(picker.locator('select')).toHaveValue(key);
});
