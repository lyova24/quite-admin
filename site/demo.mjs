import assert from 'node:assert/strict';

// Only adapt the exported browser demo. Keep the upstream demo and Python
// templates untouched. Fail the build if its entry points change.
export function demoApp(source) {
  function replaceBlock(start, end, replacement = '') {
    const from = source.indexOf(start);
    const to = source.indexOf(end, from + start.length);
    assert.ok(from >= 0 && to > from, 'Check the standalone demo at ' + start);
    const original = source.slice(from, to);
    source = source.slice(0, from) + replacement + source.slice(to);
    return original;
  }

  // Resolve old /demo/?lang= links before loading any sample data. Keep the
  // exported app's storage helpers, including the fallback for private browsing.
  const seed = replaceBlock('const seed = await', 'const read =');
  replaceBlock('let signedIn = read("sessionStorage", "quite-admin-demo-login")', 'const storageKey',
    'const language = openDemo(read, write);\nif (language) {\n' + seed);
  replaceBlock('const requestedLanguage =', 'const extra =');
  replaceBlock('function login() {', 'function dashboard() {');
  replaceBlock("  const logout = shell.querySelector('[data-profile-popover] form')", '  return shell.outerHTML;',
    '  addSiteLinks(shell, language);\n');
  replaceBlock('    if (!loggedIn) {\n      section = t("Sign in");', 'if (parts[0]', '    ');
  replaceBlock('  if (!loggedIn) {\n    document.querySelector("#demo-login")', '  scheduleJobs();');
  replaceBlock('  document.querySelector("#demo-logout").onclick', '  const summary =');

  source = source
    .replace('    if (!signedIn) return;\n', '')
    .replaceAll('!signedIn || ', '')
    .replace('  const loggedIn = signedIn;\n', '')
    .replaceAll('loggedIn&&', '')
    .replace('!loggedIn || ', '')
    .replace('if (loggedIn) {', '{')
    .replace('quite-admin-browser-demo-tour:${location.pathname}:admin',
      'quite-admin-browser-demo-tour:${new URL("./", location.href).pathname}:admin')
    .replace('signed-in demo tab', 'demo tab')
    .replace('вкладку демо после входа', 'вкладку демо');
  assert.doesNotMatch(source, /signedIn|loggedIn|demo-login|demo-logout/);
  return "import {addSiteLinks, openDemo} from './entry.js';\n" + source + '\n}\n';
}
