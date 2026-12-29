import assert from 'node:assert/strict';
import {hash} from 'node:crypto';
import {once} from 'node:events';
import {access, readFile, readdir} from 'node:fs/promises';
import {createServer} from 'node:http';
import {extname} from 'node:path';
import {after, before, test} from 'node:test';
import {chromium, expect} from '@playwright/test';
import guides from './guides.json' with {type: 'json'};

const dist = new URL('./dist/', import.meta.url);
const types = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript',
  '.css': 'text/css', '.json': 'application/json', '.woff2': 'font/woff2',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.webp': 'image/webp',
};
const server = createServer(async (req, res) => {
  try {
    const path = new URL(req.url, 'http://localhost').pathname;
    const file = new URL('.' + path + (path.endsWith('/') ? 'index.html' : ''), dist);
    if (!file.href.startsWith(dist.href)) return res.writeHead(404).end();
    const data = await readFile(file);
    res.setHeader('Content-Type', types[extname(file.pathname)] || 'application/octet-stream');
    res.end(data);
  } catch {
    res.writeHead(404).end();
  }
});

let browser, baseURL;
before(async () => {
  await access(new URL('index.html', dist));
  await once(server.listen(0, '127.0.0.1'), 'listening');
  baseURL = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch({executablePath: process.env.QUITE_ADMIN_BROWSER_EXECUTABLE});
});
after(async () => {
  await browser?.close();
  server.close();
});

async function openDemo(page, link, lang) {
  await expect(link).toHaveJSProperty('href', `${baseURL}/demo/${lang}.html`);
  const popup = await link.getAttribute('target') === '_blank' ? page.waitForEvent('popup') : null;
  await link.click();
  const demo = popup ? await popup : page;
  await expect(demo.locator('[data-dashboard]')).toBeVisible();
  await expect(demo.locator('html')).toHaveAttribute('lang', lang);
  await expect(demo.locator('#demo-login, #demo-logout, .profile-signout')).toHaveCount(0);
  await expect(demo.locator('[data-tour-consent]')).toBeVisible();
}

const home = {en: '/', ru: '/ru/home.html'};
test('the published tree excludes build metadata, dotfiles, logs and source maps', async () => {
  const paths = await readdir(dist, {recursive: true});
  assert.ok(paths.includes('.nojekyll'));
  assert.deepEqual(paths.filter(path => path !== '.nojekyll' &&
    (path.split(/[\\/]/).some(part => part.startsWith('.')) || /\.(log|map)$/i.test(path))), []);
});

test('each preview references the current site assets after a rebuild', async () => {
  for (const [page, names] of [
    ['index.html', ['main.css', 'main.js']],
    ['ru/home.html', ['main.css', 'main.js']],
    ['en/index.html', ['guides.css', 'guides.js']],
    ...['index', 'en', 'ru'].map(name => [`demo/${name}.html`, ['demo/app.js', 'demo/entry.css']]),
    ['demo/app.js', ['demo/jobs.mjs', 'demo/entry.js']],
  ]) {
    const source = await readFile(new URL(page, dist), 'utf8');
    for (const name of names) {
      const body = await readFile(new URL(name, dist));
      const expected = name.split('/').pop() + '?v=' + hash('sha256', body).slice(0, 12);
      assert.ok(source.includes(expected), page + ' must reference ' + expected);
    }
  }
});

for (const [lang, path] of Object.entries(home)) {
  const other = lang === 'en' ? 'ru' : 'en';
  for (const width of [1440, 390]) {
    test(`${lang} home at ${width}px opens the guides and interactive demo`, async t => {
      const page = await browser.newPage({baseURL, viewport: {width, height: 900}});
      t.after(() => page.close());
      await page.goto(path);
      await page.evaluate(() => document.fonts.ready);
      await expect(page.locator('html')).toHaveAttribute('lang', lang);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

      await expect(page.locator('.community .button')).toHaveAttribute('href', 'https://github.com/lyova24/quite-admin');
      await expect(page.locator('.community p a')).toHaveAttribute('href', 'https://github.com/lyova24/quite-admin/issues');

      const buttons = page.locator('#preview button[aria-pressed]');
      const image = page.locator('#preview img');
      await expect(buttons).toHaveCount(4);
      const sources = new Set();
      for (const button of await buttons.all()) {
        await button.click();
        await expect(button).toHaveAttribute('aria-pressed', 'true');
        await expect(page.locator('#preview button[aria-pressed=true]')).toHaveCount(1);
        await image.evaluate(img => img.decode());
        sources.add(await image.getAttribute('src'));
      }
      assert.equal(sources.size, 4);

      await page.locator(`header a[hreflang="${other}"]`).click();
      await expect(page).toHaveURL(home[other]);
      await page.goBack();
      const actions = page.locator('.hero .choices a');
      await expect(actions).toHaveCount(2);
      await actions.nth(1).click();
      await expect(page).toHaveURL(`/${lang}/quickstart.html`);
      await page.goBack();
      await openDemo(page, actions.first(), lang);
    });
  }

  test(`${lang} Diplodoc retains guide metadata and opens the localized demo`, async t => {
    const page = await browser.newPage({baseURL});
    t.after(() => page.close());
    const path = `/${lang}/index.html`;
    await page.goto(path);
    await expect(page.locator('body.dc-root_document-page')).toBeVisible();
    await expect(page).toHaveTitle(`${guides[lang].index.title} | quite-admin`);
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute('href', 'https://quiteadmin.pro' + path);
    const start = page.locator('[data-html-id="main"] table').first();
    const links = start.getByRole('link');
    await expect(links).toHaveCount(2);
    await links.nth(1).click();
    await expect(page).toHaveURL(`/${lang}/quickstart.html`);
    await page.goBack();
    await openDemo(page, links.first(), lang);
  });
}

// Parse only the published head. No client-side updates or redirects can change these values.
async function staticHead(page, path) {
  const html = await readFile(new URL(path === '/' ? 'index.html' : path.slice(1), dist), 'utf8');
  return page.evaluate(source => {
    const doc = new DOMParser().parseFromString(source, 'text/html');
    const all = selector => [...doc.head.querySelectorAll(selector)];
    const meta = {};
    for (const tag of all('meta[name], meta[property]')) {
      const key = tag.name || tag.getAttribute('property');
      if (Object.hasOwn(meta, key)) throw new Error(`${doc.title}: duplicate ${key}`);
      meta[key] = tag.content;
    }
    return {
      lang: doc.documentElement.lang,
      titles: all('title').map(tag => tag.textContent),
      canonical: all('link[rel=canonical]').map(tag => tag.getAttribute('href')),
      alternate: all('link[rel=alternate]').map(tag => [tag.hreflang, tag.getAttribute('href')]),
      base: doc.querySelector('base')?.getAttribute('href') || '',
      icons: all('link[rel="icon"], link[rel="apple-touch-icon"]').map(tag => [tag.rel, tag.getAttribute('href')]),
      meta,
      schema: all('script[type="application/ld+json"]').map(tag => JSON.parse(tag.textContent)),
      csp: doc.querySelector('meta[http-equiv="Content-Security-Policy" i]')?.content,
    };
  }, html.split('</head>')[0] + '</head>');
}

test('social cards and app icons have the advertised dimensions', async () => {
  for (const [file, width, height] of [
    ['assets/social-en.png', 1200, 630], ['assets/social-ru.png', 1200, 630],
    ['favicon-96x96.png', 96, 96], ['apple-touch-icon.png', 180, 180],
  ]) {
    const bytes = await readFile(new URL(file, dist));
    assert.equal(bytes.toString('hex', 0, 8), '89504e470d0a1a0a', file);
    assert.deepEqual([bytes.readUInt32BE(16), bytes.readUInt32BE(20)], [width, height], file);
  }
  await access(new URL('logo.svg', dist));
});

const origin = 'https://quiteadmin.pro';
const locale = {en: 'en_US', ru: 'ru_RU'};

function checkSharing(head, lang, url, article) {
  const {meta, titles: [title]} = head;
  const base = new URL(head.base, url);
  const icons = head.icons.map(([rel, href]) => [rel, new URL(href, base).href]);
  for (const file of ['logo.svg', 'favicon-96x96.png', 'apple-touch-icon.png']) {
    const relation = file === 'apple-touch-icon.png' ? 'apple-touch-icon' : 'icon';
    assert.ok(icons.some(([rel, href]) => rel === relation && href === origin + '/' + file), `${url}: ${file}`);
  }
  const image = `${origin}/assets/social-${lang}.png`;
  assert.ok(meta['og:image:alt']?.trim(), url);
  const sharing = {
    'og:type': article ? 'article' : 'website', 'og:site_name': 'quite-admin',
    'og:url': url, 'og:title': title, 'og:description': meta.description,
    'og:locale': locale[lang], 'og:locale:alternate': locale[lang === 'en' ? 'ru' : 'en'],
    'og:image': image, 'og:image:type': 'image/png', 'og:image:width': '1200', 'og:image:height': '630',
    'twitter:card': 'summary_large_image', 'twitter:title': title, 'twitter:description': meta.description,
    'twitter:image': image, 'twitter:image:alt': meta['og:image:alt'],
  };
  for (const [key, value] of Object.entries(sharing)) assert.equal(meta[key], value, `${url}: ${key}`);
}

function checkSchema(head, lang, url, slug) {
  assert.equal(head.schema.length, 1, url);
  const [schema] = head.schema;
  assert.equal(schema['@context'], 'https://schema.org', url);
  assert.equal(schema.inLanguage, lang, url);
  assert.equal(schema['@type'], !slug ? 'WebSite' : slug === 'index' ? 'CollectionPage' : 'TechArticle', url);
  if (!slug) return;
  assert.equal(schema.url, url);
  const {breadcrumb} = slug === 'index' ? schema : schema.mainEntityOfPage;
  assert.equal(breadcrumb['@type'], 'BreadcrumbList', url);
  const crumbs = breadcrumb.itemListElement;
  const trail = [origin + home[lang], `${origin}/${lang}/index.html`];
  if (slug !== 'index') trail.push(url);
  assert.deepEqual(crumbs.map(item => item.item), trail, url);
  assert.ok(crumbs.every((item, i) =>
    item['@type'] === 'ListItem' && item.position === i + 1 && item.name?.trim()), url);
}

test('localized pages have unique static search and sharing metadata and only indexable URLs in the sitemap', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const sitemap = await readFile(new URL('sitemap.xml', dist), 'utf8');
  const locations = [...sitemap.matchAll(/<loc>(.*?)<\/loc>/g)].map(match => match[1]);
  const expected = [];
  const titles = new Set(), descriptions = new Set();
  for (const lang of Object.keys(home)) {
    const redirect = await staticHead(page, `/${lang}/first-app.html`);
    assert.deepEqual(redirect.canonical, [`${origin}/${lang}/quickstart.html`]);
    for (const slug of [null, ...Object.keys(guides[lang]), 'demo']) {
      const demo = slug === 'demo';
      const path = code => demo ? `/demo/${code}.html` : slug ? `/${code}/${slug}.html` : home[code];
      const url = origin + path(lang);
      const head = await staticHead(page, path(lang));
      const {meta, titles: [title]} = head;
      assert.equal(head.lang, lang, url);
      assert.equal(head.titles.length, 1, url);
      for (const [set, value] of [[titles, title], [descriptions, meta.description]]) {
        assert.ok(value?.trim() && !set.has(value), `${url}: missing or duplicate title or description`);
        set.add(value);
      }
      assert.deepEqual(head.canonical, [url], url);
      assert.deepEqual(head.alternate.sort(), [
        ['en', origin + path('en')], ['ru', origin + path('ru')], ['x-default', origin + path('en')],
      ], url);
      checkSharing(head, lang, url, !demo && slug && slug !== 'index');
      if (demo) {
        assert.match(meta.robots, /\bnoindex\b/, url);
        assert.match(head.csp, /script-src 'self'; style-src 'self' 'report-sample'/, url);
        continue;
      }
      expected.push(url);
      assert.doesNotMatch(meta.robots || '', /\b(noindex|none)\b/, url);
      checkSchema(head, lang, url, slug);
    }
  }
  assert.deepEqual(locations.sort(), expected.sort());
  assert.ok((await readFile(new URL('robots.txt', dist), 'utf8')).includes('Sitemap: ' + origin + '/sitemap.xml'));
  const legacy = await staticHead(page, '/demo/index.html');
  assert.deepEqual(legacy.canonical, [origin + '/demo/en.html']);
  assert.match(legacy.meta.robots, /\bnoindex\b/);
  assert.match(legacy.csp, /script-src 'self'; style-src 'self' 'report-sample'/);
});

for (const [lang, path] of Object.entries(home)) {
  test(`${lang} install options, copy and localized adapter anchors`, async t => {
    const page = await browser.newPage({baseURL});
    t.after(() => page.close());
    // Avoid reading or changing the user's clipboard.
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'clipboard', {value: {writeText: text => { window.copied = text; }}});
    });
    await page.goto(path);
    await expect(page.locator('#command')).toHaveText("pip install 'quite-admin[sqlalchemy,fastapi]'");
    const select = name => page.getByRole('radio', {name, exact: true}).check();
    await select('Poetry');
    await expect(page.locator('#command')).toHaveText("poetry add 'quite-admin[sqlalchemy,fastapi]'");
    await select('Litestar');
    const rows = [
      ['SQLAlchemy', 'sqlalchemy'], ['SQLModel', 'sqlmodel'], ['Tortoise ORM', 'tortoise'],
      ['Peewee', 'peewee'], ['SQL reflection', 'sqlalchemy'],
    ];
    for (const [name, extra] of rows) {
      await select(name);
      for (const [manager, prefix] of [['pip', 'pip install'], ['uv', 'uv add'], ['Poetry', 'poetry add']]) {
        await select(manager);
        const command = `${prefix} 'quite-admin[${extra},litestar]'`;
        await expect(page.locator('#command')).toHaveText(command);
        await page.locator('#copy').click();
        assert.equal(await page.evaluate(() => window.copied), command);
      }
      const url = new URL(await page.locator('#setup-guide').evaluate(a => a.href));
      assert.equal(url.pathname, `/${lang}/${name === 'SQLAlchemy' ? 'quickstart' : 'integration'}.html`);
      const html = await (await page.request.get(url.pathname)).text();
      if (name !== 'SQLAlchemy') assert.ok(url.hash && html.includes(`id="${url.hash.slice(1)}"`));
    }
  });

  test(`${lang} mobile guide search opens matches and the logo returns to the landing page`, async t => {
    const page = await browser.newPage({baseURL, viewport: {width: 390, height: 844}});
    t.after(() => page.close());
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('/' + lang + '/quickstart.html');
    await expect(page.locator('[data-html-id="main"]')).toBeVisible();
    await page.locator('#guide-search-open').click();
    const field = page.getByRole('searchbox');
    await field.fill('xyz-no-such-topic');
    await expect(page.locator('#guide-search [role=status]')).toBeVisible();
    await field.press('Escape');
    await page.keyboard.press('Control+k');
    await field.fill('GINO');
    await field.press('Enter');
    await expect(page).toHaveURL('/' + lang + '/gino.html');
    await page.locator('a.pc-logo').first().click();
    await expect(page).toHaveURL(path);
    assert.deepEqual(errors, []);
  });
}

test('demo opens directly, including deep links and reloads, without a login session', async t => {
  const page = await browser.newPage({baseURL});
  t.after(() => page.close());
  const methods = new Set();
  page.on('request', request => methods.add(request.method()));
  await page.goto('/demo/?lang=en');
  await page.getByRole('button', {name: 'Not now', exact: true}).click();
  await expect(page.locator('.home .demo-home')).toBeVisible();
  await page.goto('/demo/?lang=en#/models/products/');
  await expect(page).toHaveURL('/demo/en.html#/models/products/');
  await expect(page.locator('body.listing-page')).toBeVisible();
  await page.reload();
  await expect(page.locator('body.listing-page')).toBeVisible();
  assert.equal(await page.evaluate(() => sessionStorage.getItem('quite-admin-demo-login')), null);
  await page.locator('[data-profile-toggle]').click();
  const menu = page.locator('[data-profile-popover]');
  await expect(menu.locator('form')).toHaveCount(0);
  await menu.locator('.demo-home').click();
  await expect(page).toHaveURL('/');
  await page.goto('/demo/?lang=ru#/models/products/');
  await expect(page).toHaveURL('/demo/ru.html#/models/products/');
  await expect(page.locator('html')).toHaveAttribute('lang', 'ru');
  await expect(page.locator('body.listing-page')).toBeVisible();
  await page.locator('[data-profile-toggle]').click();
  await menu.locator('a[hreflang="en"]').click();
  await expect(page).toHaveURL('/demo/en.html#/models/products/');
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  await expect(page.locator('body.listing-page')).toBeVisible();
  assert.deepEqual([...methods], ['GET']);
});

for (const lang of Object.keys(home)) {
  test(`${lang} onboarding distinguishes the public demo from Python sign-in`, async t => {
    const page = await browser.newPage({baseURL});
    t.after(() => page.close());
    for (const slug of ['index', 'browser-demo', 'interface-tour']) {
      await page.goto(`/${lang}/${slug}.html`);
      const article = page.locator('[data-html-id="main"]');
      await expect(article.locator(`a[href$="demo/${lang}.html"]`).first()).toBeVisible();
      const text = await article.innerText();
      assert.ok(!/admin\s*\/\s*admin/i.test(text), slug);
      if (slug === 'browser-demo') assert.ok(text.includes(lang === 'ru' ? 'Сразу откроется' : 'go straight'));
    }
    await page.goto(`/${lang}/first-app.html`);
    await expect(page).toHaveURL(`/${lang}/quickstart.html`);
    await expect(page.locator('[data-html-id="main"]')).toContainText('QUITE_ADMIN_PASSWORD');
    await expect(page.locator('a[href*="first-app.html"]')).toHaveCount(0);
  });
}

for (const [lang, path] of Object.entries(home)) {
  test(`${lang} benchmark matches the published samples at both page sizes without JavaScript`, async t => {
    const page = await browser.newPage({baseURL, javaScriptEnabled: false});
    t.after(() => page.close());
    await page.goto(path);
    await page.locator('header a[href="#benchmark"]').click();
    const block = page.locator('#benchmark');
    const data = await (await page.request.get('/benchmark.json')).json();
    assert.equal(data.records, 10_000_000);
    assert.equal(data.samples, 30);
    const intro = block.locator('.bench-intro');
    await expect(intro.locator('#bench-title')).toHaveText(lang === 'ru' ? 'Легче и быстрее' : 'Lighter and faster');
    await expect(intro.locator('p')).toContainText(lang === 'ru' ? /медиан/i : /median/i);
    const records = data.records.toLocaleString(lang);
    const runs = String(data.samples);
    await expect(intro).not.toContainText(records);
    await expect(intro).not.toContainText(runs);
    for (const [i, size] of ['25', '100'].entries()) {
      if (i) await page.setViewportSize({width: 320, height: 812});
      await block.locator(`input[value="${size}"]`).check();
      const table = block.locator('table:visible');
      await expect(table).toHaveCount(1);
      await expect(table).toHaveAttribute('data-size', size);
      await expect(table.locator('tbody tr')).toHaveCount(3);
      for (const [name, samples] of Object.entries(data.results[size])) {
        const href = `https://pypi.org/project/${name}/${data.versions[name]}/`;
        const row = table.locator('tr').filter({has: page.locator(`a[href="${href}"]`)});
        const expected = data.columns.map((_, column) => {
          const values = samples.map(sample => sample[column]).sort((a, b) => a - b);
          const median = (values[14] + values[15]) / 2;
          const unit = (lang === 'ru' ? [' мс', ' КБ', ''] : [' ms', ' kB', ''])[column];
          const n = column === 1 ? median / 1000 : median;
          return n.toLocaleString(lang, {maximumFractionDigits: column === 0 ? 1 : 0}) + unit;
        });
        await expect(row.locator('td')).toHaveText(expected);
      }
    }
    await block.locator('summary').click();
    const method = block.locator('details[open]');
    await expect(method).toContainText(records);
    await expect(method).toContainText(runs);
    for (const filename of ['benchmark.json', 'benchmark.py']) {
      const link = block.locator(`a[href$="${filename}"]`);
      await expect(link).toBeVisible();
      await expect(link).toHaveJSProperty('href', baseURL + '/' + filename);
      assert.ok((await page.request.get('/' + filename)).ok());
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  });

  test(`${lang} FAQ opens on mobile and links to the relevant local guides`, async t => {
    const page = await browser.newPage({baseURL, viewport: {width: 360, height: 800}});
    t.after(() => page.close());
    await page.goto(path + '#faq');
    const questions = page.locator('#faq details');
    const guides = ['quickstart', 'integration', 'authentication', 'extensions', 'custom-pages'];
    await expect(questions).toHaveCount(guides.length);
    for (const [i, slug] of guides.entries()) {
      const item = questions.nth(i);
      await item.locator('summary').click();
      const answer = item.locator('p');
      await expect(answer).toBeVisible();
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const link = answer.locator('a');
      const url = new URL(await link.evaluate(a => a.href));
      assert.equal(url.origin, baseURL);
      assert.equal(url.pathname, `/${lang}/${slug}.html`);
      await link.click();
      await expect(page).toHaveURL(url.href);
      const main = page.locator('[data-html-id="main"]');
      await expect(main).toBeVisible();
      if (url.hash) await expect(main.locator(url.hash)).toBeVisible();
      await page.goBack();
    }
  });
}
