import assert from 'node:assert/strict';
import {hash} from 'node:crypto';
import {access, copyFile, cp, mkdir, readFile, readdir, rm, writeFile} from 'node:fs/promises';
import {basename} from 'node:path';
import {content} from './content.mjs';
import {demoApp} from './demo.mjs';
import {demoContent, demoPage, demoPaths} from './demo-pages.mjs';
import guides from './guides.json' with {type: 'json'};
import {home, homePaths} from './home.mjs';
import {escapeHtml, metadata, origin} from './metadata.mjs';

const languages = Object.keys(homePaths);
const input = new URL('../build/docs/', import.meta.url);
const dist = new URL('./dist/', import.meta.url);
const file = path => new URL(path, dist);
const read = path => readFile(file(path), 'utf8');
const write = (path, text) => writeFile(file(path), text);
const sitemap = new Set();

// Keep cached files across builds until their content actually changes.
async function versionAssets(source, names, base = '') {
  for (const name of names) {
    const revision = hash('sha256', await read(base + name)).slice(0, 12);
    source = source.replaceAll(name, name + '?v=' + revision);
  }
  return source;
}

function guideSearch(lang) {
  const ru = lang === 'ru';
  const label = ru ? 'Поиск по руководствам' : 'Find a guide';
  const links = Object.entries(guides[lang]).map(([slug, guide]) =>
    `<a href="${lang}/${slug}.html"><strong>${escapeHtml(guide.title)}</strong> <span>${escapeHtml(guide.description)}</span></a>`);
  return `<div data-nosnippet><button id="guide-search-open" hidden aria-label="${label}" aria-haspopup="dialog">
    <span><svg width="17" height="17" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>
    </svg>${label}</span><kbd>Ctrl / ⌘ K</kbd>
  </button>
  <dialog id="guide-search" aria-label="${label}">
    <header>
      <input type="text" role="searchbox" aria-label="${label}" placeholder="${label}" autocomplete="off" autofocus>
      <button aria-label="${ru ? 'Закрыть' : 'Close'}">×</button>
    </header>
    <nav aria-label="${ru ? 'Руководства' : 'Guides'}">
      ${links.join('\n      ')}
    </nav>
    <p hidden role="status">${ru ? 'Ничего не найдено. Попробуйте другое слово.' : 'No results. Try a different keyword.'}</p>
  </dialog></div>`;
}

async function prepareGuides(lang) {
  const entries = (await readdir(file(lang), {recursive: true})).filter(path => path.endsWith('.html'));
  // Diplodoc also emits the legacy redirect. Only guides belong in search and the sitemap.
  const redirect = await read(lang + '/first-app.html');
  assert.ok(redirect.includes(`http-equiv="refresh" content="0; url=${lang}/quickstart.html"`));
  const target = origin + lang + '/quickstart.html';
  const redirectTitle = lang === 'ru' ? 'Подключение админки' : 'Connect your app';
  await write(lang + '/first-app.html', redirect.replace(/<title>.*?<\/title>/,
    `<title>${redirectTitle} | quite-admin</title>\n        <link rel="canonical" href="${target}">`));
  const keys = entries.filter(path => path !== 'first-app.html').map(path => path.slice(0, -5)).sort();
  assert.deepEqual(keys, Object.keys(guides[lang]).sort(), `${lang}: check guides.json against Diplodoc output`);
  for (const field of ['title', 'description']) {
    assert.equal(new Set(keys.map(key => guides[lang][key][field])).size, keys.length, `${lang}: duplicate ${field}`);
  }

  // The viewer hydrates its navigation from toc.js. Keep its logo and static HTML in sync.
  const logo = {text: 'quite-admin', url: homePaths[lang] || './'};
  const toc = await read(lang + '/toc.js');
  const prefix = 'window.__DATA__.data.toc = ';
  assert.ok(toc.startsWith(prefix), 'Unexpected Diplodoc TOC format');
  const tree = JSON.parse(toc.slice(prefix.length).trim().replace(/;$/, ''));
  tree.navigation.logo = logo;
  await write(lang + '/toc.js', prefix + JSON.stringify(tree) + ';\n');

  const search = guideSearch(lang);
  const support = await versionAssets('<link rel="stylesheet" href="guides.css">\n    <script defer src="guides.js"></script>', ['guides.css', 'guides.js']);
  for (const key of keys) {
    const paths = Object.fromEntries(languages.map(code => [code, code + '/' + key + '.html']));
    const page = paths[lang];
    let html = await read(page);
    assert.ok(html.includes('id="diplodoc-state"'), page);
    // Keep the relative URLs inside diplodoc-state. The language switcher needs them.
    sitemap.add(origin + page);
    const head = metadata(lang, paths, guides[lang][key], key === 'index' ? 'guide-index' : 'guide');
    html = html.replace(/<head>[\s\S]*?<\/head>/, original => original
      .replace(/\s*<link rel="(?:canonical|alternate)"[^>]*>/g, '')
      .replace(/<title>.*?<\/title>/, () => head)
      .replace('</head>', support + '\n    </head>'));
    html = html.replace('</body>', () => search + '\n</body>');
    html = html.replace('class="pc-logo pc-desktop-navigation__logo" href="/"><span class="pc-logo__text"></span>',
      `class="pc-logo pc-desktop-navigation__logo" href="${logo.url}" title="quite-admin"><span class="pc-logo__text">quite-admin</span>`);
    // Let visitors reach the starting points without downloading the README banner.
    if (key === 'index') html = html.replace(/<p><img src="assets\/banner\.png"[^>]*><\/p>/, '');
    // Diplodoc resolves document links relative to its site-wide <base>.
    for (const url of [origin + demoPaths[lang], origin + 'demo/', 'https://lyova24.github.io/quite-admin/demo/']) {
      html = html.replaceAll(`href="${url}"`, `href="${demoPaths[lang]}"`);
    }
    assert.equal(html.match(/rel="canonical"/g)?.length, 1, page);
    assert.equal(html.match(/rel="alternate"/g)?.length, 3, page);
    assert.ok(html.includes(head), page);
    await write(page, html);
  }
}

// Assemble the Pages artifact separately so demo tests can still use the original build.
for (const path of ['en/index.html', 'ru/index.html', 'demo/app.js', 'demo/seed.json']) {
  await access(new URL(path, input));
}
await rm(dist, {recursive: true, force: true});
await mkdir(dist, {recursive: true});
const publicFiles = {recursive: true, filter: path => !/^\.|\.(log|map)$/i.test(basename(path))};
for (const name of [...languages, 'assets', '_assets', '_bundle', 'demo']) {
  await cp(new URL(name, input), file(name), publicFiles);
}
await cp(new URL('./public/', import.meta.url), dist, publicFiles);
await copyFile(new URL('.nojekyll', input), file('.nojekyll'));
await copyFile(file('demo/logo.svg'), file('logo.svg'));

for (const lang of languages) {
  await prepareGuides(lang);
  sitemap.add(origin + homePaths[lang]);
  const html = home(lang, metadata(lang, homePaths, content[lang], 'home'));
  await write(homePaths[lang] || 'index.html', await versionAssets(html, ['main.css', 'main.js']));
}

const demo = await read('demo/index.html');
assert.ok(demo.includes('type="module" src="./app.js"'), 'Unexpected demo entry point');
await write('demo/jobs.mjs', (await read('demo/jobs.mjs')).replace('signed-in demo tab', 'demo tab'));
const app = demoApp(await read('demo/app.js'));
await write('demo/app.js', await versionAssets(app, ['entry.js', 'jobs.mjs'], 'demo/'));
for (const lang of languages) {
  const head = metadata(lang, demoPaths, demoContent[lang], 'demo');
  const html = demoPage(demo, lang, head);
  await write(demoPaths[lang], await versionAssets(html, ['app.js', 'entry.css'], 'demo/'));
}
await copyFile(file(demoPaths.en), file('demo/index.html'));

for (const path of Object.values(homePaths)) {
  const html = await read(path || 'index.html');
  for (const [, href] of html.matchAll(/\b(?:href|src|data-guide)="([^"]+)"/g)) {
    if (href.startsWith('https://')) continue;
    const target = new URL(href, file(path));
    await access(target);
    if (target.hash) {
      const source = href.startsWith('#') ? html : await readFile(target, 'utf8');
      assert.ok(source.includes(`id="${target.hash.slice(1)}"`), `Broken anchor: ${href}`);
    }
  }
}

await write('robots.txt', `User-agent: *\nAllow: /\n\nSitemap: ${origin}sitemap.xml\n`);
await write('sitemap.xml', `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${[...sitemap].sort().map(url => `  <url><loc>${escapeHtml(url)}</loc></url>`).join('\n')}
</urlset>
`);
console.log(`Built ${sitemap.size} pages and the standalone demo in site/dist/.`);
