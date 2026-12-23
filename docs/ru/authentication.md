# Авторизация и права

Авторизация обязательна. Есть локальный backend с scrypt-хешами:

```python
from quite_admin import PasswordAuth, hash_password
auth = PasswordAuth({"alice": hash_password(password_from_secret_store)})
# Для локального запуска: PasswordAuth.single_user("alice", password_from_secret_store)
```

## Учётные записи приложения

Для подключения своего сервиса учётных записей реализуйте два асинхронных метода.

```python
from quite_admin import Identity

class ApplicationAuth:
    async def authenticate(self, request, username, password):
        user = await accounts.verify_admin(username, password)
        if user:
            return Identity(str(user.id), user.name, frozenset(user.roles))
        return None

    async def get_identity(self, request, subject):
        user = await accounts.get_active_admin(subject)
        if user:
            return Identity(str(user.id), user.name, frozenset(user.roles))
        return None
```

`get_identity()` вызывается на каждом защищённом запросе: можно сразу отзывать доступ.
Пользователь доступен в `request.state.identity` и в шаблонах как `identity`.

## Права на операции

Права проверяются и для кнопок, и для прямых запросов.

```python
from quite_admin import ModelOptions

async def can_access(request, identity, action):
    return "admin" in identity.roles or action in {"list", "view"}

admin.register(User, options=ModelOptions(permission=can_access))
```

Права на действия `list`, `view`, `create`, `edit` и `delete` применяются ко всей таблице.
Ограничения для отдельных записей и разделение данных организаций реализуйте в
[адаптере](custom-adapters.md) при чтении и записи.

[История действий](storage.md) и поиск пользователей в ней читают данные из отдельного
хранилища. Они проверяют текущие права на таблицы (`list` и `view`), но не применяют
фильтры строк адаптера. Если у организаций общие таблицы и пространство имён истории,
через `history_permission` разрешите просмотр только тем, кому доступны события всех
организаций, или отключите историю через `history_enabled=False`. Для раздельных журналов
выделите каждой организации свой экземпляр `Admin` и пространство имён хранилища.

## Сессии

Сессии подписаны, HttpOnly, SameSite=Lax, Secure по умолчанию; `secure_cookies=False`
предназначен для локального HTTP. Используйте постоянный случайный секрет длиной
не менее 32 байт, общий для всех рабочих процессов.
В подписанной cookie хранится subject и CSRF, а не пароль. Cookie не шифруется.
Logout удаляет cookie текущего браузера; он не отзывает скопированные cookies.
Для немедленного отзыва используйте `get_identity()` с серверным реестром сессий / версией доступа.
При нескольких админках на одном домене задайте им разные `session_cookie`.

## Защита запросов

Все POST, включая login/logout, защищены CSRF. Jinja autoescape, CSP с точными хешами встроенных скриптов,
ограничение тела формы в 1 MiB, запрет duplicate form fields и `Cache-Control: no-store`
включены. Login limiter: 10 попыток в минуту на IP внутри процесса.
Для нескольких workers настройте общий limiter на ingress/proxy.
