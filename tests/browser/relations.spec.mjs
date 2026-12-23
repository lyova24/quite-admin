import {test, expect} from '@playwright/test';

async function login(page, demo = false) {
  await page.goto(demo ? 'http://127.0.0.1:8128/' : '/admin/');
  await page.getByLabel('Username', {exact: true}).fill('admin');
  await page.getByLabel('Password', {exact: true}).fill(demo ? 'admin' : 'browser-test-password');
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Sign in', exact: true})).toHaveCount(0);
  if (demo) await page.locator('[data-tour-consent]').getByRole('button', {name: 'Not now', exact: true}).click();
}

const selectedValues = picker => picker.locator('select').evaluate(select =>
  [...select.selectedOptions].map(option => option.value).filter(Boolean));

test('duplicate captions use visible identities on initial selection, removal and reselection', async ({page}) => {
  const seed = await (await page.request.get('http://127.0.0.1:8128/seed.json')).json();
  const {customers, orders} = seed.collections;
  orders.recordLabel = 'status';
  await page.route('**/seed.json', route => route.fulfill({json: seed}));
  await login(page, true);
  const customer = customers.records[0];
  await page.goto(`http://127.0.0.1:8128/#/models/customers/${encodeURIComponent(customer.key)}`);
  await expect(page).toHaveTitle(`Record · ${customers.label} · Quite Admin demo`);
  const picker = page.locator('[data-relation="orders"]');
  const chips = picker.locator('.picker-chip > span');
  const selected = orders.records.filter(order => customer.links.orders.includes(order.key));
  const caption = order => `${order.values.status} · ${order.values.id}`;
  await expect(chips).toHaveText(selected.map(caption));
  const [first, second] = selected;
  await picker.getByRole('button', {name: 'Remove: ' + caption(first), exact: true}).click();
  await expect(chips).toHaveText([second.values.status]);
  expect(await selectedValues(picker)).toEqual([second.key]);
  await picker.locator('.picker-trigger').click();
  await picker.locator(`input[data-key="${first.key}"]`).check();
  await expect(chips).toHaveText([caption(second), caption(first)]);
  expect(await selectedValues(picker)).toEqual(selected.map(item => item.key));
});

test('duplicate captions never fall back to opaque keys when identities are hidden', async ({page}) => {
  await login(page);
  await page.goto('/admin/models/customers/new');
  const picker = page.locator('[data-relation-picker]').filter({has:page.locator('select[multiple]')}).first();
  await picker.evaluate(root => {
    root.loadOptions = async () => ({
      items: ['private-a', 'private-b'].map(key => ({key, label: 'Shared', identity: ''})),
      total: 2, has_next: false,
    });
  });
  await picker.locator('.picker-trigger').click();
  const options = picker.getByRole('checkbox');
  await expect(options).toHaveCount(2);
  for (const option of await options.all()) await option.check();
  await expect(picker.locator('.picker-chip > span')).toHaveText(['Shared', 'Shared']);
  await expect(picker.getByRole('button', {name: 'Remove: Shared', exact: true})).toHaveCount(2);
  expect(await selectedValues(picker)).toEqual(['private-a', 'private-b']);
});

test('single relation supports ID search, keyboard choice and clearing without submitting', async ({page}) => {
  await login(page);
  await page.goto('/admin/models/entries/new');
  const picker = page.locator('[data-relation-picker]').filter({
    has: page.locator('[name="__relation__to_customers_by_customer_id"]'),
  });
  const trigger = picker.locator('.picker-trigger');
  await trigger.click();
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  const search = picker.getByRole('searchbox');
  await expect(search).toBeFocused();
  await search.fill('52');
  const option = picker.getByRole('radio');
  await expect(option).toHaveCount(1);
  await expect(picker.locator('.picker-results')).toContainText('Maria Jones');
  await expect(picker.locator('.picker-option-description')).toContainText('52');
  await search.press('ArrowDown');
  await expect(option).toBeFocused();
  await option.press('Enter');
  await expect(trigger).toBeFocused();
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await expect(picker.locator('.picker-selection')).toContainText('Maria Jones');
  await expect(picker.locator('select')).toHaveValue('WyI1MiJd');
  await expect(page).toHaveURL(/\/entries\/new$/);
  await picker.getByRole('button', {name: 'Clear selection', exact: true}).click();
  await expect(picker.locator('select')).toHaveValue('');
  await expect(picker.locator('.picker-selection')).toBeHidden();
  await expect(trigger).toBeFocused();
});

for (const kind of ['one_to_one', 'one_to_many', 'many_to_many']) {
  test(`${kind} picker preserves selection through searches and submits native values`, async ({page}) => {
    await login(page, true);
    const seed = await (await page.request.get('http://127.0.0.1:8128/seed.json')).json();
    const [slug, collection] = Object.entries(seed.collections).find(([, collection]) =>
      collection.relations.some(relation => relation.kind === kind) && collection.records.length);
    const relation = collection.relations.find(relation => relation.kind === kind);
    const source = collection.records.find(row => row.links[relation.name]?.length) || collection.records[0];
    await page.goto(`http://127.0.0.1:8128/#/models/${slug}/${encodeURIComponent(source.key)}`);
    const picker = page.locator('[data-relation-picker]').filter({
      has: page.locator(`select[name="__relation__${relation.name}"]`),
    });
    const trigger = picker.locator('.picker-trigger');
    await trigger.click();
    const multiple = kind !== 'one_to_one';
    const options = picker.getByRole(multiple ? 'checkbox' : 'radio');
    await expect(options.first()).toBeVisible();
    const unselected = picker.locator(`input[type=${multiple ? 'checkbox' : 'radio'}]:not(:checked)`);
    const candidate = await unselected.count() ? unselected.first() : options.first();
    const key = await candidate.getAttribute('data-key');
    await candidate.check();
    await expect(picker.locator('.picker-selection')).toBeVisible();
    expect(await selectedValues(picker)).toContain(key);
    if (!(await picker.locator('details').evaluate(node => node.open))) await trigger.click();
    await expect(picker.locator('details')).toHaveAttribute('open', '');
    const selected = await selectedValues(picker);
    await picker.getByRole('searchbox').fill('no record can match this search');
    await expect(picker.locator('.picker-status')).toHaveText('No matching records.');
    expect(await selectedValues(picker)).toEqual(selected);
    await picker.getByRole('searchbox').press('Escape');
    await expect(trigger).toBeFocused();
    await expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(await picker.locator('select').evaluate(select =>
      new FormData(select.form).getAll(select.name))).toEqual(selected);
    const revision = await page.locator('[name=__revision]').inputValue();
    await page.getByRole('button', {name:'Save changes', exact:true}).click();
    await expect(page.locator('[name=__revision]')).not.toHaveValue(revision);
    await expect(page.locator('#form-error')).toBeHidden();
    await page.reload();
    await expect(picker.locator('.picker-trigger')).toBeVisible();
    expect(await selectedValues(picker)).toEqual(selected);
    await picker.getByRole('button', {name: 'Clear selection', exact: true}).click();
    expect(await selectedValues(picker)).toEqual([]);
  });
}

test('multiple relation keeps choices across pages, errors and retries', async ({page}) => {
  await login(page);
  await page.goto('/admin/models/customers/WyI1MSJd');
  const picker = page.locator('[data-relation-picker]').filter({has: page.locator('select[multiple]')}).first();
  await picker.evaluate(root => {
    root.loadOptions = async ({search, page}) => {
      if (search === 'failure') {
        return new Promise((resolve, reject) => {
          root.failLookup = () => reject(new Error('Fictional lookup failure'));
        });
      }
      await new Promise(resolve => setTimeout(resolve, 50));
      return {items: [{key: 'test-' + page, label: 'Candidate ' + page}], total: 2, has_next: page === 1};
    };
  });
  const trigger = picker.locator('.picker-trigger');
  await trigger.click();
  await picker.getByRole('checkbox', {name: 'Candidate 1', exact: true}).check();
  await expect(picker.locator('details')).toHaveAttribute('open', '');
  await picker.getByRole('button', {name: 'Next', exact: true}).click();
  await picker.getByRole('checkbox', {name: 'Candidate 2', exact: true}).check();
  const selected = await selectedValues(picker);
  expect(selected).toEqual(expect.arrayContaining(['test-1', 'test-2']));
  await picker.getByRole('searchbox').fill('failure');
  await expect(picker.getByRole('checkbox')).toBeDisabled();
  await expect.poll(() => picker.evaluate(root => typeof root.failLookup)).toBe('function');
  await picker.evaluate(root => root.failLookup());
  await expect(picker.locator('.picker-status')).toHaveText('Could not load records. Try again.');
  expect(await selectedValues(picker)).toEqual(selected);
  await picker.evaluate(root => { root.loadOptions = async () => ({items: [], total: 0, has_next: false}); });
  await picker.getByRole('button', {name: 'Retry', exact: true}).click();
  await expect(picker.locator('.picker-status')).toHaveText('No matching records.');
  expect(await selectedValues(picker)).toEqual(selected);
  await picker.getByRole('button', {name: 'Remove: Candidate 1', exact: true}).click();
  expect(await selectedValues(picker)).not.toContain('test-1');
  expect(await selectedValues(picker)).toContain('test-2');
});
