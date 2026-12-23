import {test, expect} from '@playwright/test';

const root = '/fast/models/';
const preview = root+'previews/';
const shell = page => page.locator('[data-admin-shell]');
async function login(page) {
  await page.goto('/fast/');
  await page.locator('[name=username]').fill('admin');
  await page.locator('[name=password]').fill('browser-test-password');
  await Promise.all([
    page.waitForURL(url=>url.pathname==='/fast/'),
    page.getByRole('button',{name:'Sign in',exact:true}).click(),
  ]);
}

test('deferred text stays out of the list and loads safely on demand', async ({page})=>{
  await login(page);
  const fields=[];
  page.on('request',req=>{if(req.url().includes('/field/'))fields.push(1);});
  const response=await page.goto(preview);
  expect(await response.text()).not.toContain('First line');
  expect(fields).toHaveLength(0);
  await page.locator('tr.record-row').last().locator('[data-list-field=payload] [data-deferred-url]').click();
  const expanded=page.locator('.deferred-value');
  await expect(expanded).toContainText('<img src=x onerror=alert(1)>');
  await expect(expanded.locator('img')).toHaveCount(0);
  await expanded.locator('summary').click();
  await expanded.locator('summary').click();
  expect(fields).toHaveLength(1);
});

test('same document pagination, ordering, search, filters, history and inline controls', async ({page})=>{
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  await login(page);
  await page.goto(preview+'?limit=1');
  await shell(page).evaluate(n=>n.dataset.initial='yes');
  await page.getByText('Next →',{exact:true}).click();
  await expect(page.locator('tr.record-row')).toContainText('Unsafe URL');
  await expect(shell(page)).toHaveAttribute('data-initial','yes');
  await expect(page).toHaveURL(/page=2/);
  await page.goBack();
  await expect(page.locator('tr.record-row')).toContainText('Value controls');
  await page.goForward();
  await expect(page.locator('tr.record-row')).toContainText('Unsafe URL');
  await page.locator('thead a').first().click();
  await expect(page.locator('th[aria-sort]')).toHaveAttribute('aria-sort','ascending');
  await expect(page.locator('tr.record-row')).toContainText('Value controls');
  const search=page.locator('#search');
  await search.fill('Unsafe');
  await search.press('Enter');
  await expect(page.locator('tr.record-row')).toContainText('Unsafe URL');
  await expect(search).toBeFocused();
  await page.locator('.active-filters a').first().click();
  await expect(search).toHaveValue('');
  await page.locator('[data-filter-add]').click();
  await page.locator('#filter-editor [data-field="f.title"]').click();
  await page.locator('#filter-value-0').fill('Unsafe');
  await page.getByRole('button',{name:'Apply filter',exact:true}).click();
  await expect(page.locator('tr.record-row')).toContainText('Unsafe URL');
  await expect(page.locator('.filter-condition')).toHaveCount(1);
  await expect(page.locator('.export-form input[name="f.title.icontains"]')).toHaveValue('Unsafe');
  await page.locator('[data-bulk-all]').check();
  await expect(page.locator('[data-bulk-key]')).toBeChecked();
  await page.locator('[data-inline-endpoint]').first().click();
  await expect(page.locator('[data-inline-control] input')).toHaveValue('Unsafe URL');
  await page.locator('[data-inline-cancel]').click();
  await page.locator('[data-list-field=body] [data-deferred-url]').click();
  await expect(page.locator('.deferred-value')).toContainText('<script>alert(1)</script>');
  await expect(shell(page)).toHaveAttribute('data-initial','yes');
  expect(errors).toEqual([]);
});

test('partial cursor navigation keeps return links and clears stale selections',async ({page})=>{
  await login(page);
  await page.goto(root+'entries/?limit=1');
  await shell(page).evaluate(n=>n.dataset.initial='yes');
  await page.locator('[data-bulk-key]').check();
  await page.getByText('Next →',{exact:true}).click();
  await expect(page).toHaveURL(/after=/);
  await expect(page.locator('[data-bulk-key]')).not.toBeChecked();
  const target=new URL(await page.locator('.record-row-link').first().getAttribute('href'), page.url());
  expect(target.searchParams.get('return_to')).toContain('after=');
  await page.getByText('← Previous',{exact:true}).click();
  await expect(page).toHaveURL(/before=/);
  await expect(shell(page)).toHaveAttribute('data-initial','yes');
});

test('obsolete fragment responses cannot replace a newer search',async ({page})=>{
  await login(page);
  await page.goto(preview);
  let release;
  const wait = new Promise(resolve=>{release=resolve;});
  await page.route(/q=Unsafe/, async route=>{await wait; await route.continue().catch(()=>{});});
  const first=page.waitForRequest(/q=Unsafe/);
  const search=page.locator('#search');
  await search.fill('Unsafe');
  await search.press('Enter');
  await first;
  await search.fill('Value');
  await search.press('Enter');
  await expect(page).toHaveURL(/q=Value/);
  release();
  await expect(page.locator('tr.record-row')).toHaveCount(1);
  await expect(page.locator('tr.record-row')).toContainText('Value controls');
});

test('ordinary links and forms work with scripts disabled',async ({browser,baseURL})=>{
  const page=await browser.newPage({baseURL,javaScriptEnabled:false});
  try {
    await login(page);
    await page.goto(preview+'?limit=1');
    await page.getByText('Next →',{exact:true}).click();
    await expect(page.locator('tr.record-row')).toContainText('Unsafe URL');
    await page.locator('[data-list-field=body] [data-deferred-url]').click();
    await expect(page).toHaveURL(/return_to=/);
  } finally {await page.close();}
});

test('a gateway timeout keeps the previous page without retrying the sort',async ({page})=>{
  await login(page);
  await page.goto(preview);
  await shell(page).evaluate(n=>n.dataset.initial='yes');
  let requests=0;
  await page.route(/sort=id/,async route=>{
    requests++;
    await route.fulfill({status:504,contentType:'text/html',body:'<h1>Gateway timeout</h1>'});
  });
  await page.locator('thead a').first().click();
  await expect(page.locator('[data-list-error]')).toBeVisible();
  expect(requests).toBe(1);
  expect(new URL(page.url()).search).toBe('');
  await expect(page.locator('tr.record-row')).toHaveCount(2);
  await page.locator('thead a').nth(1).click();
  await expect(page).toHaveURL(/sort=title/);
  await expect(page.locator('[data-list-error]')).toBeHidden();
  await expect(shell(page)).toHaveAttribute('data-initial','yes');
});
