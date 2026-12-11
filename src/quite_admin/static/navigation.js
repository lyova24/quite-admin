/* The fixed rail has no stored layout state; only the native profile is enhanced. */
(function () {
  const initialized = new WeakMap();
  async function checkForUpdate(profile, toggle, signal) {
    const footer = profile.closest('[data-update-status-url]');
    const status = footer?.querySelector('#admin-profile-update-status');
    const indicator = toggle.querySelector('[data-profile-update-indicator]');
    const update = profile.querySelector('[data-profile-update]');
    const label = update?.querySelector('[data-profile-update-label]');
    const link = update?.querySelector('[data-profile-update-link]');
    if (!status || !indicator || !label?.dataset.message || !link) return;
    let version;
    let releaseTag;
    try {
      const response = await fetch(footer.dataset.updateStatusUrl, {mode: 'same-origin', redirect: 'error', signal});
      if (!response.ok) return;
      ({version} = await response.json());
      if (typeof version !== 'string' || !version) return;
      releaseTag = encodeURIComponent(`v${version}`);
    } catch { return; }
    if (signal.aborted) return;
    const message = label.dataset.message.replace('{version}', () => `v${version}`);
    label.textContent = message;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.href = 'https://github.com/lyova24/quite-admin/releases/tag/' + releaseTag;
    toggle.title = `${toggle.title} · ${message}`;
    status.textContent = message;
    indicator.hidden = false;
    update.hidden = false;
  }

  function init(root = document) {
    const shells = root.matches?.('[data-admin-shell]') ? [root] : root.querySelectorAll('[data-admin-shell]');
    for (const shell of shells) {
      const profile = shell.querySelector('[data-sidebar-profile]');
      const toggle = profile?.querySelector('[data-profile-toggle]');
      if (!profile || !toggle || initialized.has(shell)) continue;
      const controller = new AbortController(), signal = controller.signal;
      function close(restoreFocus = false) {
        if (!profile.open) return;
        profile.open = false;
        toggle.setAttribute('aria-expanded', 'false');
        if (restoreFocus) toggle.focus({preventScroll: true});
      }
      toggle.setAttribute('aria-expanded', String(profile.open));
      toggle.addEventListener('click', () => toggle.focus({preventScroll: true}), {signal});
      profile.addEventListener('toggle', () => toggle.setAttribute('aria-expanded', String(profile.open)), {signal});
      document.addEventListener('focusin', event => {
        if (!profile.contains(event.target)) close();
      }, {signal});
      document.addEventListener('pointerdown', event => {
        if (!profile.contains(event.target)) close();
      }, {signal});
      document.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || event.defaultPrevented || document.querySelector('dialog[open]') || !profile.open) return;
        event.preventDefault(); close(true);
      }, {signal});
      function cleanup() {
        controller.abort(); initialized.delete(shell);
        if (shell.quiteAdminNavigationCleanup === cleanup) delete shell.quiteAdminNavigationCleanup;
      }
      initialized.set(shell, cleanup);
      shell.quiteAdminNavigationCleanup = cleanup;
      checkForUpdate(profile, toggle, signal);
    }
  }
  window.quiteAdminNavigation = init;
  window.quiteAdminResizeSidebar = () => {};
  init();
})();
