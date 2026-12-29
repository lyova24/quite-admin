# quite-admin

![quite-admin — Fast to set up. Simple to use.](https://raw.githubusercontent.com/lyova24/quite-admin/master/docs/assets/banner.png)

[![GitHub release](https://img.shields.io/github/v/release/lyova24/quite-admin?style=for-the-badge&label=release&labelColor=202020&color=3395fd)](https://github.com/lyova24/quite-admin/releases/latest)
[![Tests](https://img.shields.io/github/actions/workflow/status/lyova24/quite-admin/ci.yml?branch=master&event=push&style=for-the-badge&label=tests&labelColor=202020)](https://github.com/lyova24/quite-admin/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/quite-admin?style=for-the-badge&label=PyPI&labelColor=202020&color=3395fd)](https://pypi.org/project/quite-admin/)

**Version: 0.11.6** · [Changelog](https://github.com/lyova24/quite-admin/blob/master/CHANGELOG.md)

**An admin panel for your existing FastAPI or Litestar models.**

Automatically discover tables and forms without writing a separate admin class
for every model. Edit related records, inspect before/after history and export data
from the same interface. No additional Pydantic schemas or DTOs are required.

[Try the browser demo](https://quiteadmin.pro/demo/en.html) · [Connect an existing app](https://quiteadmin.pro/en/quickstart.html)

[English documentation](https://quiteadmin.pro/en/index.html) · [Документация на русском](https://quiteadmin.pro/ru/index.html)

Supports **CPython 3.11–3.15**. MIT licensed.

## Add to your existing app

Install into your application's environment:

```bash
pip install 'quite-admin[sqlalchemy,fastapi]'
# For Litestar: uv add 'quite-admin[sqlalchemy,litestar]'
```

Add this beside your existing FastAPI `app`. Replace the database import with your
SQLAlchemy or SQLModel base and session factory:

```python
import os

from quite_admin import Admin, PasswordAuth
from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter
from myapp.database import Base, SessionFactory

admin = Admin(
    auth=PasswordAuth.single_user("admin", os.environ["QUITE_ADMIN_PASSWORD"]),
    secret_key=os.environ["QUITE_ADMIN_SECRET"],
    adapters=[SQLAlchemyAdapter(SessionFactory, base=Base)],
    secure_cookies=False,  # Local HTTP; keep True for production HTTPS.
)
admin.mount_fastapi(app)
```

Set `QUITE_ADMIN_PASSWORD` and a persistent random `QUITE_ADMIN_SECRET` of at least
32 bytes in your application configuration. Import your model modules before startup,
run the app and open `/admin/`. Sign in as `admin` with the configured password.
For Litestar, replace the last line with `admin.mount_litestar(app)`.

Your application keeps its database lifecycle and migrations. See the
[quickstart](https://quiteadmin.pro/en/quickstart.html) and
[deployment guide](https://quiteadmin.pro/en/deployment.html).

[![quite-admin record list](https://raw.githubusercontent.com/lyova24/quite-admin/master/docs/assets/screenshots/products.png)](https://quiteadmin.pro/demo/en.html)

## Try the browser demo

Open the [browser demo](https://quiteadmin.pro/demo/en.html) without signing in.
Its fictional data stays in your browser.
[See the interface tour](https://quiteadmin.pro/en/interface-tour.html).

## What you get

- Authenticated CRUD with automatic forms, search, sorting and typed filters.
- Inline cell editing and atomic one-to-one, one-to-many and many-to-many relationship editing.
- CSV/XLSX export with column selection, filters and related-table data.
- [Activity history](https://quiteadmin.pro/en/storage.html) with before/after
  field values, user and table filters, configurable recording levels and storage.
- Automatic stale-edit detection, field permissions and server-side write validation.
- Count-free cursor pagination, SQL read deadlines and configurable read concurrency.
- Interactive database schema, grouped table catalog, global table search and English/Russian UI.
- Type-aware date/time, JSON, multiline text and nullable boolean controls.
- Custom pages, Jinja2 templates, field controls, write hooks, record actions and bulk commands.
- Optional per-model application services, form-only inputs and Pydantic validation.

## Choose your data source

Native adapters support **SQLAlchemy 2.x, SQLModel, Tortoise ORM, Peewee and GINO 1.x**.
Install the matching extra: `sqlalchemy`, `sqlmodel`, `tortoise`, `peewee` or `gino-legacy`.
GINO needs a separate environment from SQLAlchemy 2.x.

**SQL reflection** discovers existing SQL tables without importing ORM models.
The **custom adapter API** can connect another data source or route writes through
your application's services.
[Integration guide](https://quiteadmin.pro/en/integration.html) · [Custom adapters](https://quiteadmin.pro/en/custom-adapters.html).

Use `pip install quite-admin` for the ORM-independent core. The `pydantic` extra is
only needed for optional per-model form schemas; ordinary model discovery does not need it.

## Compatibility and guarantees

Read the [public API guarantees](https://quiteadmin.pro/en/api-stability.html),
[database compatibility matrix](https://quiteadmin.pro/en/data-safety.html)
and [dependency compatibility guide](https://quiteadmin.pro/en/dependency-compatibility.html)
before adopting quite-admin. Patch releases preserve the documented public API;
adapter and template contracts are versioned.

SQL reflection runs database constraints and triggers. Use a native ORM or application-service
adapter when writes must execute Python ORM hooks or business rules.
[Current limitations](https://quiteadmin.pro/en/development.html#current-limitations).

## Development

Use uv, Node.js 24+ and npm 11.5.1+ to preview the site, guides and demo.

```bash
uv sync --locked
npm ci
npm --prefix site run dev
```

Open `http://127.0.0.1:4173/`. Run the repository checks in another terminal.

```bash
npx playwright install chromium
npm --prefix site test
uv run pytest -q
uv run ruff check src tests examples scripts
uv run ruff format --check src tests examples scripts
```

CI checks CPython 3.11–3.15, with dedicated PostgreSQL/MySQL contracts and isolated
minimum/latest dependency profiles. Tagged releases reuse successful CI for the exact
commit, publish source archives and deploy the tested site from `quite-admin-docs`. The PyPI
workflow publishes the verified universal wheel, accelerated wheels and source archive
from CI through Trusted Publishing.
[Development](https://quiteadmin.pro/en/development.html) · [Release policy](https://quiteadmin.pro/en/releases.html).
