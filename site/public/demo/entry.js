function localizedUrl(lang) {
  const url = new URL(lang + '.html', location.href);
  url.search = location.search;
  url.searchParams.delete('lang');
  url.hash = location.hash;
  return url;
}

export function openDemo(read, write) {
  const key = 'quite-admin-demo-language';
  if (/\/(en|ru)\.html$/.test(location.pathname)) {
    const language = document.documentElement.lang;
    write('localStorage', key, language);
    return language;
  }
  // Legacy document. Navigate to the localized HTML so metadata, loading
  // copy and UI agree, without adding an extra entry to the back button.
  const requested = new URLSearchParams(location.search).get('lang');
  const saved = read('localStorage', key);
  const language = [requested, saved].find(lang => lang === 'en' || lang === 'ru')
    || (navigator.language.toLowerCase().startsWith('ru') ? 'ru' : 'en');
  location.replace(localizedUrl(language));
}

// Called while the static demo builds a fresh shell on each route change.
export function addSiteLinks(shell, language) {
  const home = document.createElement('a');
  home.className = 'demo-home';
  home.href = language === 'ru' ? '../ru/home.html' : '../';
  home.textContent = language === 'ru' ? '← На главную сайта' : '← Back to site';
  const locale = document.createElement('a');
  locale.className = 'button small secondary';
  locale.lang = locale.hreflang = language === 'ru' ? 'en' : 'ru';
  locale.href = localizedUrl(locale.lang);
  locale.textContent = language === 'ru' ? 'English' : 'Русский';
  shell.querySelector('[data-profile-popover] form').replaceWith(locale, home);
  shell.querySelector('.home-heading')?.before(home.cloneNode(true));
}
