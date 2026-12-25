// The demo has one fictional admin. Its queue and records share a browser storage lock.
import {bulkCommands, runBulk} from './actions.mjs';
import {advanceImportJob, cancelImportJob, canImport, prepareImportJob, retryImportJob} from './imports.mjs';
import {matchingRows} from './listing.mjs';

export function prepareJob(store, slug, action, query) {
  const collection = store.collection(slug);
  const command = bulkCommands(collection).find(item => item.slug === action);
  if (!collection.bulkAll || !command) throw new Error('Unknown action.');
  const rows = matchingRows(store, slug, query);
  return {
    slug, action, label:action === 'delete' ? 'Delete all matching records' : command.label,
    query:query.toString(), total:rows.length,
    keys:rows.map(row => row.key),
    labels:Object.fromEntries(rows.map((row, i) => [row.key, i + 1])),
    revisions:Object.fromEntries(rows.map(row => [row.key, store.revision(slug, row.key)])),
  };
}

export function startJob(store, pending) {
  const collection = store.collection(pending.slug);
  if (!collection.bulkAll || !pending.total || !bulkCommands(collection).some(item => item.slug === pending.action))
    throw new Error('Unknown action.');
  const {slug, action, label, total, keys, labels, revisions} = pending;
  return enqueue(store, {slug, action, label, total, keys, labels, revisions,
    status:'running', succeeded:0, failed:[]});
}

export function startImportJob(store, slug, rows, query = new URLSearchParams()) {
  const job = prepareImportJob(store, slug, rows);
  if (!job.total) throw new Error('Preview expired or invalid. Upload the file again.');
  const back = new URLSearchParams([...query].filter(([name]) =>
    ['q','sort','direction','page','before','after'].includes(name) || name.startsWith('f.') || name.startsWith('r.')));
  return enqueue(store, {...job, kind:'import', label:'Data import', query:back.toString()});
}

function enqueue(store, data) {
  const job = {...data, id:crypto.randomUUID(), created:new Date().toISOString()};
  store.jobs.unshift(job);
  let retained = 0;
  store.jobs = store.jobs.filter(item => ['running','paused','stopped'].includes(item.status) || ++retained <= 20);
  return job;
}

export function controlJob(job, command) {
  if (command === 'pause' && job.status === 'running') job.status = 'paused';
  else if (command === 'resume' && ['paused','stopped'].includes(job.status)) job.status = 'running';
  else if (command === 'cancel' && ['running','paused','stopped'].includes(job.status)) {
    if (job.kind === 'import') return cancelImportJob(job);
    job.status = 'cancelled';
    job.keys = [];
    job.revisions = {};
    job.labels = {};
  } else if (command === 'retry' && job.status === 'completed' && job.failed.length) {
    if (job.kind === 'import') return retryImportJob(job);
    // Keep the original revisions. A retry must never overwrite a later edit.
    job.keys = job.failed.map(item => item.key);
    job.failed = [];
    job.status = 'running';
  }
}

export function advanceJob(store, job) {
  if (job.status !== 'running') return;
  if (job.kind === 'import') return advanceImportJob(store, job, 50);
  const collection = store.collection(job.slug);
  if (!collection.bulkAll || !bulkCommands(collection).some(item => item.slug === job.action)) {
    job.status = 'stopped';
    return;
  }
  // Two rows at a time make progress and pause visible even with just eight products.
  const keys = job.keys.slice(0, 2);
  const results = runBulk(store, {...job, keys});
  for (const [i, result] of results.entries()) {
    const key = keys[i];
    if (result.success) {
      job.succeeded++;
      delete job.revisions[key];
      delete job.labels[key];
    } else {
      const status = result.message === 'Record not found.' ? 404 : result.message.startsWith('This record changed') ? 409 : 422;
      job.failed.push({key, row:result.label, status});
      store.log(job.slug, job.action, key, [], 'failure', status);
    }
  }
  job.keys.splice(0, keys.length);
  if (!job.keys.length) job.status = 'completed';
}

export function errorReport(job) {
  // Match the server report. No keys, record labels or user-entered values.
  return 'row,status\r\n' + job.failed.map(item => `${Number(item.row)},${Number(item.status)}\r\n`).join('');
}

export function jobsPage({store, slug, view, pending, t, e, href}) {
  const collection = store.collection(slug);
  const imports = canImport(collection);
  if (!collection.bulkAll && !imports) throw new Error('Table not found.');
  const jobs = store.jobs.filter(item => item.slug === slug &&
    (item.kind === 'import' ? imports : collection.bulkAll));
  const job = jobs.find(item => item.id === view);
  const preview = view === 'confirm' && pending?.slug === slug ? pending : null;
  const title = t(preview ? 'Confirm background job' : job ? 'Background job' : 'Background jobs');
  const path = '#/jobs/' + encodeURIComponent(slug);
  const query = preview?.query || job?.query;
  const back = e(href(slug) + (query ? '?' + query : ''));
  const text = label => e(t(label));
  const status = item => text({running:'Running', paused:'Paused', completed:'Completed',
    cancelled:'Cancelled', stopped:'Interrupted'}[item.status]);
  const count = item => Number(item.succeeded) + item.failed.length;
  const control = (command, label, style = 'secondary') =>
    `<button class="button ${style}" type="button" data-job-command="${command}">${text(label)}</button>`;
  const heading = `<a class="back-link" href="${back}">← ${e(collection.label)}</a>
    <div class="page-heading job-heading"><h1>${e(title)}</h1>
    ${job ? `<a class="button secondary" href="${path}">${text('Background jobs')}</a>` : ''}</div>`;
  let content;
  if (preview) {
    const deleting = preview.action === 'delete';
    content = `<section class="panel job-panel">
      <h2>${text(preview.label)}</h2>
      <p class="job-target">${e(t('Matching records: {count}', {count:preview.total}))}</p>
      ${preview.criteria.length ? `
        <div class="job-criteria">${preview.criteria.map(item => `<span class="filter-chip">${e(item)}</span>`).join('')}</div>
        <p>${text('The job includes all matching records across all pages, regardless of which boxes are checked.')}</p>`
        : `<p class="job-warning">${text('No filters are applied. This action affects the entire table.')}</p>`}
      ${deleting ? `<p class="job-warning">${text('This permanently deletes the matching records from your demo.')}</p>` : ''}
      <p class="muted">${text('Each record is processed separately. Cancelling the job keeps changes already saved.')}</p>
      <div class="button-group job-controls"><a class="button secondary" href="${back}">${text('Cancel')}</a>
      ${control('start','Start job', deleting ? 'danger' : 'primary')}</div>
    </section>`;
  } else if (job) {
    const running = job.status === 'running';
    const resumable = ['paused','stopped'].includes(job.status);
    const errors = job.failed.length && job.status === 'completed';
    const stats = [['Succeeded',Number(job.succeeded)],['Failed',job.failed.length],['Remaining',job.total - count(job)]];
    content = `<section class="panel job-panel">
      <h2>${text(job.label)}</h2>
      <div class="job-target" role="status"><strong>${status(job)}</strong>
        <span>${text('Processed')} ${count(job)} / ${Number(job.total)}</span></div>
      <progress class="job-progress" aria-label="${text('Processed')}" value="${count(job)}" max="${Number(job.total)}"></progress>
      <dl class="job-stats">${stats.map(([name,value]) => `<div><dt>${text(name)}</dt><dd>${value}</dd></div>`).join('')}</dl>
      ${running ? `<p class="muted">${text('Keep a signed-in demo tab open to run jobs in this browser.')}</p>` : ''}
      <div class="button-group job-controls">
        ${running ? control('pause','Pause') : ''}
        ${resumable ? control('resume','Resume') : ''}
        ${running || resumable ? control('cancel','Cancel job','danger-outline') : ''}
        ${job.kind === 'import' && job.status === 'completed'
          ? `<a class="button primary" href="${path}/${encodeURIComponent(job.id)}/results">${text('Import results')}</a>` : ''}
        ${errors ? control('retry','Retry failed records') : ''}
        ${errors ? control('download','Download errors (CSV)') : ''}
        <a class="button secondary" href="${back}">${text('Back to records')}</a>
      </div>
    </section>`;
  } else if (jobs.length) {
    content = `<div class="table-scroll job-history"><table aria-label="${e(title)}">
      <thead><tr>${['Action','Status','Processed','Failed','Time (UTC)'].map(label =>
        `<th scope="col">${text(label)}</th>`).join('')}</tr></thead>
      <tbody>${jobs.map(item => `<tr>
        <td><a href="${path}/${encodeURIComponent(item.id)}">${text(item.label)} <span class="record-id">#${e(item.id.slice(0,8))}</span></a></td>
        <td>${status(item)}</td><td>${count(item)} / ${Number(item.total)}</td><td>${item.failed.length}</td>
        <td><time datetime="${e(item.created)}">${e(item.created.slice(0,19).replace('T',' '))}</time></td>
      </tr>`).join('')}</tbody></table></div>`;
  } else {
    content = `<div class="empty-state"><h2>${text('No background jobs yet')}</h2>
      ${collection.bulkAll ? `<p>${text('Choose All matching records in the bulk actions menu to start a job.')}</p>` : ''}
      ${imports ? `<a class="button secondary" href="#/import/${encodeURIComponent(slug)}">${text('Import data')}</a>` : ''}
    </div>`;
  }
  return {title, html:heading + content};
}
