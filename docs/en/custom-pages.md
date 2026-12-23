# Custom pages and templates

To display an order count, supply your application's asynchronous `reports.count_orders()`
and [permission callback](authentication.md). Set the template directory and register
the page before mounting the admin.

```python
from quite_admin import Admin, Page

admin = Admin(auth=auth_backend, secret_key=session_secret, templates_dir="templates")

async def report_context(request):
    return {"orders": await reports.count_orders()}

admin.add_page(Page(
    slug="reports", title="Reports", template="reports.html", context=report_context,
    permission=can_access,
))
```

Save the following template as `templates/reports.html`.

```html
{% extends "quite_admin/base.html" %}
{% block content %}
  <h1>{{ page.title }}</h1>
  <p>Orders: {{ orders }}</p>
{% endblock %}
```

The authenticated page is available at `/admin/pages/reports` and appears in the menu.
Context callbacks may be synchronous or asynchronous; synchronous callbacks run in a worker thread.
Custom pages currently support GET requests only.

The shared context reserves `template_api_version`, `resource_groups`, `table_catalog`, `table_group_count`, `request`, `identity`, `csrf`, `url`, `admin`, `resources`,
`pages`, `scripts`, `title`, `description`, `language`, `theme`, `logo_url`, `breadcrumbs`, `t` and `tn`.
Use `url("/models/orders/")` to generate a link with the correct mount prefix.
The base template inherits your [language and appearance](customization.md) settings.
Breadcrumbs link to Home, table and parent record, preserving mount/proxy prefixes.
The current page is marked with `aria-current="page"`.

Callback values named `request`, `template`, `page`, `status` or `trusted_scripts` are
ignored so application context cannot replace renderer arguments. See the
[template API 1 contract](api-stability.md#template-api-1) for guaranteed blocks and contexts.

## Override built-in screens

Place a template at the same relative path in your template directory.
For example, `templates/quite_admin/list.html` overrides the default list screen.
User templates take precedence over packaged templates.

No frontend build or external CDN is required for the admin interface.
Authenticated pages permit the built-in navigation scripts for the profile menu,
global table search and pinned/recent tables. Built-in filter editors, relationship
pickers and the database schema use narrowly scoped SHA-256 hashes and SRI on the pages that need them; inline scripts and arbitrary
same-origin scripts remain blocked. Custom pages do not inherit field/filter/schema script permissions.

The integration test `test_custom_templates_pages_are_authenticated` in
`tests/test_web.py` creates a template, registers a page and checks authentication,
permissions and HTML escaping.
