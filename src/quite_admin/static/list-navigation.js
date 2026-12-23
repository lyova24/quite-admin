/* Only enhance same-table GETs. Keep links, forms and browser history usable. */
(function () {
  'use strict';
  const selector = '.record-list[data-partial-navigation]';
  let list = document.querySelector(selector);
  const content = list?.closest('.content');
  if (!content || !window.fetch || !window.AbortController) return;
  const path = location.pathname;
  let pending;
  function cancel() {
    pending?.abort();
    pending = null;
    list.removeAttribute('aria-busy');
  }

  function bind() {
    const form = list.querySelector('.list-query-form');
    if (!form || (form.hasAttribute('data-filter-builder') && !form.dataset.filterReady)) return;
    form.partialNavigate = params => load(path + '?' + params);
    form.addEventListener('submit', event => {
      if (event.defaultPrevented) return;
      event.preventDefault();
      form.partialNavigate(new URLSearchParams(new FormData(form)));
    });
    form.addEventListener('input', cancel);
    form.addEventListener('quite-admin:filter-open', cancel);
    list.addEventListener('click', event => {
      if (event.target.closest('[data-inline-endpoint], [data-toggle-endpoint]')) cancel();
      const link = event.target.closest('thead a, .pagination a, .active-filters a, .empty-state a');
      if (!link || link.target || link.hasAttribute('download') || event.defaultPrevented ||
          event.button || event.metaKey || event.altKey || event.ctrlKey || event.shiftKey ||
          link.origin !== location.origin || link.pathname !== path) return;
      event.preventDefault();
      load(link.href);
    });
  }

  async function load(url, back = false) {
    cancel();
    if (list.hasAttribute('data-saving') || content.querySelector('[data-inline-dialog][open]')) {
      if (back) location.reload();
      return;
    }
    // A pending search timer must not supersede a combined filter/search request.
    list.querySelector('.list-query-form')?.dispatchEvent(new Event('quite-admin:list-request'));
    const notice = list.querySelector('[data-list-error]');
    notice.hidden = true;
    const controller = new AbortController();
    pending = controller;
    list.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(url, {
        signal:controller.signal, mode:'same-origin', cache:'no-store',
        headers:{'X-Quite-Admin-List':'1'}
      });
      const target = new URL(response.url);
      if (controller.signal.aborted) return;
      if (target.origin !== location.origin || target.pathname !== path) {
        location.assign(url);
        return;
      }
      if (!response.headers.get('Content-Type')?.startsWith('text/html')) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (controller.signal.aborted) return;
      const fragment = page.querySelector('[data-list-fragment]');
      const next = fragment?.querySelector(selector);
      const error = !response.ok && page.querySelector('.error-page');
      const session = document.querySelector('[data-sidebar-profile] [name=__csrf]');
      // A proxy can return a bare 504. Never submit the expensive query twice.
      if (!response.ok && !next && !error) throw new Error();
      if (!error && (!next || !session || session.value !== fragment.dataset.listFragment ||
          (fragment.querySelector('[data-inline-dialog]') && !window.quiteAdminEnhanceInline))) {
        location.assign(url);
        return;
      }
      list.cleanupListing?.();
      list.cleanupInline?.();
      list.querySelector('.list-query-form')?.cleanupFilters?.();
      if (back) history.replaceState(history.state,'',target);
      else history.pushState(null,'',target);
      if (error) {
        content.replaceChildren(error);
        return;
      }
      // Preserve the live pin button and its current state.
      const pin = content.querySelector('[data-table-pin]');
      if (pin) fragment.querySelector('[data-table-pin]')?.replaceWith(pin);
      content.replaceChildren(...fragment.childNodes);
      list = next;
      list.cleanupListing = window.quiteAdminEnhanceListing(content);
      window.QuiteAdmin?.initFilters?.();
      list.cleanupInline = window.quiteAdminEnhanceInline?.(content);
      window.quiteAdminEnhanceValues?.(content);
      bind();
      const count = content.querySelector('.record-count');
      if (count && !content.querySelector('dialog[open]') && !content.contains(document.activeElement)) {
        count.tabIndex = -1;
        count.focus({preventScroll:true});
      }
    } catch {
      if (controller.signal.aborted) return;
      if (!notice.isConnected) {
        location.assign(url);
        return;
      }
      if (back) history.replaceState(history.state, '', list.dataset.listReturn);
      notice.hidden = false;
    } finally {
      if (pending === controller) cancel();
    }
  }
  window.addEventListener('popstate', () => {
    if (location.pathname === path && list.isConnected) load(location.href, true);
    else location.reload();
  });
  window.addEventListener('pagehide', cancel);
  bind();
})();
