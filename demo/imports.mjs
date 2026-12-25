// Browser-only imports operate on the visitor's fictional products and orders.
import {previewOrders} from './import-orders.mjs';
import {ImportBatch} from './import-batch.mjs';
import {recordKey, recordRevision} from './store.mjs';

export function canImport(collection) {
  return ['products','orders'].includes(collection.slug) && collection.canEdit &&
    !collection.serverOnlyWrites && collection.importFields?.length > 0;
}

// The preview and its confirmation live only on this page. Consume the approved rows once.
const confirmations = new WeakMap();

function productValue(collection, name, raw) {
  if (name === 'name' || name === 'category') {
    const field = collection.fields.find(item => item.name === name);
    return raw.length <= field.maxLength ? raw : null;
  }
  const value = raw.trim();
  if (name === 'price') {
    if (!/^\+?(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(value) || Number(value) > 99999999.99)
      return null;
    return Number(value).toFixed(2);
  }
  if (name === 'stock') {
    if (!/^\+?\d+$/.test(value) || Number(value) > 2147483647)
      return null;
    return String(Number(value));
  }
  if (name === 'active') {
    if (!/^(true|false|1|0)$/i.test(raw)) return null;
    return String(/^(true|1)$/i.test(raw));
  }
  return null;
}

export function previewImport(store, slug, records, options = {}) {
  const collection = store.collection(slug);
  const create = options.create === true, overwrite = options.overwrite === true;
  const clearEmpty = options.clear_empty === true;
  if (!canImport(collection) || (create && !collection.canCreate) || (options.create_related && slug !== 'orders'))
    throw new Error('This operation is not permitted.');
  if (clearEmpty && !overwrite) throw new Error('Allow updates before clearing fields.');
  if (records.length <= 1 || records.length > 10001) throw new Error('Import between 1 and 10,000 rows of data.');
  const rows = slug === 'orders'
    ? previewOrders(store, records, options)
    : previewProducts(store, records, {create, overwrite, clearEmpty});
  confirmations.set(rows, {slug, rows:structuredClone(rows.filter(row => row.status === 'ready'))});
  return rows;
}

function previewProducts(store, [first, ...data], {create, overwrite, clearEmpty}) {
  const slug = 'products', collection = store.collection(slug);
  const header = first.cells.map(column => column.startsWith('products.') ? column.slice('products.'.length) : '');
  const idIndex = header.indexOf('id');
  if (idIndex < 0 || header.length < 2 || new Set(header).size !== header.length ||
      header.some(name => name !== 'id' && !collection.importFields.includes(name)))
    throw new Error('Check the header. Include each column only once.');
  const byKey = new Map(collection.records.map(row => [row.key,row]));
  const seen = new Set(), duplicates = new Set();
  const ids = data.map(({cells}) => {
    if (cells[idIndex] === '') return '';
    const raw = cells[idIndex]?.trim();
    if (!raw || raw.length > 4300 || !/^[+-]?\d+$/.test(raw)) return null;
    const value = BigInt(raw);
    if (value < -(2n ** 63n) || value >= 2n ** 63n) return null;
    const id = String(value);
    if (seen.has(id)) duplicates.add(id);
    seen.add(id);
    return id;
  });
  return data.map(({number, cells}, index) => {
    const id = ids[index], row = {number, id};
    const invalid = (message, fields) => ({...row, status:'invalid', message, fields});
    if (id === null) return invalid('Invalid key');
    if (duplicates.has(id)) return invalid('Duplicate key');
    if (cells.length !== header.length) return invalid('Wrong number of columns');
    const creating = id === '';
    const key = creating ? null : recordKey(collection, {id});
    const record = creating ? null : byKey.get(key);
    if (!creating && !record) return invalid('Record missing or unavailable');
    if (creating ? !create : !overwrite) return {...row, creating, status:'skipped'};
    const changes = [], errors = [];
    header.forEach((name, column) => {
      if (name === 'id' || (cells[column] === '' && (creating || !clearEmpty))) return;
      const before = record?.values[name], after = productValue(collection, name, cells[column]);
      if (after == null) errors.push(name);
      else if (before !== after && (creating || !['price','stock'].includes(name) || Number(before) !== Number(after)))
        changes.push({name, before, after});
    });
    if (creating) {
      for (const name of ['name','category','price']) {
        if (!cells[header.indexOf(name)]) errors.push(name);
      }
    }
    if (errors.length) return invalid('Invalid values in {fields}', errors.map(name => 'products.' + name).join(', '));
    return {...row, key, creating, changes, revision:creating ? null : recordRevision(record),
      status:changes.length ? 'ready' : 'unchanged'};
  });
}

export function applyImport(store, slug, rows) {
  const collection = store.collection(slug);
  if (!canImport(collection)) throw new Error('This operation is not permitted.');
  const confirmed = confirmations.get(rows);
  if (confirmed?.slug !== slug) throw new Error('Preview expired or invalid. Upload the file again.');
  confirmations.delete(rows);
  const batch = new ImportBatch(store, slug);
  return confirmed.rows.map(row => {
    try {
      const record = batch.commit(row);
      return {...row, key:record.key, id:record.values.id, status:'saved'};
    } catch (error) {
      const conflict = error.message === 'Record changed since preview' || error.message.startsWith('This record changed');
      store.log(slug, row.creating ? 'create' : 'edit', row.key, [], 'failure', conflict ? 409 : 422);
      return {...row, status:conflict ? 'conflict' : 'invalid',
        message:conflict ? 'Record changed since preview' : error.message};
    }
  });
}

export function importRow(row, slug, t, applied) {
  const messages = {
    skipped:row.creating ? 'New record skipped' : 'Existing record skipped',
    saved:row.creating ? 'Created' : 'Updated',
    unchanged:'Unchanged', ready:row.creating ? 'Ready to create' : 'Ready to update',
  };
  const status = row.message ? 'error' : row.status === 'ready' ? (row.creating ? 'create' : 'update') : row.status;
  const message = row.message ? t(row.message, {fields:row.fields}) : t(messages[row.status]);
  const value = raw => raw == null ? '—' : raw === '' ? t('Empty string') : raw;
  const diff = applied ? [] : (row.changes || []).map(({name,before,after}) =>
    [name.includes('.') ? name : slug + '.' + name, value(before), value(after)]);
  return [row.number, row.id || '—', status, message, diff];
}

export function importPage(collection, preview, {t, e, back, heading, form}) {
  if (!canImport(collection)) throw new Error('This operation is not permitted.');
  const title = `<a class="back-link" href="${e(back)}">← ${e(collection.label)}</a>
    <div class="page-heading"><h1>${e(heading)}</h1></div>`;
  if (!preview) return title + form;
  const {rows, applied} = preview;
  const ready = rows.filter(row => row.status === (applied ? 'saved' : 'ready')).length;
  const unchanged = rows.filter(row => row.status === 'unchanged').length;
  const skipped = rows.filter(row => row.status === 'skipped').length;
  const creating = rows.filter(row => row.status === 'ready' && row.creating).length;
  const failed = rows.length - ready - unchanged - skipped;
  const related = new Set(rows.filter(row => row.status === (applied ? 'saved' : 'ready') && row.customer?.values)
    .map(row => JSON.stringify(row.customer.values))).size;
  const paged = rows.length > 25;
  const firstPage = rows.slice(0, 25).map(row => importRow(row, collection.slug, t, applied));
  const diff = changes => changes.map(([name, before, after]) => `<div class="import-diff">
    <strong>${e(name)}</strong>
    <span class="muted"><span class="sr-only">${e(t('Before'))} </span>${e(before)}</span>
    <span aria-hidden="true">→</span>
    <span><span class="sr-only">${e(t('After'))} </span>${e(after)}</span>
  </div>`).join('') || '—';
  const again = `<button class="button secondary" type="button" id="demo-import-again">${e(t('Choose another file'))}</button>`;
  const summary = `<p role="status" class="import-summary">
    <strong>${e(t(applied ? 'Succeeded: {count}' : 'Ready: {count}', {count:ready}))}</strong>
    ${applied ? '' : `<span>${e(t('To create: {count}', {count:creating}))}</span>
      <span>${e(t('To update: {count}', {count:ready - creating}))}</span>
      <span>${e(t('Skipped: {count}', {count:skipped}))}</span>
      <span>${e(t('Unchanged: {count}', {count:unchanged}))}</span>`}
    ${related ? `<span>${e(t(applied ? 'Related records created: {count}' : 'Related records to create: {count}', {count:related}))}</span>` : ''}
    <span class="${failed ? 'field-error' : ''}">${e(t('Failed: {count}', {count:failed}))}</span>
  </p>`;
  const table = `<div class="panel table-scroll import-results"><table aria-label="${e(heading)}">
    <thead><tr><th scope="col">${e(t('Row'))}</th><th scope="col">${e(collection.slug)}.id</th>
      ${applied ? '' : `<th scope="col">${e(t('Field changes'))}</th>`}<th scope="col">${e(t('Result'))}</th>
    </tr></thead><tbody>${firstPage.map(([number, label, status, message, changes]) => `<tr>
      <td class="record-id" data-label="${e(t('Row'))}">${number}</td><td data-label="${e(collection.slug)}.id">${e(label)}</td>
      ${applied ? '' : `<td>${diff(changes)}</td>`}
      <td class="${status === 'error' ? 'field-error' : ['unchanged','skipped'].includes(status) ? 'muted' : 'import-ready'}">${e(message)}</td>
    </tr>`).join('')}</tbody></table></div>`;
  const controls = !applied && ready
    ? `<p class="field-help">${e(t('Each record is processed separately. Successful changes remain saved if another record fails.'))}</p>
      ${paged ? `<p class="field-help"><strong>${e(t('Confirmation applies to all ready rows on every page, even when filtered.'))}</strong></p>` : ''}
      <form class="button-group" id="demo-import-apply">
        <button class="button primary" type="submit">${e(t('Apply changes ({count})', {count:ready}))}</button>
        ${again}<a class="button secondary" href="${e(back)}">${e(t('Cancel'))}</a>
      </form>`
    : `<p class="button-group"><a class="button primary" href="${e(back)}">${e(t('Back to records'))}</a>${again}</p>`;
  const results = paged ? `<div data-import-browser data-applied="${!!applied}">${table}</div>` : table;
  return title + summary + results + controls;
}
