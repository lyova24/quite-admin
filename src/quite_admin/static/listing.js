/* Progressive list behavior; no record values are persisted. */
(function () {
  function enhance(scope = document, storageKey = location.pathname) {
  const lifetime = new AbortController();
  let timer, composing = false;
  const panels = [...scope.querySelectorAll('.export-panel, [data-bulk-panel]')];
  for (const panel of panels) {
    panel.addEventListener('keydown', e => {if(e.key==='Escape' && panel.open){e.preventDefault();panel.open=false;panel.querySelector('summary').focus();}});
    panel.addEventListener('toggle', () => {
      if (!panel.open) return;
      clearTimeout(timer);
      for (const other of panels) if (other !== panel) other.open = false;
    });
  }
  document.addEventListener('click', e => {for(const panel of panels)if(!panel.contains(e.target))panel.open=false;}, {signal:lifetime.signal});
  const bulk = scope.querySelector('[data-bulk-form]');
  if (bulk) {
    const list = bulk.closest('.record-list');
    const count = bulk.querySelector('[data-bulk-count]');
    const label = count.dataset.label;
    const submit = bulk.querySelector('button[type=submit]');
    const panel = bulk.closest('[data-bulk-panel]');
    const badge = panel?.querySelector('[data-bulk-selected]');
    const update = event => {
      const boxes = [...list.querySelectorAll('[data-bulk-key]')];
      const all = list.querySelector('[data-bulk-all]');
      if (all && event?.target === all) for (const box of boxes) box.checked = all.checked;
      const selected = boxes.filter(box => box.checked).length;
      count.textContent = label.replace('{count}', String(selected));
      submit.disabled = !selected;
      if (panel) { panel.hidden = !boxes.length; panel.dataset.selected = String(selected > 0); }
      if (badge) { badge.textContent = String(selected); badge.hidden = !selected; }
      if (all) { all.disabled = false; all.checked = selected === boxes.length; all.indeterminate = selected > 0 && selected < boxes.length; }
    };
    list.addEventListener('change', event => {
      if (event.target.matches('[data-bulk-key], [data-bulk-all]')) update(event);
    });
    list.addEventListener('quite-admin:rows-changed', update);
    update();
  }
  const form = scope.querySelector('.list-query-form');
  if (!form) return () => lifetime.abort();
  const input = form.querySelector('input[name=q]');
  if (!input) return () => lifetime.abort();
  const editor = scope.querySelector('[data-inline-dialog]');
  bulk?.addEventListener('submit', () => clearTimeout(timer));
  const initial = input.value;
  const key = 'quite-admin:search-focus:' + storageKey;
  try {
    if (sessionStorage.getItem(key)) { sessionStorage.removeItem(key); input.focus({preventScroll:true}); input.setSelectionRange(input.value.length,input.value.length); }
  } catch (_) { /* Storage can be disabled. */ }
  function submit() {
    clearTimeout(timer);
    if (composing || editor?.open || input.value === initial) return;
    try { sessionStorage.setItem(key,'1'); } catch (_) { /* Optional focus restoration. */ }
    form.requestSubmit();
  }
  input.addEventListener('input', () => { clearTimeout(timer); if(!composing) timer=setTimeout(submit,900); });
  input.addEventListener('compositionstart', () => {composing=true;clearTimeout(timer);});
  input.addEventListener('compositionend', () => {composing=false;clearTimeout(timer);timer=setTimeout(submit,900);});
  input.addEventListener('keydown', e => {if(e.key==='Enter' && !composing){e.preventDefault();submit();}});
  form.addEventListener('submit', () => clearTimeout(timer));
  form.addEventListener('quite-admin:filter-open', () => clearTimeout(timer));
  function resumeSearch() {
    clearTimeout(timer);
    if (input.value !== initial) timer = setTimeout(submit, 900);
  }
  form.addEventListener('quite-admin:filter-close', resumeSearch);
  editor?.addEventListener('close', resumeSearch, {signal:lifetime.signal});
  const exporter = scope.querySelector('.export-panel');
  if (exporter) {
    exporter.querySelector('form').addEventListener('submit', () => {
      clearTimeout(timer);
      let search = exporter.querySelector('input[name=q]');
      if(!search){search=document.createElement('input');search.type='hidden';search.name='q';exporter.querySelector('form').append(search);}
      search.value=input.value;
    });
  }
  return () => {clearTimeout(timer);lifetime.abort();};
  }
  window.quiteAdminEnhanceListing = enhance;
  enhance();
})();
