/* Each refresh uses the current server permissions and localized progress labels. */
(function () {
  'use strict';
  const panel = document.querySelector('[data-job-active]');
  if (!panel || !window.fetch) return;

  async function poll() {
    if (document.hidden) return setTimeout(poll, 1500);
    try {
      const response = await fetch(panel.dataset.job, {
        mode: 'same-origin', cache: 'no-store', redirect: 'error',
        headers: {'X-Quite-Admin-Job': 'progress'}
      });
      if (!response.ok) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = page.querySelector('[data-job]');
      if (!next || next.dataset.job !== panel.dataset.job) throw new Error();
      // Keep the live region and focused controls mounted while counts advance.
      for (const selector of ['.job-target', '.job-details', '.job-controls']) {
        const previous = panel.querySelector(selector);
        const current = next.querySelector(selector);
        if (previous.isEqualNode(current)) continue;
        const focused = previous.contains(document.activeElement);
        previous.replaceChildren(...current.childNodes);
        if (focused) panel.querySelector('[data-job-refresh]').focus({preventScroll:true});
      }
      if (!next.hasAttribute('data-job-active')) {
        panel.removeAttribute('data-job-active');
        return;
      }
    } catch {
      document.querySelector('[data-job-error]').hidden = false;
      return;
    }
    setTimeout(poll, 1500);
  }
  setTimeout(poll, 1500);
})();
