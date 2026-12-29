// Keep path selection local: no API pagination limits, credentials or third-party filters.
const {execFileSync} = require('node:child_process');
const {appendFileSync, readFileSync} = require('node:fs');

const runtime = ['tests', 'docs', 'javascript', 'browser', 'databases', 'compatibility'];
const groups = [...runtime, 'security', 'distributions'];
const audits = ['python-audit', 'node-audit'];

function selectJobs(paths, {full = false} = {}) {
  const plan = Object.fromEntries([...groups, ...audits].map(group => [group, full]));
  const enable = (...names) => names.forEach(name => { plan[name] = true; });
  for (const path of paths) {
    // The source checkout exercises only the Python fallback, never the C encoders.
    if (['src/quite_admin/exports.py', 'tests/test_exports.py', 'tests/test_spreadsheets.py'].includes(path)) {
      enable('distributions');
    }
    const workflow = groups.find(group => path === `.github/workflows/${group}.yml`);
    if (workflow) {
      // Exercise the edited reusable workflow and the workflow contract tests.
      enable('javascript', workflow);
      if (workflow === 'security') enable(...audits);
    } else if (path.startsWith('.github/workflows/') ||
        ['scripts/select-ci.cjs', 'scripts/ci-ready.cjs', 'scripts/check-ci.cjs',
          'scripts/check-docs-deployment.cjs', 'tests/ci.test.cjs'].includes(path)) {
      enable(...groups, ...audits);
    } else if (path === 'pyproject.toml') {
      enable(...runtime, 'python-audit');
    } else if (path === 'uv.lock') {
      // The compatibility matrix resolves fresh dependencies from pyproject.toml.
      enable('tests', 'docs', 'javascript', 'browser', 'databases', 'python-audit');
    } else if (['package.json', 'package-lock.json', '.npmrc', '.node-version', '.nvmrc'].includes(path)) {
      enable('docs', 'javascript', 'browser', 'node-audit');
    } else if (path.startsWith('native/')) {
      enable('distributions');
    } else if (['scripts/build_speedups.py', 'scripts/check_distributions.py'].includes(path)) {
      enable('tests', 'distributions');
    } else if (path.startsWith('docs/') || path.startsWith('site/') || /\.(md|rst)$/.test(path) || path === 'LICENSE') {
      enable('docs');
    } else if (path.startsWith('src/quite_admin/static/') || path.startsWith('src/quite_admin/templates/')) {
      enable('tests', 'docs', 'javascript', 'browser', 'compatibility');
    } else if (['examples/quickstart.py', 'examples/fastapi_app.py', 'examples/litestar_app.py'].includes(path)) {
      enable('tests', 'compatibility');
    } else if (path.startsWith('src/') || path.startsWith('examples/')) {
      enable(...runtime);
    } else if (path === 'scripts/build_demo.py') {
      enable('tests', 'docs', 'javascript', 'browser');
    } else if (path.startsWith('demo/')) {
      enable('docs', 'javascript', 'browser');
    } else if (path.startsWith('tests/browser/') || path === 'playwright.config.mjs') {
      enable('browser');
    } else if (path.startsWith('tests/') && /\.(mjs|cjs)$/.test(path)) {
      enable('javascript');
    } else if (path === 'tests/browser_app.py') {
      enable('tests', 'browser');
    } else if (path.startsWith('tests/') && path.endsWith('.py')) {
      enable('tests', 'databases', 'compatibility');
      if (['tests/helpers.py', 'tests/__init__.py'].includes(path)) enable('browser');
    } else if (path.startsWith('api/') || ['scripts/check_api.py', 'scripts/test_compatibility.py'].includes(path)) {
      enable('tests', 'compatibility');
    } else if (['scripts/check-docs.mjs', 'scripts/diplodoc.cjs', 'scripts/prepare-pages.mjs'].includes(path)) {
      enable('docs');
    } else if (['scripts/check_release.py', 'scripts/benchmark_lists.py'].includes(path)) {
      enable('tests');
    } else if (!['.gitignore', '.editorconfig'].includes(path)) {
      // New/unclassified inputs must never silently lose validation.
      enable(...groups, ...audits);
    }
  }
  plan.security = plan['python-audit'] || plan['node-audit'];
  return plan;
}

function changedPaths(eventName, event, git = args => execFileSync('git', args, {maxBuffer: 16 * 1024 * 1024})) {
  const valid = sha => typeof sha === 'string' && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(sha) && !/^0+$/.test(sha);
  let range;
  if (eventName === 'pull_request') {
    const base = event.pull_request?.base?.sha;
    const head = event.pull_request?.head?.sha;
    if (!valid(base) || !valid(head)) return null;
    range = `${base}...${head}`;
  } else if (eventName === 'push' && event.ref?.startsWith('refs/heads/') && valid(event.after)) {
    if (event.created && event.ref !== 'refs/heads/master' && event.before === '0'.repeat(event.after.length)) {
      // A new branch has no previous tip. Compare its entire contribution to master.
      range = `refs/remotes/origin/master...${event.after}`;
    } else if (valid(event.before)) {
      // Compare both trees directly, including changes removed by a force push.
      range = `${event.before}..${event.after}`;
    } else {
      return null;
    }
  } else {
    return null;
  }
  try {
    // Disabling rename detection includes both the old and new path, including deletions.
    return git(['diff', '--name-only', '--no-renames', '-z', range, '--']).toString('utf8').split('\0').filter(Boolean);
  } catch {
    // A force-push can make the old commit unavailable. Run everything in that case.
    return null;
  }
}

if (require.main === module) {
  const event = JSON.parse(readFileSync(process.env.GITHUB_EVENT_PATH, 'utf8'));
  const paths = changedPaths(process.env.GITHUB_EVENT_NAME, event);
  const plan = selectJobs(paths || [], {full: paths === null});
  const full = [...groups, ...audits].every(group => plan[group]);
  appendFileSync(process.env.GITHUB_OUTPUT,
    Object.entries({...plan, full, plan: JSON.stringify(plan)}).map(([key, value]) => `${key}=${value}\n`).join(''));
  appendFileSync(process.env.GITHUB_STEP_SUMMARY,
    `## CI selection\n\n${paths === null ? 'Full validation (manual run or unavailable diff).' : `${paths.length} changed paths.`}\n\n` +
    '| Check | Selected |\n| --- | --- |\n' +
    Object.entries(plan).map(([name, selected]) => `| ${name} | ${selected ? 'yes' : 'no'} |\n`).join(''));
}

module.exports = {groups, audits, selectJobs, changedPaths};
