import {content} from './content.mjs';
import {benchmark} from './benchmark.mjs';
import {demoPaths} from './demo-pages.mjs';

export const homePaths = {en: '', ru: 'ru/home.html'};
export const repository = 'https://github.com/lyova24/quite-admin';

const paths = {
  docs: 'M12 5C9 3 6 3 2 4v15c4-1 7-1 10 1 3-2 6-2 10-1V4c-4-1-7-1-10 1Zm0 0v15',
  globe: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M2 12h20M12 2c-5 5-5 15 0 20 5-5 5-15 0-20Z',
  play: 'M6 4.7a1.4 1.4 0 0 1 2.1-1.2l12 7.3a1.4 1.4 0 0 1 0 2.4l-12 7.3A1.4 1.4 0 0 1 6 19.3Z',
  arrow: 'M4 12h16m-7-7 7 7-7 7',
  external: 'M6 18 18 6M6 6h12v12',
  products: 'M3 5q0-2 2-2h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2ZM3 9h18M3 15h18M9 9v12',
  relationships: 'M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.8 1.8M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.8-1.8',
  history: 'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2',
  schema: 'M9 2h6v5H9ZM2 17h6v5H2Zm14 0h6v5h-6ZM12 7v5M5 17v-5h14v5',
  shield: 'M12 2 3.5 5.5V12q0 6 8.5 10 8.5-4 8.5-10V5.5ZM8.5 12l2.2 2.2 4.8-5',
  file: 'M5 2h10l5 5v15H5Zm10 0v5h5m-11 5h7m-7 5h5',
  puzzle: 'M9 4a3 3 0 1 1 6 0h5v5a3 3 0 1 1 0 6v5h-6a3 3 0 1 0-6 0H3v-6a3 3 0 1 0 0-6V4Z',
  copy: 'M9 9h12v12H9ZM15 5V3H3v12h2',
};

function icon(name) {
  return `<svg width="20" height="20" viewBox="0 0 24 24" fill="${name === 'play' ? 'currentColor' : 'none'}"
    stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
}

const githubMark = `<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
  <path d="M12 .7a11.6 11.6 0 0 0-3.7 22.6c.6.1.8-.2.8-.6v-2.2c-3.3.7-4-1.4-4-1.4-.5-1.3-1.3-1.7-1.3-1.7-1.1-.7.1-.7.1-.7 1.2.1 1.9 1.3 1.9 1.3 1 1.8 2.8 1.3 3.4 1 .1-.7.4-1.2.8-1.5-2.6-.3-5.4-1.3-5.4-5.8 0-1.3.5-2.3 1.2-3.2-.1-.3-.5-1.5.1-3.1 0 0 1-.3 3.3 1.2a11 11 0 0 1 5.8 0c2.2-1.5 3.2-1.2 3.2-1.2.7 1.6.3 2.8.2 3.1a4.7 4.7 0 0 1 1.2 3.2c0 4.5-2.8 5.5-5.4 5.8.4.4.8 1.1.8 2.2v3c0 .4.2.7.8.6A11.6 11.6 0 0 0 12 .7Z"/>
</svg>`;

export function home(lang, head) {
  const t = content[lang];
  const root = lang === 'ru' ? '../' : './';
  const other = lang === 'ru' ? 'en' : 'ru';
  const docs = root + lang + '/';
  const screenshot = name => root + 'assets/screenshots/preview-' + name + '.png';
  const choices = (group, values) => `<fieldset class="${group}"><legend>${t[group]}</legend>
    ${values.map(([value, name, section], i) => `<label><input type="radio" name="${group}" value="${value}"
      ${i === 0 ? 'checked' : ''} ${section ? 'data-guide="' + docs + 'integration.html#' + section + '"' : ''}><span>${name}</span></label>`).join('')}
  </fieldset>`;
  const ru = lang === 'ru';
  const brand = `<a class="brand" href="${root}${homePaths[lang]}"><img src="${root}logo.svg" width="32" height="32" alt="">quite-admin</a>`;
  const locale = `<a class="locale" lang="${other}" hreflang="${other}" href="${root}${homePaths[other]}" aria-label="${other === 'ru' ? 'Русский' : 'English'}">${icon('globe')}${other.toUpperCase()}</a>`;
  const guide = slug => docs + slug.replace(/(?=#|$)/, '.html');
  const highlights = t.highlights.map(([name, title, text, page]) =>
    `<a href="${guide(page)}">${icon(name)}<div><h3>${title}</h3><p>${text}</p></div></a>`).join('\n');
  return `<!doctype html>
<html lang="${lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'">
  ${head}
  <link rel="preload" as="font" href="${root}fonts/inter-latin-wght-normal.woff2" type="font/woff2" crossorigin>
  <link rel="stylesheet" href="${root}main.css">
  <script src="${root}main.js" defer></script>
</head>
<body>
  <a class="skip" href="#main">${t.skip}</a>
  <header>
    <div class="wrap bar">
      ${brand}
      <nav>
        <a href="#features">${t.features}</a>
        <a href="#benchmark">${t.comparison}</a>
        <a href="#integrations">${t.integrations}</a>
        <a href="${docs}index.html" aria-label="${t.docs}" class="docs-link">${icon('docs')}<span>${t.docs}</span></a>
        <a href="#faq">FAQ</a>
      </nav>
      <div class="actions">
        ${locale}
        <a class="github" href="${repository}" aria-label="GitHub">${githubMark}<span>GitHub</span></a>
        <a class="button primary" href="${docs}quickstart.html">${t.start}</a>
      </div>
    </div>
  </header>
  <main id="main">
    <section class="hero">
      <div class="wrap">
        <h1>${t.headline.map(line => `<span>${line}</span>`).join(' ')}</h1>
        <p class="lead">${t.intro}</p>
        <div class="choices">
          <a class="button primary" href="${root}${demoPaths[lang]}">${icon('play')}${t.demo}</a>
          <a class="button" href="${docs}quickstart.html">${t.connect}${icon('arrow')}</a>
        </div>
        <div id="preview">
          <div class="screens" role="group" aria-label="${t.preview}" hidden>
            ${Object.entries(t.screens).map(([name,[label, alt]]) =>
              `<button type="button" aria-pressed="${name === 'products'}" data-src="${screenshot(name)}" data-alt="${alt}">${icon(name)}<span>${label}</span></button>`).join('\n')}
          </div>
          <a class="shot" href="${screenshot('products')}" title="${t.full}">
            <img src="${screenshot('products')}" width="2280" height="1140" alt="${t.screens.products[1]}" fetchpriority="high">
          </a>
        </div>
      </div>
    </section>
    <div id="features" class="highlights"><div class="wrap grid">${highlights}</div></div>
    ${benchmark(lang, root)}
    <section id="integrations">
      <div class="wrap block install">
        <div>
          <h2>${t.setup}</h2>
          <p><a href="${docs}dependency-compatibility.html">CPython 3.11–3.15</a> · <a href="${repository}/blob/master/LICENSE">MIT</a></p>
          <div class="adapters">
            <a href="${docs}integration.html">${t.adapters}</a>
            <a href="${docs}gino.html">GINO 1.x</a>
            <a href="${docs}custom-adapters.html">${t.custom}</a>
          </div>
        </div>
        <div class="picker">
          <div class="options" hidden>
            ${choices('framework', [['fastapi', 'FastAPI'], ['litestar', 'Litestar']])}
            ${choices('installer', [['pip install', 'pip'], ['uv add', 'uv'], ['poetry add', 'Poetry']])}
            ${choices('orm', [
              ['sqlalchemy', 'SQLAlchemy'],
              ['sqlmodel', 'SQLModel', ru ? 'sushestvuyushie-sqlalchemy-/-sqlmodel-modeli' : 'existing-sqlalchemy-/-sqlmodel-classes'],
              ['tortoise', 'Tortoise ORM', ru ? 'tortoise-i-peewee' : 'tortoise-orm'],
              ['peewee', 'Peewee', ru ? 'tortoise-i-peewee' : 'peewee'],
              ['sqlalchemy', 'SQL reflection', ru ? 'bez-privyazki-k-orm-sql-reflection' : 'sql-reflection-no-orm-models'],
            ])}
          </div>
          <div class="terminal">
            <code id="command" aria-live="polite">pip install 'quite-admin[sqlalchemy,fastapi]'</code>
            <button type="button" hidden id="copy" aria-label="${t.copy}" title="${t.copy}" data-done="${t.copied}" data-manual="${t.manual}">${icon('copy')}</button>
            <span role="status"></span>
          </div>
          <a id="setup-guide" class="next" href="${docs}quickstart.html">${t.guide} ${icon('arrow')}</a>
        </div>
      </div>
    </section>
    <section id="faq" class="wrap block">
      <h2>${t.questions}</h2>
      ${t.answers.map(([q, a, page, label]) =>
        `<details><summary>${q}</summary><p>${a} <a href="${guide(page)}">${label}</a></p></details>`).join('\n')}
    </section>
    <section class="wrap community" id="community">
      <div>
        <h2>${t.grow}</h2>
        <p>${t.star} <a href="${repository}/issues">${t.issues}</a></p>
      </div>
      <a class="button" href="${repository}">${githubMark} lyova24/quite-admin ${icon('external')}</a>
    </section>
  </main>
  <footer>
    <div class="wrap bar">
      ${brand}
      <nav>
        <a href="${docs}index.html">${t.docs}</a>
        <a href="${repository}/releases">${t.releases}</a>
        <a href="https://pypi.org/project/quite-admin/">PyPI</a>
        <a href="${repository}">GitHub ${icon('external')}</a>
      </nav>
      ${locale}
    </div>
  </footer>
</body>
</html>\n`;
}
