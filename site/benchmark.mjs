import assert from 'node:assert/strict';
import run from './public/benchmark.json' with {type: 'json'};

const packages = [
  ['quite-admin', 'quite-admin'],
  ['starlette-admin', 'Starlette Admin'],
  ['sqladmin', 'SQLAdmin'],
];

const copy = {
  en: {
    title: 'Lighter and faster', page: 'Rows per page', rows: 'rows',
    columns: ['Admin', 'Load time', 'Page size', 'Requests'], units: [' ms', ' kB', ''],
    setup: 'Median results for the first page with an empty browser cache.',
    method: 'How we measured', code: 'Download script', raw: 'Raw results (JSON)',
    dataset: `The SQLite database contains ${run.records.toLocaleString('en')} products. For each panel and page size, we measured ${run.samples} loads after two warm-up runs.`,
    protocol: 'All three panels use the same local FastAPI app and SQLAlchemy model. Each displays five fields, sorts by ID and counts the rows. The script rotates the tests and checks the order of the SKUs.',
    metrics: 'Load time runs from navigation to the browser’s load event. Size and request counts include the document and local resources, measured before compression (1 kB = 1,000 bytes). External assets are blocked.',
    limits: 'quite-admin uses an existing session with update checks off. The other panels use their defaults without login. These results cover a single local browser. Network latency and concurrent users can change the timings.',
  },
  ru: {
    title: 'Легче и быстрее', page: 'Строк на странице', rows: 'строк',
    columns: ['Админка', 'Загрузка', 'Размер', 'Запросы'], units: [' мс', ' КБ', ''],
    setup: 'Медианные значения для первой загрузки списка без кеша.',
    method: 'Как измеряли', code: 'Скачать скрипт', raw: 'Результаты (JSON)',
    dataset: `В базе SQLite — ${run.records.toLocaleString('ru')} товаров. Для каждой админки и каждого размера страницы замерили по ${run.samples} загрузок после двух прогревочных запусков.`,
    protocol: 'Все три админки работают в одном локальном приложении FastAPI с общей моделью SQLAlchemy. Каждая выводит пять полей, сортирует по ID и считает строки. Скрипт чередует сценарии и проверяет порядок артикулов.',
    metrics: 'Время считаем от начала перехода до события load в браузере. В размер и число запросов входят HTML и локальные ресурсы. Размер указан без сжатия (1 КБ = 1 000 байт). Внешние ресурсы заблокированы.',
    limits: 'В quite-admin используем открытую сессию и отключаем проверку обновлений. Две другие админки по умолчанию работают без входа. Замеры сделаны в одном локальном браузере. При сетевой задержке и параллельной нагрузке время может отличаться.',
  },
};

function median(samples) {
  const values = samples.toSorted((a, b) => a - b);
  const mid = Math.floor(values.length / 2);
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
}

function table(lang, size) {
  const t = copy[lang];
  const rows = packages.map(([id, name]) => {
    const samples = run.results[size][id];
    assert.equal(samples.length, run.samples);
    assert.ok(samples.every(row => row.length === 3 && row.every(n => Number.isFinite(n) && n > 0)));
    const values = run.columns.map((_, i) => median(samples.map(sample => sample[i])));
    return {id, name, values};
  });
  const maxima = run.columns.map((_, i) => Math.max(...rows.map(row => row.values[i])));
  function cell(value, i) {
    const n = i === 1 ? value / 1000 : value;
    const label = n.toLocaleString(lang, {maximumFractionDigits: i === 0 ? 1 : 0}) + t.units[i];
    const percent = (100 * value / maxima[i]).toFixed(2);
    return `<td>${label}<svg aria-hidden="true" width="100%" height="5"><rect width="${percent}%" height="5" rx="2.5"/></svg></td>`;
  }
  return `<table data-size="${size}" aria-label="${t.page} · ${size}">
    <thead><tr>${t.columns.map(name => `<th scope="col">${name}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(({id, name, values}) => `<tr>
      <th scope="row"><a href="https://pypi.org/project/${id}/${run.versions[id]}/">${name}</a><small>v${run.versions[id]}</small></th>
      ${values.map(cell).join('')}
    </tr>`).join('')}</tbody>
  </table>`;
}

export function benchmark(lang, root) {
  const t = copy[lang];
  const sizes = Object.keys(run.results);
  assert.deepEqual(run.columns, ['loadEventStartMs', 'decodedBodyBytes', 'requests']);
  assert.deepEqual(sizes, ['25', '100']);
  const date = new Date(run.date).toLocaleDateString(lang, {dateStyle: 'medium', timeZone: 'UTC'});
  const hardware = `${date} · ${run.cpu || run.platform} · Python ${run.python} · Chromium ${run.chromium} · SQLite ${run.sqlite}`;
  return `<section class="wrap block" id="benchmark" aria-labelledby="bench-title">
    <div class="comparison">
      <div class="bench-intro">
        <h2 id="bench-title">${t.title}</h2>
        <p>${t.setup}</p>
        <fieldset aria-label="${t.page}">
          ${sizes.map((size, i) => `<label><input type="radio" name="rows" value="${size}" ${i ? '' : 'checked'}><span>${size} ${t.rows}</span></label>`).join('')}
        </fieldset>
      </div>
      <div class="bench-tables" aria-live="polite">${sizes.map(size => table(lang, size)).join('')}</div>
    </div>
    <details>
      <summary>${t.method}</summary>
      <p>${t.dataset}</p>
      <p>${t.protocol}</p>
      <p>${t.metrics}</p>
      <p>${t.limits}</p>
      <p>${hardware}</p>
      <p class="bench-links"><a href="${root}benchmark.py" download>${t.code}</a><a href="${root}benchmark.json">${t.raw}</a></p>
    </details>
  </section>`;
}
