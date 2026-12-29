import assert from 'node:assert/strict';

export const demoPaths = {en: 'demo/en.html', ru: 'demo/ru.html'};

export const demoContent = {
  en: {
    title: 'quite-admin demo',
    description: 'Edit products, filter orders and explore the database schema in your browser. The demo uses fictional records and saves changes locally.',
    loading: 'Loading demo…',
    noscript: 'Enable JavaScript to try the browser demo. The Python library renders its interface on the server.',
  },
  ru: {
    title: 'Демо quite-admin',
    description: 'Измените цены товаров, отфильтруйте заказы и изучите схему базы данных. Демо использует вымышленные записи и сохраняет изменения в браузере.',
    loading: 'Загрузка демо…',
    noscript: 'Включите JavaScript, чтобы открыть демо в браузере. В Python-приложении интерфейс формируется на сервере.',
  },
};

// Keep the exported CSP, stylesheet order and deferred scripts for both languages.
export function demoPage(template, lang, head) {
  const {loading, noscript} = demoContent[lang];
  const html = template
    .replace('<html lang="en">', `<html lang="${lang}">`)
    .replace(/<title>Quite Admin demo<\/title>\s*<link rel="icon"[^>]+>/, () => head)
    .replace('</head>', '<link rel="stylesheet" href="./entry.css">\n  </head>')
    .replace('<div id="app"><p>Loading demo…</p></div>', `<div id="app"><p>${loading}</p></div>`)
    .replace(/<noscript\s*>[\s\S]*?<\/noscript\s*>/, `<noscript>${noscript}</noscript>`);
  for (const fragment of ['type="module" src="./app.js"', head, `<html lang="${lang}">`, loading, noscript]) {
    assert.ok(html.includes(fragment), `Check the exported ${lang} demo HTML template`);
  }
  return html;
}
