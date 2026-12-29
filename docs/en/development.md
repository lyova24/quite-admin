# Development and compatibility

## Readable implementation

Use explicit constructors for validation and derived defaults. `Field`, `ModelSchema`,
`RecordAction` and `Theme` use ordinary assignments; there are no post-init callbacks or
frozen-object mutations. They remain dataclasses for equality, representation and
`dataclasses.replace()`. They are mutable configuration objects: finish constructing them
before serving requests. Do not mutate registered metadata during requests; use
`Admin.configure()` to replace collection options. Constructor validation does not run on
later attribute assignments. These objects are unhashable. Request operation snapshots,
identities, query objects and write guards have independent immutable contracts.

Use explicit branches and loops for transaction selection and compound query conditions.
Keep ORM reflection and async boundaries where their contracts require them; avoid
introducing an abstraction solely to save a few lines.

Release history and migration instructions
live in `CHANGELOG.md`; see [public API guarantees](api-stability.md) for compatibility rules. Run `python scripts/check_api.py --profile modern` before committing;
GINO checks run separately with `--profile gino`. Version updates do not publish a release.

## Python support

The Python test matrix runs the complete SQLite suite and API checks on **CPython 3.11–3.15** without `continue-on-error`. The Python 3.12 job also runs Ruff, the list
benchmark and tests for optional logging backends.
Branch pushes and pull requests select checks by changed file. A manual `ci.yml`
run includes all groups on any branch. Publication requires a manual run on `master`.
See [CI selection and release gates](releases.md#required-checks-and-artifacts).

Python 3.14.7 and 3.15.2 have also been verified locally.
Free-threaded builds and alternative Python implementations do not have a separate test matrix.

To select an interpreter:

```bash
uv sync --locked --python 3.14
uv run pytest -q

uv sync --locked --python 3.15
uv run pytest -q
```

Use uv 0.13.6 or newer if an older uv installation only offers a Python 3.15 prerelease.
The package keeps Python 3.11 as its minimum supported version.

The [dependency endpoint matrix](dependency-compatibility.md) checks supported lower
bounds and newly resolved versions in addition to the ordinary lockfile. Tests use
`httpx.ASGITransport` and each example's real framework lifespan context. This keeps the
same HTTP/lifecycle coverage across Starlette 0.x and 1.x without depending on different
TestClient HTTP libraries. Pytest treats `DeprecationWarning` as an error; dependency
warnings are not suppressed.

## Run checks

```bash
uv sync --locked
uv run pytest -q
uv run ruff check src tests examples scripts
uv run ruff format --check src tests examples scripts
```

Integration tests exercise SQLite CRUD with synchronous and asynchronous SQL reflection,
synchronous and asynchronous SQLAlchemy/SQLModel, Tortoise and Peewee under FastAPI and Litestar.
They also cover CSRF, mass assignment, read-only fields, XSS escaping, permissions,
rollback, templates, host sessions, composite keys, proxy prefixes, stale edits,
relationship lookups, list filters and permission-filtered diagram metadata.

PostgreSQL 17 and MySQL 8.4 have dedicated [contract jobs](data-safety.md).
Both databases have passed local contract runs.
The lockfile verifies pinned versions; the separate endpoint workflow tests exact runtime
floors and fresh resolutions. See [dependency compatibility](dependency-compatibility.md)
for commands, ranges and artifact interpretation.

Run `uv run python scripts/benchmark_lists.py` to compare authenticated list responses
on a temporary SQLite database with 40 columns and 100 displayed rows. CI runs this
on Python 3.12. It checks SQL counts and HTML size limits for the default list, a list
with deferred text and no total, and its partial response. The job summary reports
median and p95 latency over 30 requests per mode after warm-up. Compare timings on the
same machine under similar load. Timing differences alone do not fail CI.

## Build the Diplodoc documentation

English in `docs/en` is the primary source; Russian in `docs/ru` is its translation.
Both languages use the same page paths and matching `toc.yaml` navigation.

Use uv, Node.js 24+ and npm 11.5.1+. Run these commands from the repository root
to preview the complete site and check it in Chromium.

```bash
uv sync --locked
npm ci
npx playwright install chromium
npm --prefix site run build
npm --prefix site test
npm --prefix site run serve
```

Open `http://127.0.0.1:4173/` for English or `/ru/home.html` for Russian.
The build runs `npm run docs:build` and `npm run demo:build` before `node site/build.mjs`
assembles the landing pages, guides and public demo in `site/dist`. The demo at
`/demo/en.html` or `/demo/ru.html` opens without sign-in.

For a documentation-only preview, run `npm run docs:build` followed by
`npm run docs:serve`. The server serves `build/docs` on port 8001.
To test the original demo from `demo/`, run `npm run demo:build` between those
commands. Only that test fixture at `http://127.0.0.1:8001/demo/` uses `admin` / `admin`.

The documentation opens in dark mode by default. Settings → Dark theme switches between
dark and light; Diplodoc preserves that choice in the current browser tab's session.
Both palettes are defined in `docs/theme.yaml`: charcoal surfaces and a vivid blue accent
in dark mode, pale neutral surfaces and a darker blue for readable links in light mode.
The native themizer also styles tables, code, notices and article navigation.
`docs/_assets/script/quite-admin-theme.js` supplies the initial mode;
`scripts/prepare-pages.mjs` places it before the content and viewer bundles to avoid a light flash.
The admin application and browser demo keep their own theme configuration.
The build clears `build/docs` first so pages removed from the source do not remain in the published site.

The build checks translation page coverage, internal links and Diplodoc warnings.
CI tests the assembled site in Chromium and uploads `site/dist` as `quite-admin-docs`.
Run `npm run demo:test` after changing the browser demo or shared scripts; it rebuilds
the fictional seed and checks relationship writes, stale edits, filter conditions,
schema layout, junction expansion and form control precision.

The separate `pages` workflow publishes this artifact to [quiteadmin.pro](https://quiteadmin.pro/)
after a release or a site update for the published version. For a site update,
the checked commit must remain the tip of `master`. Its complete diff from the
published release may contain only `docs/`, `site/` and explicitly allowed files.
For either route, run `ci.yml` manually on `master` for the exact commit.
Once **CI ready** and **Release ready** pass, Pages reuses that run's artifact.
Updating the site does not change the package version,
move a tag or upload to PyPI. The `workflow_run` trigger
keeps deployment on the default branch permitted by the `github-pages` environment.
See [release policy](releases.md) for the complete deployment conditions.
In repository Settings → Pages, select **GitHub Actions** as the source.
Do not select the repository root or source `docs` folder for a Jekyll build: Liquid treats Jinja
examples such as `{% extends %}` as its own tags. The generated artifact contains `.nojekyll`
and retains Diplodoc's `_bundle` assets.
Configuration lives in `docs/.yfm`; `package-lock.json` pins the CLI and its dependencies.
Add new pages to both language directories and both navigation files, and keep API
examples synchronized between translations.

## Refresh interface screenshots

After installing the Python and npm development dependencies and Chromium with
`npx playwright install chromium`, run from the repository root:

```bash
node scripts/capture_screenshots.mjs
```

The script replaces all 14 shared PNGs in `docs/assets/screenshots/` with captures
of the current Python example at 1440 × 1000. It starts its own local server on
port 8131, uses temporary SQLite databases with fictional records, and removes
them after capture. It never connects to an existing application or its database.
Set `QUITE_ADMIN_SCREENSHOT_PORT` to choose a free port and `QUITE_ADMIN_PYTHON`
to use an interpreter other than `.venv/bin/python`. Inspect the resulting images,
then run `npm run docs:build` to verify their published references.

## Browser and installed-package checks

`npm run browser:test` builds the static demo, starts disposable local servers and
runs the browser suite. Demo preparation finishes before the server-readiness timers
start. CI allows up to 120 seconds for each server to become ready and logs their
startup output and HTTP readiness probes; local runs retain a 30-second limit.
Install the pinned browsers first with `npx playwright install --with-deps`.
The fixture uses only fictional data in a temporary SQLite database.
On pushes and pull requests, Chromium, Firefox and WebKit run in the official Linux
container matching `@playwright/test`. It includes the browsers and system libraries.
The process user owns the home directory so Firefox can start. Manual runs use
macOS for WebKit to check native CSV and XLSX downloads.
All browser jobs retain failure screenshots and traces.

Python matrix jobs test the source checkout without building distributions. Automatic
distribution checks cover Linux and Windows, the universal wheel and sdist. Manual CI
checks the universal wheel and sdist in clean environments, including packaged resources
and FastAPI/Litestar mounting. It also builds and tests platform wheels with the C
extension for all platforms, including macOS. Manual CI saves all verified files in
`quite-admin-distributions`. After a
validated GitHub release, `pypi.yml` passes those files to its isolated upload job
without rebuilding them. See [publishing](releases.md) for target platforms.

Run these checks locally to build the universal Python wheel and sdist and verify
their metadata (version 2.4), contents and installation.

```bash
uv build
uvx --from 'twine>=6,<7' twine check --strict dist/*
uv run python scripts/check_distributions.py
```

### Build the CSV and XLSX extension {#build-the-xlsx-extension}

The Python encoder and the private C module `quite_admin._speedups` write worksheet
XML in batches of up to 64 rows and 131,072 characters of cell text before escaping.
A longer row forms its own batch. Python handles field formatting, permissions,
limits and ZIP compression in both builds. For CSV, Python passes up to 64 rows
per call to the extension, which writes at most 128 KiB per chunk and checks
the remaining output budget even when one cell spans multiple chunks.

To build a local wheel with the C module, use a GIL-enabled CPython 3.11–3.15 with
development headers and a C compiler. Run this command in a POSIX shell from the
repository root.

```bash
HATCH_BUILD_HOOK_ENABLE_CUSTOM=1 uv build --wheel
```

The resulting wheel in `dist/` has a `cp311-abi3` tag and a platform tag. The build
hook is off by default. See [CSV and XLSX acceleration](exports.md#xlsx-acceleration)
for how pip selects a build.

## Current limitations

File uploads and a row-level permission API are not implemented.
[Activity history](storage.md) records admin operations, with configurable recording levels;
it does not provide an atomic audit of all application writes. See [relationships](relationships.md)
for supported editors and their limits.
Built-in edit forms detect stale records atomically; custom adapters opt in through
`CheckedAdapter`. See [concurrent edits](configuration.md#concurrent-edits).
Custom pages currently support GET only.

Reflection cannot recover logical types lost in the SQL schema: a SQLite UUID may be
a string, and an enum may be an ordinary VARCHAR. Use an ORM adapter to preserve model types.
Auto-discovery requires imported model classes; it does not import the entire application.

## Frontend components

The interface uses Jinja templates, plain JavaScript and CSS without a frontend build.
Shared markup lives in `templates/quite_admin/_ui.html` (navigation, branding, CSRF
inputs, empty states and pagination), `_controls.html` (options and accessibility
attributes) and `_fields.html` (record fields). Import these macros with context so
translations, mount-aware URLs, field restrictions and custom field templates keep
working. These partials are internal; the existing template entry points and template
API version remain unchanged.

`forms.js` owns field enhancement and the control factory reused by inline edits and
the browser demo. Repeated enhancement of a live scope keeps one switch/JSON editor
per native control. Keep the cleanup callback when removing a scope: date pickers
release document/window listeners through it. `datetime.js` supplies the common
calendar, precision validation and popover lifecycle for forms and filter drafts.
Do not add dynamic script imports: built-in scripts keep the server's existing CSP
hashes and integrity attributes.

After frontend changes, run `npm run demo:test`, `npm run browser:test` and the Python
integration suite. Browser coverage includes repeated enhancement, exact submitted
JSON values, listener cleanup, hidden draft validation, keyboard operation and
JavaScript-disabled fallbacks.
