const assert = require('node:assert/strict');
const {mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync} = require('node:fs');
const {execFileSync} = require('node:child_process');
const {tmpdir} = require('node:os');
const {createRequire} = require('node:module');
const path = require('node:path');
const {test} = require('node:test');
const yaml = require('js-yaml');
const checkCI = require('../scripts/check-ci.cjs');
const checkDocsDeployment = require('../scripts/check-docs-deployment.cjs');
const validateResults = require('../scripts/ci-ready.cjs');
const {groups, audits, selectJobs, changedPaths} = require('../scripts/select-ci.cjs');

const root = path.resolve(__dirname, '..');
const context = {repo: {owner: 'lyova24', repo: 'quite-admin'}};
const sha = 'a'.repeat(40);
const successfulRun = {
  id: 42, head_sha: sha, head_branch: 'master', event: 'push',
  head_repository: {full_name: 'lyova24/quite-admin'},
  status: 'completed', conclusion: 'success',
};
const ready = {name: 'CI ready', status: 'completed', conclusion: 'success'};
const releaseReady = {name: 'Release ready', status: 'completed', conclusion: 'success'};
const docs = {name: 'quite-admin-docs', expired: false};
const distributions = {name: 'quite-admin-distributions', expired: false};
const workflow = name => yaml.load(readFileSync(path.join(root, '.github/workflows', name), 'utf8'));

function client({runs = [successfulRun], jobs = [ready, releaseReady], artifacts = [docs, distributions]} = {}) {
  const calls = [];
  const github = {
    rest: {actions: {
      listWorkflowRuns: async params => {
        assert.deepEqual(params, {
          ...context.repo, workflow_id: 'ci.yml', head_sha: sha,
          branch: 'master', event: params.event, per_page: 1,
        });
        assert.ok(['push', 'workflow_dispatch'].includes(params.event));
        calls.push('runs');
        return {data: {workflow_runs: runs.filter(run =>
          (run.event === 'workflow_dispatch' ? 'workflow_dispatch' : 'push') === params.event)
          .slice(0, params.per_page)}};
      },
      listJobsForWorkflowRun: async params => {
        assert.ok(runs.some(run => run.id === params.run_id));
        assert.equal(params.filter, 'latest');
        calls.push('jobs');
        return jobs;
      },
      listWorkflowRunArtifacts: async params => {
        assert.ok(runs.some(run => run.id === params.run_id));
        calls.push('artifacts');
        return artifacts;
      },
    }},
    paginate: (method, params) => method(params),
  };
  return {github, calls};
}

test('the release accepts the exact master commit and uses both artifacts from that CI run', async () => {
  const {github, calls} = client();
  assert.equal(await checkCI({github, context, sha, docs: true, distributions: true}), successfulRun.id);
  assert.deepEqual(calls, ['runs', 'runs', 'jobs', 'artifacts']);
});

test('missing CI, unfinished runs and every unsuccessful conclusion block publication', async () => {
  const states = [
    null,
    {status: 'queued', conclusion: null},
    {status: 'in_progress', conclusion: null},
    {status: 'in_progress', conclusion: 'success'},
    ...['failure', 'cancelled', 'skipped', 'neutral', 'timed_out', 'action_required']
      .map(conclusion => ({status: 'completed', conclusion})),
  ];
  for (const state of states) {
    const {github, calls} = client({runs: state ? [{...successfulRun, ...state}] : []});
    await assert.rejects(checkCI({github, context, sha, docs: true}), /master CI run/);
    assert.deepEqual(calls, ['runs', 'runs']);
  }
});

test('an older green run cannot hide a newer failed or pending run', async () => {
  for (const latest of [
    {...successfulRun, conclusion: 'failure'},
    {...successfulRun, status: 'in_progress', conclusion: null},
  ]) {
    const {github} = client({runs: [latest, {...successfulRun, id: 41}]});
    await assert.rejects(checkCI({github, context, sha}), /master CI run/);
  }
});

test('a different commit, branch, PR trigger or repository cannot authorize a release', async () => {
  for (const mismatch of [
    {head_sha: 'b'.repeat(40)}, {head_branch: 'feature'},
    {event: 'pull_request'}, {event: 'schedule'},
    {head_repository: {full_name: 'fork/quite-admin'}}, {head_repository: null},
  ]) {
    const {github} = client({runs: [{...successfulRun, ...mismatch}]});
    await assert.rejects(checkCI({github, context, sha}), /master CI run/);
  }
});

test('a green workflow with no successful aggregate validation gate is rejected', async () => {
  for (const jobs of [[], [{...ready, conclusion: 'skipped'}],
    [{...ready, conclusion: 'failure'}], [{...ready, name: 'pytest'}]]) {
    const {github, calls} = client({jobs});
    await assert.rejects(checkCI({github, context, sha, docs: true}), /CI ready/);
    assert.deepEqual(calls, ['runs', 'runs', 'jobs']);
  }
});

test('missing or expired required artifacts block publication independently and together', async () => {
  for (const options of [{docs: true}, {distributions: true}, {docs: true, distributions: true}]) {
    const required = [options.docs && docs, options.distributions && distributions].filter(Boolean);
    for (const artifact of required) {
      for (const artifacts of [
        [docs, distributions].filter(item => item !== artifact),
        [docs, distributions].map(item => item === artifact ? {...item, expired: true} : item),
      ]) {
        const {github} = client({artifacts});
        await assert.rejects(checkCI({github, context, sha, ...options}), new RegExp(artifact.name + ' artifact'));
      }
    }
    for (const artifacts of [[], [{name: 'unrelated', expired: false}]]) {
      const {github} = client({artifacts});
      await assert.rejects(checkCI({github, context, sha, ...options}), new RegExp(required[0].name + ' artifact'));
    }
  }
});

test('a PyPI retry requires CI distributions without requiring an old documentation artifact', async () => {
  const {github, calls} = client({artifacts: [distributions]});
  assert.equal(await checkCI({github, context, sha, distributions: true}), successfulRun.id);
  assert.deepEqual(calls, ['runs', 'runs', 'jobs', 'artifacts']);
  await assert.rejects(checkCI({github: client({artifacts: [docs]}).github, context, sha, distributions: true}),
    /quite-admin-distributions artifact/);
});

test('required artifacts cannot fall back to an older successful CI run', async () => {
  for (const options of [{docs: true}, {distributions: true}, {docs: true, distributions: true}]) {
    const {github} = client({runs: [{...successfulRun, id: 43}, successfulRun]});
    const attempts = [];
    github.rest.actions.listWorkflowRunArtifacts = async ({run_id}) => {
      attempts.push(run_id);
      return run_id === 43 ? [] : [docs, distributions];
    };
    await assert.rejects(checkCI({github, context, sha, ...options}), /has no available .* artifact/);
    assert.deepEqual(attempts, [43]);
  }
});

test('GitHub API errors fail closed', async () => {
  const {github} = client();
  github.rest.actions.listWorkflowRuns = async () => { throw new Error('GitHub unavailable'); };
  await assert.rejects(checkCI({github, context, sha}), /GitHub unavailable/);
});

test('release, Pages and PyPI workflow scripts execute the shared gate before publication', async () => {
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const release = workflow('release.yml');
  const pypi = workflow('pypi.yml');
  const pages = workflow('pages.yml');
  const oldSha = process.env.RELEASE_SHA;
  process.env.RELEASE_SHA = sha;
  try {
    for (const [steps, required] of [
      [release.jobs.metadata.steps, [docs, distributions]],
      [pages.jobs.verify.steps, [docs]],
      [pypi.jobs.build.steps, [distributions]],
    ]) {
      const step = steps.find(step => step.with?.script?.includes('check-ci.cjs'));
      assert.ok(step, 'Publication must use the CI gate');
      const execute = new AsyncFunction('require', 'github', 'context', step.with.script);
      const requireFromRoot = createRequire(path.join(root, 'package.json'));
      await execute(requireFromRoot, client().github, context);
      await assert.rejects(execute(requireFromRoot, client({runs: []}).github, context), /master CI run/);
      for (const artifact of required) {
        const without = [docs, distributions].filter(item => item !== artifact);
        await assert.rejects(execute(requireFromRoot, client({artifacts: without}).github, context),
          new RegExp(artifact.name + ' artifact'));
      }
    }
  } finally {
    if (oldSha === undefined) delete process.env.RELEASE_SHA;
    else process.env.RELEASE_SHA = oldSha;
  }

  assert.deepEqual(release.jobs.publish.needs, 'metadata');
  assert.equal(release.jobs.publish.steps[0].with.ref, '${{ needs.metadata.outputs.sha }}');
  assert.ok(!Object.values(release.jobs).some(job => job.uses?.endsWith('/ci.yml')));
  const buildSteps = pypi.jobs.build.steps;
  const gate = buildSteps.findIndex(step => step.with?.script?.includes('check-ci.cjs'));
  const downloadIndex = buildSteps.findIndex(step => step.uses?.startsWith('actions/download-artifact@'));
  assert.ok(gate >= 0 && downloadIndex > gate, 'Validate CI before downloading its distributions');
  assert.equal(buildSteps[gate].id, 'ci');
  assert.match(buildSteps[gate].with.script, /return await check\(/);
  const download = buildSteps[downloadIndex];
  assert.equal(download.with.name, 'quite-admin-distributions');
  assert.equal(download.with['run-id'], '${{ steps.ci.outputs.result }}');
  assert.equal(download.with.path, 'dist');
  assert.ok(download.with['github-token']);
  const uploadIndex = buildSteps.findIndex(step => step.uses?.startsWith('actions/upload-artifact@'));
  assert.ok(uploadIndex > downloadIndex);
  assert.equal(buildSteps[uploadIndex].with.name, 'pypi-distributions');
  assert.deepEqual(pypi.jobs.publish.needs, 'build');
  for (const publication of [release, pages, pypi]) {
    for (const job of Object.values(publication.jobs)) {
      assert.ok(!job.uses?.endsWith('/distributions.yml'), 'Publication reuses existing CI distributions');
      assert.ok(!(job.steps || []).some(step => /\buv build\b/.test(step.run || '')),
        'Publication must not rebuild CI artifacts');
    }
  }
});

test('each native target tests the installed abi3 encoder and exports before upload', () => {
  const {native} = workflow('distributions.yml').jobs;
  assert.equal(native['runs-on'], '${{ matrix.os }}');
  assert.deepEqual(native.strategy.matrix.include, [
    {os: 'ubuntu-24.04', target: 'manylinux_x86_64'},
    {os: 'ubuntu-24.04-arm', target: 'manylinux_aarch64'},
    {os: 'macos-15', target: 'macosx_arm64'},
    {os: 'macos-15-intel', target: 'macosx_x86_64'},
    {os: 'windows-2025', target: 'win_amd64'},
  ]);
  const build = native.steps.find(step => step.uses?.startsWith('pypa/cibuildwheel@'));
  assert.equal(build.with.only, 'cp311-${{ matrix.target }}');
  assert.equal(build.env.CIBW_ENVIRONMENT, 'HATCH_BUILD_HOOK_ENABLE_CUSTOM=1');
  assert.match(build.env.CIBW_TEST_COMMAND, /assert exports\._encode_xlsx_rows is _speedups\.encode_xlsx_rows/);
  assert.match(build.env.CIBW_TEST_COMMAND, /assert exports\._write_csv_rows is _speedups\.write_csv_rows/);
  assert.match(build.env.CIBW_TEST_COMMAND, /python -I -m pytest .*test_exports\.py.*test_spreadsheets\.py/);
  const upload = native.steps.find(step => step.uses?.startsWith('actions/upload-artifact@'));
  assert.ok(native.steps.indexOf(upload) > native.steps.indexOf(build));
  assert.equal(upload.with.name, 'native-${{ matrix.target }}');
  assert.equal(upload.with.path, 'wheelhouse/*-cp311-abi3-*.whl');
  assert.equal(upload.with['if-no-files-found'], 'error');
});

test('full CI verifies the universal pair and all native wheels before uploading one release artifact', () => {
  const distributionsWorkflow = workflow('distributions.yml');
  assert.ok(distributionsWorkflow.on.includes('workflow_call'));
  assert.equal(distributionsWorkflow.jobs.distributions.needs, 'native');
  const steps = distributionsWorkflow.jobs.distributions.steps;
  const builds = steps.filter(step => step.run === 'uv build');
  assert.equal(builds.length, 1);
  const download = steps.find(step => step.uses?.startsWith('actions/download-artifact@'));
  assert.deepEqual(download.with, {pattern: 'native-*', 'merge-multiple': true, path: 'dist'});
  const checkIndex = steps.findIndex(step => step.run?.includes('scripts/check_distributions.py'));
  assert.ok(checkIndex > steps.indexOf(builds[0]));
  assert.ok(checkIndex > steps.indexOf(download));
  assert.match(steps[checkIndex].run, /twine check --strict dist\/\*/);
  assert.match(steps[checkIndex].run, /uv run --no-project python scripts\/check_distributions\.py --require-native/);
  const uploadIndex = steps.findIndex(step => step.uses?.startsWith('actions/upload-artifact@'));
  assert.ok(uploadIndex > checkIndex);
  assert.equal(steps[uploadIndex].with.name, 'quite-admin-distributions');
  assert.deepEqual(steps[uploadIndex].with.path.trim().split('\n'), ['dist/*.whl', 'dist/*.tar.gz']);
  assert.equal(steps[uploadIndex].with['if-no-files-found'], 'error');
});

test('Pages deploys the selected CI artifact without rebuilding or testing it', () => {
  const pages = workflow('pages.yml');
  assert.deepEqual(pages.on.workflow_run, {workflows: ['release', 'ci'], types: ['completed']});
  assert.match(pages.jobs.verify.if, /conclusion == 'success'/);
  assert.match(pages.jobs.verify.if, /head_repository.full_name == github.repository/);
  assert.match(pages.jobs.verify.if, /head_branch == 'master'/);
  assert.match(pages.jobs.verify.if, /name == 'release'/);
  assert.match(pages.jobs.verify.if, /name == 'ci'/);
  assert.equal(pages.jobs.verify.steps[0].with.ref, '${{ github.event.workflow_run.head_sha }}');
  assert.equal(pages.jobs.verify.steps[0].with['fetch-depth'], 0);
  const target = pages.jobs.verify.steps.find(step => step.id === 'target');
  assert.match(target.with.script, /check-docs-deployment\.cjs/);
  const gate = pages.jobs.verify.steps.find(step => step.id === 'ci');
  assert.equal(gate.if, "steps.target.outputs.result == 'true'");
  assert.deepEqual(pages.jobs.prepare.needs, 'verify');
  assert.equal(pages.jobs.prepare.if, "needs.verify.outputs.deploy == 'true'");
  const steps = pages.jobs.prepare.steps;
  const download = steps.find(step => step.uses?.startsWith('actions/download-artifact@'));
  assert.equal(download.with.name, 'quite-admin-docs');
  assert.equal(download.with['run-id'], '${{ needs.verify.outputs.ci-run-id }}');
  assert.ok(download.with['github-token']);
  const upload = steps.find(step => step.uses?.startsWith('actions/upload-pages-artifact@'));
  assert.ok(download.with.path);
  assert.equal(upload.with.path, download.with.path);
  assert.ok(!steps.some(step => step.run));
  assert.deepEqual(pages.jobs.deploy.needs, 'prepare');

  const ci = workflow('ci.yml');
  assert.deepEqual(ci.on.push.branches, ['**']);
  assert.ok(!('workflow_call' in ci.on));
});

test('documentation CI builds and tests the complete site before uploading it for Pages', () => {
  const {steps} = workflow('docs.yml').jobs.docs;
  const artifact = steps.find(step => step.uses?.startsWith('actions/upload-artifact@'));
  const required = ['npm run docs:build', 'npm run demo:build', 'node site/build.mjs', 'npm --prefix site test'];
  const checks = steps.slice(0, steps.indexOf(artifact)).filter(step => required.includes(step.run));
  assert.deepEqual(checks.map(step => step.run), required);
  assert.ok(checks.every(step => !step.if && !step['continue-on-error']));
  assert.equal(artifact.with.name, docs.name);
  assert.equal(artifact.with.path, 'site/dist');
  assert.equal(artifact.with['if-no-files-found'], 'error');
  assert.equal(artifact.with['include-hidden-files'], true, 'Keep .nojekyll in the CI artifact');
});

function docsDeploymentClient({master = sha, paths = ['docs/en/interface.md'], ancestor = true,
  release = {tag_name: 'v0.8.17', published_at: '2026-11-11T00:00:00Z', draft: false, prerelease: false}} = {}) {
  const base = 'b'.repeat(40);
  const calls = [];
  return {
    calls,
    github: {rest: {
      git: {getRef: async params => {
        assert.deepEqual(params, {...context.repo, ref: 'heads/master'});
        calls.push('master');
        return {data: {object: {sha: master}}};
      }},
      repos: {getLatestRelease: async params => {
        assert.deepEqual(params, context.repo);
        calls.push('release');
        return {data: release};
      }},
    }},
    git: args => {
      calls.push(args);
      if (args[0] === 'rev-parse') {
        assert.deepEqual(args, ['rev-parse', '--verify', `refs/tags/${release.tag_name}^{commit}`]);
        return Buffer.from(base + '\n');
      }
      if (args[0] === 'merge-base') {
        assert.deepEqual(args, ['merge-base', '--is-ancestor', base, sha]);
        if (!ancestor) throw Object.assign(new Error('Not an ancestor'), {status: 1});
        return Buffer.from('');
      }
      assert.deepEqual(args, ['diff', '--name-only', '--no-renames', '-z', base, sha, '--']);
      return Buffer.from(paths.map(path => path + '\0').join(''));
    },
  };
}

test('docs-only master updates can publish without changing the package or its tag', async () => {
  const paths = ['docs/en/interface.md', 'docs/ru/interface.md', 'docs/assets/screenshots/overview.png',
    'docs/assets/walkthrough.gif', 'README.md', 'AGENTS.md', '.github/workflows/pages.yml',
    'scripts/check-docs-deployment.cjs', 'scripts/capture_screenshots.mjs',
    'scripts/screenshot_app.py', 'tests/ci.test.cjs'];
  const options = docsDeploymentClient({paths});
  assert.equal(await checkDocsDeployment({...options, context, sha}), true);
});

test('the site and its documentation tooling can publish without a package release', async () => {
  const paths = ['site/package.json', 'site/build.mjs', 'site/site.test.mjs', 'site/public/demo/entry.js',
    'site/public/assets/social-ru.png', 'docs/redirects.yaml', '.github/workflows/docs.yml',
    'scripts/check-docs.mjs', 'scripts/select-ci.cjs', 'tests/test_examples.py'];
  assert.equal(await checkDocsDeployment({...docsDeploymentClient({paths}), context, sha}), true);
});

test('runtime, demo, package and unrelated tooling changes require the release route', async () => {
  for (const path of ['src/quite_admin/admin.py', 'demo/app.js', 'pyproject.toml', 'uv.lock',
    'package.json', 'package-lock.json', 'scripts/build_demo.py', 'scripts/other.py',
    'site-tools/build.js', 'examples/quickstart.py', 'scripts/check-ci.cjs', 'scripts/ci-ready.cjs',
    '.github/workflows/ci.yml', '.github/workflows/distributions.yml',
    'tests/test_admin.py', '.github/workflows/release.yml', '.github/workflows/pypi.yml']) {
    const options = docsDeploymentClient({paths: ['site/home.mjs', 'docs/en/interface.md', path]});
    assert.equal(await checkDocsDeployment({...options, context, sha}), false, path);
  }
  assert.equal(await checkDocsDeployment({...docsDeploymentClient({paths: []}), context, sha}), false);
});

test('stale master completions and commits outside the released history cannot deploy docs', async () => {
  const stale = docsDeploymentClient({master: 'c'.repeat(40)});
  assert.equal(await checkDocsDeployment({...stale, context, sha}), false);
  assert.deepEqual(stale.calls, ['master']);
  const unrelated = docsDeploymentClient({ancestor: false});
  assert.equal(await checkDocsDeployment({...unrelated, context, sha}), false);
  assert.ok(!unrelated.calls.some(call => Array.isArray(call) && call[0] === 'diff'));
});

test('unpublished releases, missing history and API errors fail closed for documentation', async () => {
  for (const change of [{draft: true}, {prerelease: true}, {published_at: null},
    {tag_name: 'master'}, {tag_name: 'v0.8.17^{tree}'}]) {
    const options = docsDeploymentClient();
    options.github.rest.repos.getLatestRelease = async () => ({data: {
      tag_name: 'v0.8.17', published_at: '2026-11-11T00:00:00Z', ...change,
    }});
    await assert.rejects(checkDocsDeployment({...options, context, sha}), /finalized published version tag/);
  }
  for (const failure of ['master API unavailable', 'release API unavailable', 'release tag missing']) {
    const options = docsDeploymentClient();
    const fail = () => { throw new Error(failure); };
    if (failure.startsWith('master')) options.github.rest.git.getRef = fail;
    else if (failure.startsWith('release API')) options.github.rest.repos.getLatestRelease = fail;
    else options.git = fail;
    await assert.rejects(checkDocsDeployment({...options, context, sha}), new RegExp(failure));
  }
  await assert.rejects(checkDocsDeployment({...docsDeploymentClient(), context, sha: 'master'}), /full commit SHA/);
});

test('Pages rejects an older CI completion even when the latest exact-SHA master run is green', async () => {
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const step = workflow('pages.yml').jobs.verify.steps.find(step => step.id === 'ci');
  const execute = new AsyncFunction('require', 'github', 'context', step.with.script);
  const requireFromRoot = createRequire(path.join(root, 'package.json'));
  const oldSha = process.env.RELEASE_SHA;
  process.env.RELEASE_SHA = sha;
  try {
    const event = id => ({...context, payload: {workflow_run: {name: 'ci', id}}});
    assert.equal(await execute(requireFromRoot, client().github, event(42)), 42);
    await assert.rejects(execute(requireFromRoot, client().github, event(41)), /latest successful master CI/);
  } finally {
    if (oldSha === undefined) delete process.env.RELEASE_SHA;
    else process.env.RELEASE_SHA = oldSha;
  }
});

test('local release-to-head diff checks every file and both sides of a runtime rename', async () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'quite-admin-docs-deployment-'));
  const git = args => execFileSync('git', args, {cwd: directory, maxBuffer: 16 * 1024 * 1024});
  try {
    git(['init', '--quiet']);
    git(['config', 'user.email', 'docs-tests@example.invalid']);
    git(['config', 'user.name', 'Documentation checks']);
    mkdirSync(path.join(directory, 'src'));
    mkdirSync(path.join(directory, 'docs'));
    mkdirSync(path.join(directory, 'site'));
    writeFileSync(path.join(directory, 'site/home.mjs'), 'export const title = "Docs";\n');
    writeFileSync(path.join(directory, 'src/runtime.py'), 'runtime = True\n');
    writeFileSync(path.join(directory, 'docs/old.png'), 'old screenshot\n');
    git(['add', '.']);
    git(['commit', '--quiet', '-m', 'release']);
    git(['tag', 'v0.8.17']);
    rmSync(path.join(directory, 'docs/old.png'));
    for (let index = 0; index < 350; index++) {
      writeFileSync(path.join(directory, `docs/page-${index}.md`), '# Documentation\n');
    }
    git(['add', '-A']);
    git(['commit', '--quiet', '-m', 'refresh documentation']);
    const docsSha = git(['rev-parse', 'HEAD']).toString().trim();
    assert.equal(await checkDocsDeployment({
      ...docsDeploymentClient({master: docsSha}), git, context, sha: docsSha,
    }), true);
    for (const [from, to] of [
      ['src/runtime.py', 'docs/runtime.py'],
      ['src/runtime.py', 'site/runtime.py'],
      ['site/home.mjs', 'src/home.mjs'],
    ]) {
      git(['checkout', '--quiet', '--detach', docsSha]);
      git(['mv', from, to]);
      git(['commit', '--quiet', '-m', 'rename across the documentation boundary']);
      const renamedSha = git(['rev-parse', 'HEAD']).toString().trim();
      assert.equal(await checkDocsDeployment({
        ...docsDeploymentClient({master: renamedSha}), git, context, sha: renamedSha,
      }), false, `${from} -> ${to}`);
    }
  } finally {
    rmSync(directory, {recursive: true, force: true});
  }
});

test('selective green CI cannot authorize a release, even with a documentation artifact', async () => {
  for (const jobs of [[ready], [ready, {...releaseReady, conclusion: 'skipped'}],
    [ready, {...releaseReady, conclusion: 'failure'}],
    [ready, {...releaseReady, status: 'in_progress'}]]) {
    const {github, calls} = client({jobs});
    await assert.rejects(checkCI({github, context, sha, docs: true}), /Release ready/);
    assert.ok(!calls.includes('artifacts'));
  }
});

test('a full manual master run validates the exact release SHA and supplies its docs', async () => {
  const manual = {...successfulRun, id: 43, event: 'workflow_dispatch'};
  const {github} = client({runs: [manual, successfulRun]});
  assert.equal(await checkCI({github, context, sha, docs: true}), manual.id);
});

test('the latest push or manual attempt wins, without falling back to an older full run', async () => {
  for (const event of ['push', 'workflow_dispatch']) {
    for (const latest of [
      {conclusion: 'failure'}, {status: 'in_progress', conclusion: null},
    ]) {
      const {github} = client({runs: [
        {...successfulRun, id: 43, event, ...latest},
        {...successfulRun, event: event === 'push' ? 'workflow_dispatch' : 'push'},
      ]});
      await assert.rejects(checkCI({github, context, sha}), /master CI run/);
    }
  }
  const {github} = client({runs: [
    {...successfulRun, id: 43}, {...successfulRun, event: 'workflow_dispatch'},
  ], jobs: [ready]});
  await assert.rejects(checkCI({github, context, sha}), /Release ready/);
});

const selected = plan => Object.entries(plan).filter(([, enabled]) => enabled).map(([name]) => name).sort();

test('documentation, Python, UI, browser tests and dependency changes select their consumers', () => {
  const runtime = ['tests', 'docs', 'javascript', 'browser', 'databases', 'compatibility'];
  const cases = [
    [['docs/en/releases.md', 'docs/ru/releases.md', 'README.md'], ['docs']],
    [['docs/_assets/script/quite-admin-theme.js'], ['docs']],
    [['site/build.mjs', 'site/public/demo/entry.js', 'site/site.test.mjs'], ['docs']],
    [['scripts/prepare-pages.mjs'], ['docs']],
    [['pyproject.toml'], [...runtime, 'security', 'python-audit']],
    [['uv.lock'], [...runtime, 'security', 'python-audit']],
    [['package-lock.json'], ['docs', 'javascript', 'browser', 'security', 'node-audit']],
    [['package.json'], ['docs', 'javascript', 'browser', 'security', 'node-audit']],
    [['src/quite_admin/admin.py'], runtime],
    [['src/quite_admin/static/admin.css'], runtime.filter(name => name !== 'databases')],
    [['src/quite_admin/templates/quite_admin/base.html'], runtime.filter(name => name !== 'databases')],
    [['demo/app.js'], ['docs', 'javascript', 'browser']],
    [['tests/browser/bulk.spec.mjs'], ['browser']],
    [['playwright.config.mjs'], ['browser']],
    [['tests/forms.test.cjs'], ['javascript']],
    [['tests/test_filters.py'], ['tests', 'databases', 'compatibility']],
    [['tests/helpers.py'], ['tests', 'databases', 'compatibility', 'browser']],
    [['api/modern-0.4.json'], ['tests', 'compatibility']],
    [['.gitignore'], []],
    [[], []],
  ];
  for (const [paths, expected] of cases) {
    assert.deepEqual(selected(selectJobs(paths)), expected.sort(), paths.join(', '));
  }
});

test('mixed changes select the union; CI changes, unknown paths and manual runs select everything', () => {
  assert.deepEqual(selected(selectJobs(['README.md', 'tests/browser/bulk.spec.mjs'])), ['browser', 'docs']);
  assert.deepEqual(selected(selectJobs(['pyproject.toml', 'package.json'])), [...groups, ...audits].sort());
  for (const paths of [['.github/workflows/ci.yml'], ['scripts/select-ci.cjs'],
    ['scripts/ci-ready.cjs'], ['scripts/check-ci.cjs'], ['tests/ci.test.cjs'], ['new-build-input']]) {
    assert.ok(Object.values(selectJobs(paths)).every(Boolean), paths.join(', '));
  }
  assert.ok(Object.values(selectJobs([], {full: true})).every(Boolean));
});

function results(plan) {
  return {
    changes: {result: 'success', outputs: {
      plan: JSON.stringify(plan), full: String(Object.values(plan).every(Boolean)),
    }},
    metadata: {result: 'success'},
    distributions: {result: Object.values(plan).every(Boolean) ? 'success' : 'skipped'},
    ...Object.fromEntries(groups.map(group => [group, {result: plan[group] ? 'success' : 'skipped'}])),
  };
}

test('CI ready accepts planned skips but rejects selected skipped, failed or cancelled checks', () => {
  for (const plan of [selectJobs(['README.md']), selectJobs([]), selectJobs([], {full: true})]) {
    assert.doesNotThrow(() => validateResults(results(plan)));
    for (const group of groups.filter(group => plan[group])) {
      for (const result of ['skipped', 'failure', 'cancelled', undefined]) {
        const needs = results(plan);
        needs[group].result = result;
        assert.throws(() => validateResults(needs), /Required checks/);
      }
    }
  }
});

test('CI ready requires verified distributions for full CI and a planned skip for selective PRs', () => {
  for (const [plan, invalid] of [
    [selectJobs([], {full: true}), ['skipped', 'failure', 'cancelled', undefined]],
    [selectJobs(['README.md']), ['success', 'failure', 'cancelled', undefined]],
  ]) {
    for (const result of invalid) {
      const needs = results(plan);
      needs.distributions.result = result;
      assert.throws(() => validateResults(needs), /Required checks.*distributions/);
    }
  }
  const missing = results(selectJobs([], {full: true}));
  delete missing.distributions;
  assert.throws(() => validateResults(missing), /Required checks.*distributions/);
});

test('selection, metadata failures and incomplete/inconsistent plans fail closed', () => {
  for (const job of ['changes', 'metadata']) {
    for (const state of ['failure', 'cancelled', 'skipped']) {
      const needs = results(selectJobs(['README.md']));
      needs[job].result = state;
      assert.throws(() => validateResults(needs), /must succeed/);
    }
  }
  for (const plan of [{}, {docs: true}, {...selectJobs([]), tests: 'false'},
    {...selectJobs([]), security: true}]) {
    assert.throws(() => validateResults(results(plan)), /Invalid CI selection/);
  }
  const needs = results(selectJobs(['README.md']));
  needs.changes.outputs.full = 'true';
  assert.throws(() => validateResults(needs), /Invalid CI selection/);
  const unexpected = results(selectJobs(['README.md']));
  unexpected.tests.result = 'success';
  assert.throws(() => validateResults(unexpected), /Required checks/);
});

test('every branch push, manual or unknown event requests full validation without reading Git', () => {
  const unexpectedGit = () => { throw new Error('Git should not be called'); };
  for (const [event, data] of [
    ['workflow_dispatch', {}], ['schedule', {}], ['push', {}],
    ['push', {ref: 'refs/heads/master', before: sha, after: 'b'.repeat(40)}],
    ['push', {ref: 'refs/heads/feature/nested', before: sha, after: 'b'.repeat(40)}],
    ['push', {before: '0'.repeat(40), after: sha}],
    ['push', {before: '--invalid', after: sha}],
  ]) {
    let reads = 0;
    const paths = changedPaths(event, data, () => { reads++; return unexpectedGit(); });
    assert.equal(reads, 0, event);
    assert.equal(paths, null, event);
    assert.ok(Object.values(selectJobs(paths || [], {full: paths === null})).every(Boolean), event);
  }
});

test('invalid or unavailable PR diffs fail safe to full validation', () => {
  for (const data of [
    {}, {pull_request: {base: {sha: '0'.repeat(40)}, head: {sha}}},
    {pull_request: {base: {sha: '--invalid'}, head: {sha}}},
  ]) {
    let reads = 0;
    assert.equal(changedPaths('pull_request', data, () => { reads++; return Buffer.from('README.md\0'); }), null);
    assert.equal(reads, 0);
  }
  let reads = 0;
  assert.equal(changedPaths('pull_request', {pull_request: {base: {sha}, head: {sha}}}, () => {
    reads++;
    throw new Error('Missing PR merge base');
  }), null);
  assert.equal(reads, 1);
});

test('selector CLI emits a full plan and both audits for branch pushes, manual runs and unknown events', () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'quite-admin-ci-events-'));
  try {
    for (const [index, [name, data]] of [
      ['push', {ref: 'refs/heads/master', before: sha, after: 'b'.repeat(40)}],
      ['push', {ref: 'refs/heads/feature/nested', before: sha, after: 'b'.repeat(40)}],
      ['push', {ref: 'refs/heads/new-branch', before: '0'.repeat(40), after: sha}],
      ['workflow_dispatch', {}], ['schedule', {}], ['pull_request', {}],
    ].entries()) {
      const event = path.join(directory, `event-${index}.json`);
      const output = path.join(directory, `output-${index}`);
      const summary = path.join(directory, `summary-${index}`);
      writeFileSync(event, JSON.stringify(data));
      execFileSync(process.execPath, [path.join(root, 'scripts/select-ci.cjs')], {
        cwd: directory, env: {...process.env, GITHUB_EVENT_NAME: name,
          GITHUB_EVENT_PATH: event, GITHUB_OUTPUT: output, GITHUB_STEP_SUMMARY: summary},
      });
      const outputs = Object.fromEntries(readFileSync(output, 'utf8').trim().split('\n').map(line => {
        const index = line.indexOf('=');
        return [line.slice(0, index), line.slice(index + 1)];
      }));
      assert.equal(outputs.full, 'true', name);
      assert.deepEqual(JSON.parse(outputs.plan), selectJobs([], {full: true}), name);
      for (const group of [...groups, ...audits]) assert.equal(outputs[group], 'true', `${name}: ${group}`);
      assert.match(readFileSync(summary, 'utf8'), /Full validation/);
    }
  } finally {
    rmSync(directory, {recursive: true, force: true});
  }
});

test('real PR diffs remain selective across multiple commits, deletions, renames and merge bases', () => {
  const directory = mkdtempSync(path.join(tmpdir(), 'quite-admin-ci-'));
  const git = args => execFileSync('git', ['-C', directory,
    '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
    '-c', 'user.name=CI Tests', '-c', 'user.email=ci@example.invalid', ...args]);
  const commit = () => {
    git(['add', '.']);
    git(['commit', '-qm', 'fixture']);
    return git(['rev-parse', 'HEAD']).toString().trim();
  };
  try {
    git(['init', '-q', '--initial-branch=master']);
    for (const name of ['guide.md', 'old-name.md', 'removed.py']) writeFileSync(path.join(directory, name), 'initial');
    const base = commit();
    writeFileSync(path.join(directory, 'guide.md'), 'updated');
    commit();
    renameSync(path.join(directory, 'old-name.md'), path.join(directory, 'new name\nwith newline.py'));
    rmSync(path.join(directory, 'removed.py'));
    const head = commit();
    const paths = changedPaths('pull_request', {pull_request: {base: {sha: base}, head: {sha: head}}}, git);
    assert.deepEqual(paths.sort(), ['guide.md', 'old-name.md', 'removed.py', 'new name\nwith newline.py'].sort());

    git(['checkout', '-qb', 'feature', base]);
    writeFileSync(path.join(directory, 'guide.md'), 'feature docs');
    const feature = commit();
    git(['checkout', '-q', 'master']);
    writeFileSync(path.join(directory, 'target-only.py'), 'master change');
    const target = commit();
    assert.deepEqual(changedPaths('pull_request', {
      pull_request: {base: {sha: target}, head: {sha: feature}},
    }, git), ['guide.md']);

    const event = path.join(directory, 'event.json');
    const output = path.join(directory, 'output');
    const summary = path.join(directory, 'summary');
    writeFileSync(event, JSON.stringify({pull_request: {base: {sha: target}, head: {sha: feature}}}));
    execFileSync(process.execPath, [path.join(root, 'scripts/select-ci.cjs')], {
      cwd: directory, env: {...process.env, GITHUB_EVENT_NAME: 'pull_request',
        GITHUB_EVENT_PATH: event, GITHUB_OUTPUT: output, GITHUB_STEP_SUMMARY: summary},
    });
    const outputs = Object.fromEntries(readFileSync(output, 'utf8').trim().split('\n').map(line => {
      const index = line.indexOf('=');
      return [line.slice(0, index), line.slice(index + 1)];
    }));
    assert.equal(outputs.full, 'false');
    assert.deepEqual(JSON.parse(outputs.plan), selectJobs(['guide.md']));
    assert.match(readFileSync(summary, 'utf8'), /\| docs \| yes \|/);
  } finally {
    rmSync(directory, {recursive: true, force: true});
  }
});

test('workflow routing matches the selection plan and release gate waits for all checks', () => {
  const ci = workflow('ci.yml');
  for (const group of groups) {
    assert.equal(ci.jobs[group].needs, 'changes');
    assert.equal(ci.jobs[group].if, `needs.changes.outputs.${group} == 'true'`);
    assert.equal(ci.jobs.changes.outputs[group], '${{ steps.select.outputs.' + group + ' }}');
    assert.ok(ci.jobs.ready.needs.includes(group));
    assert.ok(workflow(ci.jobs[group].uses.split('/').at(-1)).on.includes?.('workflow_call') ||
      'workflow_call' in workflow(ci.jobs[group].uses.split('/').at(-1)).on);
  }
  assert.equal(ci.jobs.changes.steps[0].with['fetch-depth'], 0);
  assert.equal(ci.jobs.ready.if, 'always()');
  assert.equal(ci.jobs.ready.steps.at(-1).run, 'node scripts/ci-ready.cjs');
  assert.ok(ci.jobs.ready.needs.includes('distributions'));
  assert.equal(ci.jobs.distributions.needs, 'changes');
  assert.equal(ci.jobs.distributions.if, "needs.changes.outputs.full == 'true'");
  assert.equal(ci.jobs.distributions.uses, './.github/workflows/distributions.yml');
  assert.equal(ci.jobs['release-ready'].name, 'Release ready');
  assert.deepEqual(ci.jobs['release-ready'].needs, ['changes', 'ready']);
  assert.match(ci.jobs['release-ready'].if, /always\(\).*outputs.full == 'true'.*ready.result == 'success'/);
  assert.ok(!('paths' in ci.on.push) && !('paths-ignore' in ci.on.push));
  assert.ok(!('tags' in ci.on.push) && !('tags-ignore' in ci.on.push));
  assert.deepEqual(workflow('release.yml').on.push.tags, ['v*']);
  assert.ok(ci.jobs.metadata.steps.some(step => step.run === 'python scripts/check_release.py'));
  assert.ok(workflow('javascript.yml').jobs.javascript.steps.some(step => step.run === 'node --test tests/ci.test.cjs'));
  for (const audit of audits) {
    assert.equal(ci.jobs.security.with[audit], '${{ needs.changes.outputs.' + audit + " == 'true' }}");
  }
});

test('dependency audits are separated by ecosystem while scheduled scans retain both', () => {
  const security = workflow('security.yml');
  const condition = (job, event, python, node) => new Function('github', 'inputs',
    `return ${security.jobs[job].if.replaceAll('inputs.python-audit', 'inputs.python')
      .replaceAll('inputs.node-audit', 'inputs.node')}`)(
    {event_name: event}, {python, node});
  for (const event of ['push', 'pull_request']) {
    assert.equal(condition('python-audit', event, true, false), true);
    assert.equal(condition('documentation-audit', event, true, false), false);
    assert.equal(condition('python-audit', event, false, true), false);
    assert.equal(condition('documentation-audit', event, false, true), true);
  }
  for (const event of ['schedule', 'workflow_dispatch']) {
    assert.equal(condition('python-audit', event, false, false), true);
    assert.equal(condition('documentation-audit', event, false, false), true);
  }
  assert.equal(security.on.schedule.length, 1);
});
