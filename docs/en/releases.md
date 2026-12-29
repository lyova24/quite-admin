# Releases and compatibility policy

Release history and migration instructions live in the repository [CHANGELOG](https://github.com/lyova24/quite-admin/blob/master/CHANGELOG.md). A version update alone does not create a tag or release.

## Version rules

- PATCH: compatible bug/security fixes and runtime dependency fixes.
- MINOR: compatible new features; before 1.0, also documented incompatible changes.
- MAJOR after 1.0: required API changes, feature removals or dropped runtime support.

Use the highest required bump once for a batch. Update `pyproject.toml`, public
`__version__`, `uv.lock`, README, UI and documentation references together. Before
the first published release, compare with the previous recorded version.
Every task uses its own Conventional Commit. Commit messages do not automatically
publish a package. Required adapter-contract changes also increment `ADAPTER_API_VERSION`.

The library follows explicit [public API guarantees](api-stability.md). Incompatible
changes before 1.0 require MINOR and EN/RU migration notes; after 1.0 they require MAJOR.
Deprecated APIs remain through at least one subsequent compatible MINOR release, with
the replacement and removal version announced. Python/framework/ORM support follows
the documented tested matrix; dependency ranges are not proof of every combination.

## Release flow

1. Finalize the version and migration notes. Use a valid calendar date in the
   `## X.Y.Z — YYYY-MM-DD` changelog heading. The tag check verifies both fields.
2. Push the release commit to `master`. While it is still the branch tip, select
   **Actions → ci → Run workflow** on `master`. Wait for the manual run to pass
   **CI ready** and **Release ready** before tagging.
3. Run `python scripts/check_release.py --tag v<project.version>`.
4. Push the version tag when authorized. `release.yml` requires successful full master CI
   and its site and distribution artifacts for that exact commit, then publishes
   the GitHub release with the matching changelog and marks it Latest.
5. After that workflow succeeds, `pages.yml` deploys the tested site to
   [quiteadmin.pro](https://quiteadmin.pro/). In parallel, `pypi.yml` downloads the verified **universal wheel, source
   distribution and platform wheels** from the same full CI run without rebuilding them.
6. A separate job uploads the verified files to PyPI through Trusted Publishing; a final
   job installs the exact version from the public index and checks packaged resources.

Publication requires a **successful manual run of `ci.yml` on `master`** for the
exact tagged SHA. The release workflow checks the latest push or manual run on
`master` for that SHA.
A newer push, failure, cancellation or unfinished run blocks publication even if
an earlier run passed. PRs and runs on other branches cannot authorize a release.
The tag reuses the verified artifacts without triggering another test matrix.

If the default `macos-26` runners are busy, start a new manual run for the same
commit and select `macos-15` under `macos-runner`. This switches both WebKit and the
macOS wheel builds. Only the latest run can supply the release artifacts.

Missing or expired `quite-admin-docs` or `quite-admin-distributions` artifacts block
the release. Rerun the qualifying manual CI run to regenerate them, or start a new
manual run while `master` still points to that SHA. After a successful release,
Pages uses the tagged commit's site artifact even if `master` has advanced.
Automatic and manual PyPI uploads recheck the same CI gates and require the
distribution artifact only.

The `quite-admin-docs` artifact contains the complete [site build](development.md#build-the-diplodoc-documentation)
from `site/dist`, including both landing pages, the guides and the public demo.
Site and documentation updates can ship without a package version bump, tag or release.
To publish them, run `ci.yml` manually on `master`. After it succeeds, `pages.yml`
checks that this is the latest run for the SHA, the commit is still the tip of
`master` and it descends from the latest published tag. Missing history or release metadata blocks deployment.

The full diff from that release includes deletions and both paths of renames.
Only `docs/`, `site/` and the files listed in `scripts/check-docs-deployment.cjs`
may differ. Changes to the original `demo/`, runtime, package metadata, dependencies
or other tooling require the normal release flow. Pages downloads the site
artifact from the latest manual run for that SHA after **CI ready** and
**Release ready** succeed. It leaves the package and tag unchanged.

Creating a release in GitHub's interface uses the same existing-CI gate before Pages
and PyPI publication. The package workflow checks out the validated commit by SHA,
checks master CI and its distribution artifact again for automatic and manual uploads,
and verifies that the published version tag still points to that exact commit. It
downloads `quite-admin-distributions` from that CI run and passes the same files as
`pypi-distributions` to the isolated Trusted Publishing job.

GitHub release downloads remain the automatic source-code ZIP/tar.gz archives.
PyPI receives all distributions under one package name and version.
Full CI builds one universal Python wheel and one source distribution (sdist).
It also builds `cp311-abi3` wheels with the C extension for CPython 3.11–3.15 with
the GIL on Linux (manylinux x86_64 and aarch64), macOS (Intel and Apple silicon)
and Windows (x64). CI installs each wheel and tests its CSV and XLSX writers.
One Apple silicon runner builds both macOS wheels and tests the Intel wheel
through Rosetta. The job fails if Rosetta is unavailable.

When a push or PR selects distributions, CI checks the universal wheel, sdist,
both Linux wheels and the Windows wheel without requesting a Mac. Manual runs
also require both macOS wheels. Only a manual run can upload the complete
`quite-admin-distributions` artifact.

The distribution workflow runs strict Twine checks and uses
`scripts/check_distributions.py` to verify the complete set of files, clean
installations, packaged resources and FastAPI/Litestar mounting. All distributions
must use core metadata **2.4**. The Python test matrix builds no packages.

The source archive includes the package, tests, examples, documentation and their build
tools from the paths listed in `pyproject.toml`. In a Git checkout the distribution
check rejects files outside the index except for the generated `PKG-INFO`.

## One-time PyPI setup

Sign in to PyPI and add a pending publisher at
[account publishing settings](https://pypi.org/manage/account/publishing/) for the first
upload, or configure a publisher on the existing project's Publishing page:

| Field | Value |
|---|---|
| PyPI project | `quite-admin` |
| GitHub owner | `lyova24` |
| Repository | `quite-admin` |
| Workflow filename | `pypi.yml` |
| GitHub environment | `pypi` |

The upload job uses the GitHub environment `pypi`. Only that job has `id-token: write`;
no checkout or project code runs in it. PyPI exchanges the GitHub OIDC identity for a
short-lived upload credential; no long-lived PyPI token belongs in GitHub secrets or
the repository. Optional environment reviewers can restrict who authorizes publication.
See [PyPI's official setup](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).

The PyPI workflow is top-level rather than reusable, so the publisher always matches
`pypi.yml`. It accepts only successful release runs from this repository and verifies
the tag still points to the validated source commit and the GitHub release is published.
For a retry, run **publish to PyPI** manually from `master`, entering the existing tag,
`v<project.version>`. Manual runs use the same latest-master-CI gate for the source
commit and require its distribution artifact; they do not need the site
artifact again. Existing package files are skipped on retry; PyPI versions cannot
be overwritten. Never move a published tag to change an uploaded package.

## Install with a package manager

```bash
pip install 'quite-admin[sqlalchemy,fastapi]'
uv add 'quite-admin[sqlalchemy,litestar]'
```

The core also installs as `pip install quite-admin` without ORM dependencies.
Other extras are `sqlmodel`, `tortoise`, `peewee`, `gino-legacy`, `pydantic`, `fastapi`, `litestar`
and `all`. GINO 1.x requires a separate environment from modern SQLAlchemy adapters.
See [CSV and XLSX acceleration](exports.md#xlsx-acceleration) to install from source
without the C extension.

## Dependency security

On pushes and pull requests, `security.yml` runs the audit for each affected ecosystem.
Manual CI runs and weekly scans always run both Python `pip-audit` and `npm audit`.
Python checks cover all locked extras and development groups. npm reports all severities
and fails on high/critical findings. Public PRs that select security checks also use
[GitHub Dependency Review](https://github.com/actions/dependency-review-action).
Network/advisory service errors fail checks. No blanket advisory ignores are configured.
See `SECURITY.md` for private reporting and the early-release maintenance policy.

Documentation tooling pins transitive dependencies through `package-lock.json` and
`package.json` overrides. `scripts/diplodoc.cjs` handles CommonJS/ESM interop on Node 24.
Strict EN/RU builds and fresh security audits validate that environment.

## Required checks and artifacts

On branch pushes and pull requests, `ci.yml` checks release metadata, selects
checks from the Git diff and lists them in the run summary. Mixed changes combine
the checks for each file. The Python group includes lint and public API checks.
The site checks cover installation examples, the strict
EN/RU docs build, demo export, site build and Chromium tests.

| Changed files | Selected checks |
| --- | --- |
| `docs/`, `site/`, README, changelog, license or docs build scripts | Site |
| Python sources and shared examples | Python, databases, dependency compatibility, JavaScript, browsers and site |
| UI templates or static assets | Python, compatibility, JavaScript, browsers and site |
| `examples/quickstart.py`, `examples/fastapi_app.py`, `examples/litestar_app.py`, API baselines, API or compatibility scripts | Python and compatibility |
| `demo/` | JavaScript, browsers and site |
| `scripts/build_demo.py` | Python, JavaScript, browsers and site |
| Python tests | Python, databases and compatibility. Shared browser fixtures add browsers |
| `tests/browser_app.py` | Python and browsers |
| Node tests | JavaScript |
| Playwright specs or config | Browsers |
| `native/` | Universal wheel, sdist, Linux and Windows wheels |
| `src/quite_admin/exports.py`, `tests/test_exports.py` or `tests/test_spreadsheets.py` | Also test distributions to exercise the compiled encoders |
| `scripts/build_speedups.py` or `scripts/check_distributions.py` | Python and distributions |
| `pyproject.toml` | Python, databases, compatibility, JavaScript, browsers, site and Python audit |
| `uv.lock` | The same checks except compatibility, which resolves fresh dependencies |
| Root `package.json`, `package-lock.json`, npm or Node configuration | Site, JavaScript, browsers and npm audit |
| `scripts/check_release.py` or `scripts/benchmark_lists.py` | Python |
| `.gitignore` or `.editorconfig` | Metadata and **CI ready** only |
| A reusable check workflow such as `browser.yml` | That workflow and JavaScript tests of the CI configuration. Editing `security.yml` selects both audits |
| `ci.yml`, publication workflows, CI guard scripts or tests, unknown paths or unavailable diff | All groups |

Pushes compare the previous and current branch tips. For a new branch, CI compares
its tip to the merge base with `master`. A PR compares its head to the merge base
with its target branch. Both paths of a rename and deleted files count.
A new run for the same PR cancels the previous one. Pushes and manual runs proceed
independently. Deleting a branch starts no jobs.

Require **CI ready** for merges into `master`. It checks that every selected group
succeeded and only planned groups were skipped. Invalid metadata, failed selection,
cancellation or an unexpected skip blocks the check. Manual `ci.yml` runs on any
branch include all groups. **Release ready** runs only after a full manual run
passes **CI ready**. Leave it optional for merges. Even a push that selects all
groups cannot publish. Version checks allow Unreleased. Tags require a finalized
changelog date.

CI exercises Chromium, Firefox and WebKit against a disposable fictional database.
It checks filters and related-ID lookup, debounced search, CSV/XLSX downloads,
inline toggles and stale writes, themed calendars, narrow layouts and the no-script
fallback. Failed browser jobs retain screenshots and traces.

Pushes and PRs run the browser suite on Linux. WebKit on Linux can
[display CSV attachments inline](https://github.com/microsoft/playwright/issues/43763).
When this happens, the export test checks the actual HTTP status, attachment
filename, content type and filtered rows. XLSX still requires a download event.
Manual runs use WebKit on macOS and require download events for both formats.
