# Свои страницы и шаблоны

Чтобы показать число заказов, подключите асинхронный метод `reports.count_orders()`
вашего приложения и [функцию проверки прав](authentication.md). Укажите каталог
шаблонов и зарегистрируйте страницу до подключения админки.

```python
from quite_admin import Admin, Page

admin = Admin(auth=auth_backend, secret_key=session_secret, templates_dir="templates")

async def report_context(request):
    return {"orders": await reports.count_orders()}

admin.add_page(Page(
    slug="reports", title="Отчёты", template="reports.html", context=report_context,
    permission=can_access,
))
```

Сохраните следующий шаблон в файле `templates/reports.html`.

```html
{% extends "quite_admin/base.html" %}
{% block content %}
  <h1>{{ page.title }}</h1>
  <p>Заказов: {{ orders }}</p>
{% endblock %}
```

Страница доступна по `/admin/pages/reports`, защищена авторизацией и появляется
в меню. Поддерживаются sync/async context callbacks; синхронные выполняются в worker thread.
Свои страницы пока поддерживают только GET. Ключи `template_api_version`, `resource_groups`, `table_catalog`, `table_group_count`, `request`, `identity`, `csrf`,
`url`, `admin`, `resources`, `pages`, `scripts`, `title`, `description`, `language`, `theme`, `logo_url`, `breadcrumbs`, `t` и `tn`
зарезервированы общим контекстом. Для ссылки с префиксом монтирования используйте
`url("/models/orders/")`. Базовый шаблон наследует настройки
[языка и оформления](customization.md).
Навигационная цепочка содержит ссылки на главную, таблицу и родительскую запись с учётом
mount/proxy. Текущая страница помечается `aria-current="page"`.

Значения callback с именами `request`, `template`, `page`, `status` и `trusted_scripts`
игнорируются, чтобы данные приложения не заменяли аргументы рендера. Гарантированные
блоки и контексты описаны в [контракте шаблонов API 1](api-stability.md).

## Переопределение встроенных экранов

Чтобы изменить встроенный экран, разместите свой шаблон по тому же пути,
например `templates/quite_admin/list.html`. Ваш шаблон получит приоритет.
Внешние CDN и сборка frontend не нужны.
На авторизованных страницах разрешаются встроенные скрипты навигации для меню профиля,
глобального поиска таблиц и закреплённых/недавних таблиц. Встроенные компоненты получают
точные SHA-256 и SRI для своих скриптов только на необходимых экранах. Inline-скрипты
и произвольные скрипты с того же origin остаются запрещены; свои страницы
не наследуют разрешения скриптов полей, фильтров и схемы.

Интеграционный тест `test_custom_templates_pages_are_authenticated` в
`tests/test_web.py` создаёт шаблон, регистрирует страницу и проверяет вход,
права доступа и экранирование HTML.
