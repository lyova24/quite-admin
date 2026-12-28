import {validateAmount} from './store.mjs';
import {matchingRows} from './listing.mjs';

const groupLimit = 50;
const average = new Intl.NumberFormat('en', {useGrouping:false, maximumFractionDigits:6, roundingMode:'halfEven'});

function listParam(name) {
  return ['q','sort','direction','limit','page','before','after'].includes(name) || name.startsWith('f.') || name.startsWith('r.');
}

export function selectionParams(query) {
  return new URLSearchParams([...query].filter(([name]) => listParam(name)));
}

export function canAggregate(collection) {
  return !!(collection.aggregateFields?.length || collection.groupByFields?.length);
}

function selectedField(collection, allowed, name) {
  if (!name) return null;
  const field = collection.fields.find(item => item.name === name);
  if (!field || !allowed.includes(name)) throw new Error('Invalid summary options.');
  return field;
}

function compareGroups(a, b) {
  if (a.count !== b.count) return b.count - a.count;
  if (a.group === b.group) return 0;
  if (a.group == null) return -1;
  if (b.group == null) return 1;
  return a.group < b.group ? -1 : 1;
}

export function aggregateRows(store, slug, query) {
  const collection = store.collection(slug);
  if (!canAggregate(collection)) throw new Error('Table not found.');
  const keys = new Set(query.keys());
  if (keys.size !== query.size || [...keys].some(name => !listParam(name) && !['field','group_by'].includes(name)))
    throw new Error('Invalid summary options.');
  const fields = collection.aggregateFields || [], groups = collection.groupByFields || [];
  const field = selectedField(collection, fields, query.get('field') ?? fields[0]);
  const groupBy = selectedField(collection, groups, query.get('group_by'));
  // Both monetary fields in the demo use two decimal places. Sum them in cents.
  const scale = field?.kind === 'number' ? 100 : 1;
  const buckets = new Map();
  function bucket(group) {
    if (!buckets.has(group)) buckets.set(group, {group, count:0, nonNull:0, sum:0, min:null, max:null});
    return buckets.get(group);
  }
  if (!groupBy) bucket(null);
  for (const {values} of matchingRows(store, slug, query, {ordered:false})) {
    const row = bucket(groupBy ? values[groupBy.name] ?? null : null);
    row.count++;
    if (!field || values[field.name] == null) continue;
    const raw = values[field.name];
    if (scale === 100) {
      // Older local sessions could save amounts with more than two decimal places.
      try { validateAmount(raw, slug === 'products'); }
      catch (error) { return {field, groupBy, error:error.message}; }
    }
    const value = Math.round(Number(raw) * scale);
    row.nonNull++;
    row.sum += value;
    if (!Number.isSafeInteger(row.sum)) return {field, groupBy, error:'The total is too large. Narrow the filters.'};
    if (row.min == null || value < row.min) row.min = value;
    if (row.max == null || value > row.max) row.max = value;
  }
  const rows = [...buckets.values()].sort(compareGroups).slice(0, groupLimit).map(row => {
    const {group,count,nonNull,sum,min,max} = row;
    if (!field) return {group,count};
    if (!nonNull) return {group,count,nonNull,sum:null,avg:null,min:null,max:null};
    return {group,count,nonNull,sum:sum / scale,avg:sum / (scale * nonNull),min:min / scale,max:max / scale};
  });
  return {field,groupBy,rows,truncated:buckets.size > groupLimit};
}

function groupLabel(field, value, t) {
  if (value == null) return 'NULL';
  if (value === '') return t('Empty string');
  if (field.kind === 'boolean') return t(value === 'true' ? 'True' : 'False');
  return value;
}

function results({field,groupBy,rows,truncated,error}, t, e) {
  if (error) return `<p class="alert" role="alert">${e(t(error))}</p>`;
  if (!rows.length) return `<div class="empty-state"><h2>${e(t('No matching records'))}</h2><p>${e(t('Try different filters or search.'))}</p></div>`;
  const columns = [['count','Rows']];
  if (field) columns.push(['nonNull','With a value'], ['sum','Sum'], ['avg','Average'], ['min','Minimum'], ['max','Maximum']);
  const headings = columns.map(([,label]) => e(t(label)));
  const values = row => columns.map(([key]) => {
    if (row[key] == null) return '—';
    if (key !== 'avg') return String(row[key]);
    const text = average.format(row.avg);
    return row.avg && !Number(text) ? row.avg.toPrecision(6) : text;
  });
  if (!groupBy) return `<dl class="aggregate-stats">${values(rows[0]).map((value,index) =>
    `<div class="panel"><dt>${headings[index]}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
  const group = e(groupBy.label);
  return `${truncated ? `<p class="aggregate-limit">${e(t('Only the first 50 groups are shown. Narrow the filters to see other groups.'))}</p>` : ''}
    <div class="panel table-scroll aggregate-table${field ? '' : ' aggregate-counts'}">
      <table aria-label="${e(t('Selection summary'))}">
        <thead><tr><th scope="col">${group}</th>${headings.map(label =>
          `<th scope="col" class="numeric">${label}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(row => `<tr>
          <th scope="row" data-label="${group}">${e(groupLabel(groupBy,row.group,t))}</th>
          ${values(row).map((value,index) => `<td class="numeric" data-label="${headings[index]}">${value}</td>`).join('')}
        </tr>`).join('')}</tbody>
      </table>
    </div>`;
}

export function aggregatePage({store,slug,query,back,criteria,t,e}) {
  const collection = store.collection(slug);
  const summary = aggregateRows(store, slug, query);
  const options = (fields, selected) => fields.map(name => {
    const field = collection.fields.find(item => item.name === name);
    return `<option value="${e(name)}"${field === selected ? ' selected' : ''}>${e(field.label)}</option>`;
  }).join('');
  return `<div class="aggregate">
    <a class="back-link" href="${e(back)}"><span aria-hidden="true">← </span>${e(t('Back to records'))} · ${e(collection.label)}</a>
    <div class="page-heading"><div>
      <h1 tabindex="-1">${e(t('Selection summary'))}</h1>
      <p class="subtitle">${e(t('Includes all matching rows across all pages, regardless of which rows are checked.'))}</p>
    </div></div>
    ${criteria.length ? `<div class="active-filters" role="group" aria-label="${e(t('Active filters'))}">
      ${criteria.map(item => `<span class="filter-chip">${e(item)}</span>`).join('')}</div>` : ''}
    <form class="aggregate-form" autocomplete="off">
      ${collection.aggregateFields?.length ? `<div>
        <label for="aggregate-field">${e(t('Numeric field'))}</label>
        <select id="aggregate-field" name="field">
          <option value=""${summary.field ? '' : ' selected'}>${e(t('Row count only'))}</option>
          ${options(collection.aggregateFields,summary.field)}
        </select>
      </div>` : ''}
      ${collection.groupByFields?.length ? `<div>
        <label for="aggregate-group">${e(t('Group by'))}</label>
        <select id="aggregate-group" name="group_by">
          <option value=""${summary.groupBy ? '' : ' selected'}>${e(t('No grouping'))}</option>
          ${options(collection.groupByFields,summary.groupBy)}
        </select>
      </div>` : ''}
      <button class="button primary" type="submit">${e(t('Calculate'))}</button>
    </form>
    <p class="aggregate-pending" role="status">${e(t('Settings changed. Select Calculate to update the results.'))}</p>
    <h2 class="aggregate-caption" tabindex="-1">${e(summary.field?.label ?? t('Row count only'))} <span>· ${e(summary.groupBy?.label ?? t('No grouping'))}</span></h2>
    ${results(summary,t,e)}
  </div>`;
}
