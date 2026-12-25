/* Browse the import report locally. Filtering never changes the confirmed writes. */
(function () {
  'use strict';
  const pageSize = 25;

  function element(tag, className = '', text = '') {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = text;
    return node;
  }

  function mountImport(container, rows, messages) {
    if (container.hasAttribute('data-import-ready')) return;
    const panel = container.querySelector('.import-results');
    const body = panel.querySelector('tbody');
    const headers = [...panel.querySelectorAll('thead th')].map(th => th.textContent);
    const applied = container.dataset.applied === 'true';
    panel.id ||= 'import-results';
    panel.tabIndex = 0;
    panel.setAttribute('role', 'region');
    panel.setAttribute('aria-label', panel.querySelector('table').getAttribute('aria-label'));

    function record([number, label, status, message, diff]) {
      const row = element('tr');
      row.dataset.status = status;
      row.dataset.row = number;
      const position = element('td', 'record-id', number);
      position.dataset.label = headers[0];
      row.append(position);
      if (!applied) {
        const key = element('td', '', label === '' || label == null ? '—' : label);
        key.dataset.label = headers[1];
        const changes = element('td');
        for (const [field, before, after] of diff) {
          const line = element('div', 'import-diff');
          const old = element('span', 'muted', before);
          old.prepend(element('span', 'sr-only', messages.before + ' '));
          const arrow = element('span', '', '→');
          arrow.setAttribute('aria-hidden', 'true');
          const value = element('span', '', after);
          value.prepend(element('span', 'sr-only', messages.after + ' '));
          line.append(element('strong', '', field), old, arrow, value);
          changes.append(line);
        }
        if (!diff.length) changes.textContent = '—';
        row.append(key, changes);
      }
      const ready = ['create', 'update', 'saved'].includes(status);
      const style = status === 'error' ? 'field-error' : ready ? 'import-ready' : 'muted';
      row.append(element('td', style, message));
      return row;
    }

    function control(tag, id, label) {
      const node = element(tag);
      node.id = 'import-' + id;
      node.setAttribute('aria-label', label);
      node.setAttribute('aria-controls', panel.id);
      if (tag === 'button') {
        node.type = 'button';
        node.className = 'button secondary';
        node.title = label;
      }
      return node;
    }

    const toolbar = element('div', 'import-toolbar');
    const searchLabel = applied ? messages.searchApplied : messages.search;
    const search = control('input', 'search', searchLabel);
    search.type = 'search';
    search.placeholder = searchLabel;
    search.autocomplete = 'off';
    const status = control('select', 'status', messages.status);
    const errors = control('button', 'errors', messages.errorsOnly);
    const counts = {all:rows.length};
    // Index once. Separators keep matches inside a single field or value.
    const index = rows.map(([number, label, kind, message, diff]) => {
      counts[kind] = (counts[kind] || 0) + 1;
      const fields = applied ? [number, message] : [number, label, message, ...diff.flat()];
      return fields.join('\n').toLowerCase();
    });
    for (const kind of ['all', 'error', 'create', 'update', 'saved', 'skipped', 'unchanged']) {
      if (kind === 'all' || counts[kind]) {
        status.add(new Option(messages[kind] + ' (' + counts[kind] + ')', kind));
      }
    }
    toolbar.append(search, status);
    if (counts.error) {
      errors.textContent = messages.errorsOnly + ' (' + counts.error + ')';
      toolbar.append(errors);
    }

    const count = element('span', 'muted');
    count.id = 'import-count';
    count.setAttribute('aria-live', 'polite');
    count.setAttribute('aria-atomic', 'true');
    const pager = element('div', 'import-pager');
    const previous = control('button', 'prev', messages.previous);
    previous.textContent = '←';
    const next = control('button', 'next', messages.next);
    next.textContent = '→';
    const page = control('input', 'page', messages.page);
    page.type = 'number';
    page.min = '1';
    page.inputMode = 'numeric';
    const pages = element('span', 'muted');
    pager.append(previous, page, pages, next);
    toolbar.append(count, pager);
    const empty = element('p', 'panel import-empty', messages.empty);
    empty.id = 'import-empty';

    let matches, current;
    function show(target) {
      const total = matches.length;
      const last = Math.max(1, Math.ceil(total / pageSize));
      current = Math.min(last, Math.max(1, Math.trunc(target)));
      const start = (current - 1) * pageSize;
      const end = Math.min(total, start + pageSize);
      body.replaceChildren(...matches.slice(start, end).map(record));
      panel.scrollTop = panel.scrollLeft = 0;
      panel.hidden = !total;
      empty.hidden = !!total;
      count.textContent = messages.visible.replace('{start}', total ? start + 1 : 0)
        .replace('{end}', end).replace('{total}', total);
      page.value = current;
      page.max = last;
      page.disabled = last === 1;
      pages.textContent = '/ ' + last;
      if ((current === 1 && document.activeElement === previous) ||
          (current === last && document.activeElement === next)) page.focus({preventScroll:true});
      previous.disabled = current === 1;
      next.disabled = current === last;
    }

    function filter() {
      const query = search.value.trim().toLowerCase();
      const kind = status.value;
      matches = rows.filter((row, i) =>
        (kind === 'all' || row[2] === kind) && (!query || index[i].includes(query)));
      errors.setAttribute('aria-pressed', String(kind === 'error'));
      show(1);
    }
    function jump() {
      show(Number.isFinite(page.valueAsNumber) ? page.valueAsNumber : current);
    }

    search.addEventListener('input', filter);
    status.addEventListener('change', filter);
    errors.addEventListener('click', () => {
      status.value = status.value === 'error' ? 'all' : 'error';
      filter();
    });
    previous.addEventListener('click', () => show(current - 1));
    next.addEventListener('click', () => show(current + 1));
    page.addEventListener('change', jump);
    page.addEventListener('keydown', event => {
      if (event.key === 'Enter') {
        event.preventDefault();
        jump();
      }
    });
    filter();
    panel.before(toolbar, empty);
    container.dataset.importReady = 'true';
  }

  window.QuiteAdmin = window.QuiteAdmin || {};
  window.QuiteAdmin.mountImport = mountImport;
  for (const container of document.querySelectorAll('[data-import-browser][data-rows][data-messages]')) {
    mountImport(container, JSON.parse(container.dataset.rows), JSON.parse(container.dataset.messages));
  }
})();
