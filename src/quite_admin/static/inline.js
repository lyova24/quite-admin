/* Same-origin, permission-checked single-field edits. Values stay in the dialog. */
(function () {
  function enhance(scope = document, request = window.fetch.bind(window), renderListing) {
  const dialog=scope.querySelector('[data-inline-dialog]');
  if(!dialog)return () => {};
  const form=dialog.querySelector('form'),host=dialog.querySelector('[data-inline-control]');
  const error=dialog.querySelector('[data-inline-error]'),save=dialog.querySelector('[data-inline-save]');
  const cancel=dialog.querySelector('[data-inline-cancel]'),title=dialog.querySelector('h2');
  const messages=JSON.parse(dialog.dataset.messages);
  dialog.setAttribute('aria-labelledby',title.id);
  async function readField(endpoint, signal) {
    const response=await request(endpoint,{credentials:'same-origin',headers:{Accept:'application/json'},signal});
    if(!response.ok)throw new Error(messages.error);
    return response.json();
  }
  async function saveField(endpoint, model, value) {
    const body=new URLSearchParams({__csrf:model.csrf,__revision:model.revision,[model.name]:value});
    const response=await request(endpoint,{method:'POST',credentials:'same-origin',headers:{Accept:'application/json'},body});
    const result=response.headers.get('content-type')?.includes('application/json')?await response.json():null;
    if(!response.ok||!result?.cells)throw new Error(result?.errors?Object.values(result.errors).join(' '):messages.error);
    return result;
  }
  function updateRow(row,result){
      for(const td of row.querySelectorAll('[data-list-field]')){
        const cell=result.cells[td.dataset.listField]; if(!cell)continue;
        const foreign=td.querySelector('[data-fk-value]');
        if(foreign){
          if(cell.related){const link=document.createElement('a');link.className='relation-value';link.href=cell.related.href;const returnTo=row.closest('[data-list-return]')?.dataset.listReturn;if(returnTo){const target=new URL(link.href);target.searchParams.set('return_to',returnTo);link.href=target.href;}link.title=cell.related.text;link.textContent=cell.related.text.length>90?cell.related.text.slice(0,87)+'…':cell.related.text;foreign.replaceChildren(link);}
          else foreign.textContent=cell.text;
          continue;
        }
        if(cell.display){window.quiteAdminUpdateValue?.(td.querySelector('[data-field-display]'),cell.display);continue;}
        const group=td.querySelector('[data-list-toggle-control]');
        if(group){
          group.dataset.value=cell.null?'null':cell.boolean?'true':'false';
          const toggle=group.querySelector('[data-list-switch]');
          toggle.setAttribute('aria-checked',String(cell.boolean));
          toggle.setAttribute('aria-label',toggle.dataset.fieldLabel+(cell.null?': '+messages.none:''));
          group.querySelector('.toggle-null-state').hidden=!cell.null;
          group.querySelector('[data-list-null]')?.setAttribute('aria-pressed',String(cell.null));
          continue;
        }
        const span=td.querySelector('[data-cell-value]');if(!span)continue;
        span.textContent=cell.text.length>90?cell.text.slice(0,87)+'…':cell.text;
        span.title=cell.text.slice(0,4096);
        if(cell.null)span.className='null-value';
        else if(!span.classList.contains('record-id'))span.className='cell-value';
      }
      for(const link of row.querySelectorAll('.record-row-link'))link.setAttribute('aria-label',result.label_record);
  }
  const status=scope.querySelector('[data-list-save-status]');
  const list=scope.querySelector('.record-list');
  const search=list.querySelector('input[name=q]');
  let source,model,control,busy=false,controller,cleanup;
  function enableControls(root){
    for(const toggle of root.querySelectorAll('[data-toggle-endpoint] [data-list-switch]'))toggle.disabled=false;
    for(const button of root.querySelectorAll('[data-inline-endpoint], [data-list-null]'))button.hidden=false;
  }
  async function refreshRows(button){
    // Re-run the actual query. Local sorting/filtering cannot account for
    // adapter semantics, hooks, cursor boundaries or rows on other pages.
    let html;
    if(renderListing)html=renderListing();
    else{
      const headers = list.hasAttribute('data-partial-navigation') ? {'X-Quite-Admin-List':'1'} : {};
      const response=await request(location.href,{mode:'same-origin',cache:'no-store',headers});
      if(!response.ok)throw new Error(messages.refresh);
      if(response.redirected){
        // An edit can empty the last page. Follow the server's canonical
        // page so navigation and bulk actions use its URL as well.
        if(new URL(response.url).pathname!==location.pathname)throw new Error(messages.refresh);
        location.replace(response.url);
        return;
      }
      html=await response.text();
    }
    const page=new DOMParser().parseFromString(html,'text/html');
    const table=page.querySelector('.list-table-scroll table');
    const count=page.querySelector('.record-count'),pages=page.querySelector('.record-list > .pagination');
    if(!table||!count||!pages)throw new Error(messages.refresh);
    if(!list.isConnected)return;
    const selected=new Set([...list.querySelectorAll('[data-bulk-key]:checked')].map(box=>box.value));
    for(const box of table.querySelectorAll('[data-bulk-key]'))box.checked=selected.has(box.value);
    enableControls(table);
    window.quiteAdminEnhanceValues?.(table);
    list.querySelector('.list-table-scroll table').replaceWith(table);
    scope.querySelector('.record-count').replaceWith(count);
    list.querySelector('.pagination').replaceWith(pages);
    list.dispatchEvent(new Event('quite-admin:rows-changed'));
    if(button.dataset.inlineEndpoint){
      return [...table.querySelectorAll('[data-inline-endpoint]')].find(
        item=>item.dataset.inlineEndpoint===button.dataset.inlineEndpoint
      ) || search;
    }
    const endpoint=button.closest('[data-toggle-endpoint]').dataset.toggleEndpoint;
    const group=[...table.querySelectorAll('[data-toggle-endpoint]')].find(item=>item.dataset.toggleEndpoint===endpoint);
    return group?.querySelector(button.matches('[data-list-null]')?'[data-list-null]':'[data-list-switch]') || search;
  }
  async function applySaved(button,result){
    if(!list.isConnected)return;
    let stale=result.refresh_required;
    if(list.querySelector('.active-filters, .list-query-form [name=sort], th[aria-sort], .deferred-value, [data-deferred-url][aria-busy]')){
      try{return await refreshRows(button);}
      catch{
        // We cannot confirm that this record still belongs to the result.
        const selected=button.closest('tr').querySelector('[data-bulk-key]:checked');
        if(selected){
          selected.checked=false;
          list.dispatchEvent(new Event('quite-admin:rows-changed'));
        }
        stale=true;
      }
    }
    updateRow(button.closest('tr'),result);
    if(stale){
      status.textContent=messages.refresh;
      status.hidden=false;
    }
    return button;
  }
  async function setValue(button,group){
    const toggle=group.querySelector('[data-list-switch]'),nil=group.querySelector('[data-list-null]');
    const value=button===nil?(group.dataset.value==='null'?'false':''):(group.dataset.value==='true'?'false':'true');
    const focused=document.activeElement===button;
    let target=button;
    list.setAttribute('data-saving','');
    busy=true;toggle.disabled=true;if(nil)nil.disabled=true;status.hidden=true;
    try{
      const state=await readField(group.dataset.toggleEndpoint);
      // The displayed state must still match before choosing a new value.
      // The signed revision then protects the subsequent write atomically.
      const displayed=group.dataset.value==='null'?'':group.dataset.value;
      const actual=state.raw_boolean===null?'':state.raw_boolean?'true':'false';
      if(actual!==displayed)throw new Error(messages.conflict);
      const result=await saveField(group.dataset.toggleEndpoint,state,value);
      target=await applySaved(button,result);
    }catch(e){status.textContent=e.message||messages.error;status.hidden=false;}
    finally{
      list.removeAttribute('data-saving');
      busy=false;toggle.disabled=false;if(nil)nil.disabled=false;
      if(focused&&document.activeElement===document.body)target?.focus();
    }
  }
  function close(){if(!busy){controller?.abort();cleanup?.();cleanup=null;dialog.close();source?.focus();}}
  cancel.addEventListener('click',close);
  dialog.addEventListener('cancel',e=>{e.preventDefault();close();});
  list.addEventListener('click',async event=>{
    const button=event.target.closest('[data-inline-endpoint], [data-list-switch], [data-list-null]');
    if(!button||busy||button.disabled)return;
    const group=button.closest('[data-toggle-endpoint]');
    if(group)return setValue(button,group);
    if(!button.dataset.inlineEndpoint)return;
    status.hidden=true;
    cleanup?.();cleanup=null;source=button;model=null;host.replaceChildren();error.textContent='';title.textContent=messages.loading;
    save.disabled=true;dialog.showModal();controller=new AbortController();
    try{
      model=await readField(button.dataset.inlineEndpoint,controller.signal);title.textContent=model.label;
      control=window.QuiteAdmin.createFieldControl(model,{id:'inline-value',value:model.value});
      control.setAttribute('aria-labelledby',title.id);control.setAttribute('aria-describedby','inline-error');
      error.id='inline-error';host.append(control);
      cleanup=window.quiteAdminEnhanceFields?.(host);
      // Switch and calendar enhancement can hide the canonical control.
      (host.querySelector('input:not([type=hidden]),textarea,button[role=switch],select:not([hidden])')||save).focus();
      save.disabled=false;
    }catch(e){if(e.name!=='AbortError')error.textContent=messages.error;}
  });
  enableControls(list);
  form.addEventListener('submit',async e=>{
    e.preventDefault();if(!model||busy)return;
    busy=true;save.disabled=true;cancel.disabled=true;error.textContent='';
    try{
      const result=await saveField(source.dataset.inlineEndpoint,model,control.value);
      source=await applySaved(source,result);
      busy=false;close();
    }catch(e){error.textContent=e.message||messages.error;}
    finally{busy=false;save.disabled=false;cancel.disabled=false;}
  });
  return () => {controller?.abort();cleanup?.();if(dialog.open)dialog.close();};
  }
  window.quiteAdminEnhanceInline = enhance;
  const cleanup = enhance();
  const list = document.querySelector('[data-partial-navigation]');
  if (list) list.cleanupInline = cleanup;
})();
