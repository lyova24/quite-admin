# quite-admin

- Support Python 3.11–3.15, FastAPI and Litestar. Keep the core ORM-independent; access data through adapters.
- Preserve authentication, authorization, CSRF, field restrictions and CSP. Never log passwords, tokens or record values.
- Document user-facing changes in both languages using the documentation rules below.
- Verify changed behavior with integration tests. Do not suppress dependency warnings.
- Python checks: `uv run pytest -q`, `uv run ruff check src tests examples scripts`, `uv run ruff format --check src tests examples scripts`.

## Documentation

### Structure and page placement

- Keep `docs/en` as the primary source and `docs/ru` as its complete translation. Both languages must have the same page paths and TOC order; translate navigation labels as well as content.
- Preserve Overview followed by these top-level sections in this order. Add feature documentation inside the appropriate existing section; changing the hierarchy belongs to a dedicated documentation-reorganization task.

| EN / RU section | Content and existing entry points |
| --- | --- |
| Getting started / Начало работы | Browser demo, existing-app setup (`quickstart.md`) and interface tour. |
| Integrations / Интеграции | Framework mounting, native ORM adapters and SQL reflection (`integration.md`, `gino.md`). |
| User guide / Руководство пользователя | Collections and fields, filters/search, relationships, exports and database schema. |
| Customization / Настройка и расширение | Appearance, styles, pages/templates, field controls, hooks/actions/services and custom data adapters. |
| Deployment / Развёртывание | Deployment setup, authentication/permissions, persistent storage/history and logging. |
| Reference / Справочник | Database and dependency compatibility, public API guarantees, architecture and contracts. |
| Contributing / Разработка библиотеки | Repository development, checks, release tooling and publishing policy. |

- Extend the relevant existing guide first. Create a page only for a distinct task that needs its own guide; add its EN/RU files and both `toc.yaml` entries together in the same section and order. Every page must be reachable from navigation.
- Keep existing page filenames, public URLs and linked heading anchors stable. Do not move, rename or delete pages as a side effect of adding a feature. Intentional URL changes need compatibility redirects and updates to inbound links in both languages.
- Keep two entry paths on `index.md` and in README. Let readers try the browser demo or connect an existing app through `quickstart.md`. Preserve the legacy `first-app.html` redirects. Place advanced configuration, compatibility matrices and contributor tooling in their guides.

### Content, links and assets

- Describe a user task, its prerequisites, a minimal working example and the expected result. Match actual public APIs, defaults and tested adapter/database support; explain material limitations where the user encounters them. Link to one canonical guide instead of duplicating detailed instructions across pages.
- Keep runnable examples synchronized with their EN/RU instructions and verify changed example behavior with integration tests. Use fictional local data; distinguish local HTTP settings from deployment settings and browser-only demonstrations from the real Python application.
- Use relative `.md` links inside Diplodoc so local builds and both languages work. In README, use full HTTPS URLs for documentation (`https://quiteadmin.pro/en/<page>.html` or the RU equivalent), repository files and images. Repository-relative file links break on PyPI.
- Link to `https://quiteadmin.pro/demo/en.html` or `https://quiteadmin.pro/demo/ru.html` for the public demo. It opens without sign-in. Keep instructions for the repository's `demo/` fixture and for Python applications separate.
- Use shared static screenshots under `docs/assets/screenshots/`. Promotional videos and animated previews are currently excluded; do not reintroduce them unless requested. Do not link to local paths, temporary files or generated `build/` output from published content.

### Verification

- Run `npm run docs:build` after documentation changes. Its strict build and `scripts/check-docs.mjs` must pass, including EN/RU page coverage, matching navigation order, internal links and README portability to PyPI. Fix the sources rather than weakening these checks.
- Run `npm --prefix site run build` and `npm --prefix site test` to verify the complete Pages artifact. The build includes `docs:build` and `demo:build`. CI uploads `site/dist` as `quite-admin-docs` for `https://quiteadmin.pro/`.
- When navigation or onboarding changes, inspect the rendered EN/RU pages and follow the entry links. Ensure existing public paths remain available and new pages/assets are included in the generated site.
- Documentation-only updates do not require a library version bump or publication; follow the versioning policy below.

## Versioning

- Use PEP 440-compatible `MAJOR.MINOR.PATCH` versions.
- `PATCH`: backward-compatible bug fixes, security fixes and runtime dependency fixes.
- `MINOR`: new features, options and adapters that preserve existing default behavior.
- `MAJOR`: incompatible public API or behavior changes, feature removal, or dropping Python / framework / ORM support. Before `1.0`, bump `MINOR` for these changes; moving to `1.0` requires a separate decision about API stability.
- Reset `MINOR` and `PATCH` when bumping `MAJOR`; reset `PATCH` when bumping `MINOR`.
- Documentation-only changes, tests, behavior-preserving refactoring and development tooling updates do not require a library version bump. A dependency upgrade alone does not imply `MAJOR`: assess the library's compatibility.
- Plan the version relative to the latest released version, choosing the highest applicable bump. If there is no release, use the previous recorded version. Bump once per batch of changes; the latest finalized release is `0.8.17` (2026-11-11); subsequent version-changing work must target a higher version using the rules above. Keep the version visible in README and record changes in CHANGELOG.md.
- The source of truth is `project.version` in `pyproject.toml`. Update `src/quite_admin/__init__.py::__version__` in sync and regenerate `uv.lock` with `uv lock`; check version references in the UI and documentation.
- Every version-changing commit must update `pyproject.toml`, README, `__version__` and `uv.lock` together. Never change only the displayed README version; verify that all library version references agree before committing.
- `package.json` and `package-lock.json` belong to documentation tooling and need not match the Python package version. Update lockfiles through their package managers.
- Document breaking changes and migration steps in EN/RU. Create release tags and publish only when explicitly requested by the user.
- Preserve the public API baseline in `api/*-0.4.json`; run `python scripts/check_api.py --profile modern`. Keep required adapter methods separate from optional capabilities and preserve template API 1. See `docs/en/api-stability.md` for deprecation and migration rules.
- Run `python scripts/check_release.py` before a version/release commit; finalize the changelog date before tagging. Tagged releases use `.github/workflows/release.yml`; version updates alone never publish.
- Branch pushes (including `master`) and pull requests select jobs by changed inputs. Check both sides of renames and deletions. For a reusable check workflow, run its checks and JavaScript workflow tests. Changes to shared CI or publication logic, unknown paths and unavailable diffs require all checks. Only superseded runs of the same PR may be cancelled automatically. `CI ready` requires every selected check to succeed and permits only planned skips. Keep `CI ready` required for merges; `Release ready` is optional for merges and runs only after a successful manual `ci.yml` run with all validation groups, both audits, the site build and distribution checks. Pushes and PRs use Linux for browsers and verify distributions on Linux and Windows without requesting macOS. Manual CI also requires native WebKit downloads on macOS and both macOS wheels tested on Apple silicon with Rosetta for Intel. Only manual builds upload the complete release distribution artifact. Preserve the weekly audits of both dependency ecosystems.
- GitHub releases retain only automatic source archives. Full CI builds one universal wheel/sdist pair in a dedicated job, validates strict Twine checks, metadata 2.4, clean installations and FastAPI/Litestar mounting, then uploads `quite-admin-distributions`. Never build packages in each Python matrix entry. For the exact tagged SHA, the latest `ci.yml` run among pushes and manual runs on `master` must be a successful manual run, including `CI ready` and `Release ready`, with available `quite-admin-docs` and `quite-admin-distributions` artifacts; PR runs and other branches cannot authorize publication. Start `ci.yml` manually on `master` while it points to the release SHA and wait for success before tagging. Releases never rerun the test matrix or rebuild artifacts. Retry that manual run to restore expired artifacts or start a new one while `master` still points to that SHA. After the release workflow succeeds, `pages.yml` publishes that full run's `quite-admin-docs` artifact. Keep Pages on `workflow_run` so deployment uses the default branch permitted by the `github-pages` environment, while the artifact matches the release SHA. Missing/unfinished/unsuccessful/incomplete CI or unavailable required artifacts block the release. The separate `pypi.yml` workflow rechecks the same full CI gate and distribution artifact for automatic and manual uploads, downloads that exact pair, passes the same files as `pypi-distributions` to the isolated upload job, and publishes through the `pypi` environment and Trusted Publishing. Never store a PyPI API token in the repository.
- Site and documentation updates may also publish Pages after a successful manual `ci.yml` run on `master`, without changing the library version, moving a tag or publishing a package. `scripts/check-docs-deployment.cjs` requires the completed CI commit to remain the current master head and descend from the latest published release. Its complete local diff from that release may contain only `docs/`, `site/` and files explicitly listed in the script. Runtime, `demo/`, package and unrelated tooling changes keep the release-only route. Pages reuses that exact latest CI run's `quite-admin-docs` artifact after the unchanged `CI ready` and `Release ready` gates. PRs, other branches, stale completions and failed CI cannot deploy. Unavailable history or API data fails closed. Preserve the narrow allowlist and both sides of renames.
