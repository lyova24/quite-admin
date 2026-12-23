# Подключение и адаптеры

Админка монтируется как отдельное ASGI-приложение. Приложение владеет engine, сессиями и lifespan.
Методы подключения автоматически добавляют закрытие служебного storage, сохраняя
lifespan и его state. Бизнес-движки и ресурсы адаптеров остаются во владении приложения.
Подключайте админку перед catch-all маршрутом. `mount_fastapi()` также перенаправляет
`/admin` на `/admin/`, сохраняя параметры запроса, родительские mount и префикс прокси.

Для другой ASGI-интеграции, которая не передаёт lifespan во вложенное приложение,
используйте `async with admin.lifespan():` внутри lifespan приложения или вызовите
`await admin.aclose()` при остановке. Свой store может реализовать необязательный
`async aclose()` для освобождения принадлежащих ему ресурсов; обязательный протокол
`AdminStore` не меняется. SQLite закрывает соединения после каждой операции.

## Без привязки к ORM: SQL reflection

Для установки из исходников с поддержкой SQLAlchemy и FastAPI выполните в каталоге проекта

```bash
pip install -e '.[sqlalchemy,fastapi]'
```

```python
import os
from fastapi import FastAPI
from sqlalchemy import create_engine
from quite_admin import Admin, ModelOptions, PasswordAuth
from quite_admin.adapters.sql import SQLAdapter

engine = create_engine(os.environ["DATABASE_URL"])
admin = Admin(
    secret_key=os.environ["ADMIN_SESSION_SECRET"],  # минимум 32 случайных байта
    auth=PasswordAuth({"admin": os.environ["ADMIN_PASSWORD_HASH"]}),
    adapters=[SQLAdapter(engine, include_tables=("users", "orders"))],
)
admin.configure("users", options=ModelOptions(
    exclude=("password_hash",), readonly_fields=("created_at",),
))

app = FastAPI()
admin.mount_fastapi(app, "/admin")
```

Без `include_tables` обнаруживаются все таблицы выбранной схемы; `exclude_tables`
позволяет исключить дополнительные таблицы. Бизнес-таблицы и миграции остаются под
управлением приложения. Отдельное [служебное хранилище](storage.md) создаёт собственные
таблицы `quiteadmin_`; SQL discovery автоматически исключает этот префикс.
Все доступные таблицы должны иметь primary key. Схема лениво отражается при первом
авторизованном запросе и кешируется; после миграции можно вызвать `await adapter.refresh()`.
Доступны `Engine` и `AsyncEngine`, параметр `schema` для схем БД.

SQL auto-discovery пропускает таблицы без первичного ключа и выдаёт RuntimeWarning
один раз при обновлении метаданных. CRUD для них недоступен; явное описание или
регистрация такой таблицы по-прежнему вызывает ошибку конфигурации. Остальные
таблицы продолжают работать.

После `refresh()` зарегистрированные отражённые таблицы сохраняют настройки и
используют новые метаданные колонок, в том числе при отключённом discovery. Ядро
поддерживает необязательный синхронный метод адаптера `resolve_model(model)` для
заменяемых дескрипторов; существующим пользовательским адаптерам он не требуется.

MySQL [хранит `BOOLEAN` как `TINYINT(1)`](https://dev.mysql.com/doc/refman/8.4/en/numeric-type-syntax.html).
Reflection не различает его и обычный `TINYINT(1)`, поэтому целочисленные
колонки по умолчанию остаются числами. Для неоднозначных колонок можно явно указать
тип SQLAlchemy: он определяет разбор значений, типизированные фильтры и возвращаемые значения:

```python
from sqlalchemy import Boolean

adapter = SQLAdapter(engine, column_types={"users": {"active": Boolean()}})
```

Для именованной схемы используйте полный ключ таблицы, например `app.users`. Переопределения
должны ссылаться на обнаруженные таблицы и колонки и содержать экземпляры типов SQLAlchemy.
`refresh()` применяет их повторно. ORM-адаптеры сохраняют объявленные типы Boolean.

Этот режим выполняет SQL напрямую. Работают **DB constraints, server defaults и триггеры**.
Python defaults, ORM events, model validators, service-layer permissions и soft-delete
логика автоматически не выполняются. Если они необходимы, используйте ORM-адаптер
или свой адаптер, который вызывает application service.

## Существующие SQLAlchemy / SQLModel модели

```python
from sqlalchemy.orm import sessionmaker
from quite_admin import Admin
from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter
from myapp.database import engine, Base

adapter = SQLAlchemyAdapter(sessionmaker(engine), base=Base)
admin = Admin(auth=auth_backend, secret_key=session_secret, adapters=[adapter])
admin.mount_fastapi(app)
```

Все импортированные модели из `Base.registry` обнаруживаются автоматически.
Для SQLModel передайте `base=SQLModel`. Дополнительные схемы описывать не нужно.
Асинхронные сессии:

```python
from sqlalchemy.ext.asyncio import async_sessionmaker
adapter = SQLAlchemyAdapter(async_sessionmaker(async_engine), base=Base)
```

Для нестандартного callable, возвращающего `AsyncSession`, укажите `async_mode=True`.
Нужна **фабрика новых сессий**, не глобальная сессия и не FastAPI dependency generator.
Одна операция — одна сессия; синхронные запросы выполняются в worker thread.
Движком, connection pool и startup/shutdown управляет приложение.

## Litestar

```python
from litestar import Litestar
app = Litestar(route_handlers=[admin.litestar_route("/admin")])
# Или для уже созданного приложения: admin.mount_litestar(app, "/admin")
```

Работают вложенные routers, mount-пути и ASGI `root_path` для reverse proxy.
Сессия админки изолирована от сессии основного приложения.

## GINO

```python
from quite_admin.adapters.gino import GinoAdapter

adapter = GinoAdapter(db)  # Существующий экземпляр gino.Gino.
# Или: GinoAdapter(db, models=[User, Order])
```

Установите `quite-admin[gino-legacy]`. GINO 1.x использует SQLAlchemy 1.3 и не может быть
установлен вместе с extra современных адаптеров SQLAlchemy/SQL reflection.
Пулом PostgreSQL владеет приложение. См. [подключение, связи и проверки GINO](gino.md).

## Tortoise и Peewee

```python
from quite_admin.adapters.tortoise import TortoiseAdapter

adapter = TortoiseAdapter(apps=("models",))
```

Вызовите `Tortoise.init()` в lifespan приложения. Обнаружение происходит при первом
запросе после авторизации, когда уже доступны поля внешних ключей.
Tortoise выполняет запросы асинхронно через соединение модели.

Параметр `models` добавляет модели к найденным через `apps`. При значении
по умолчанию `apps=None` адаптер просматривает все зарегистрированные приложения
Tortoise, даже если передать `models=[]`. Чтобы открыть только `User` и `Order`,
импортируйте эти модели и используйте `TortoiseAdapter(apps=(), models=[User, Order])`.

```python
from quite_admin.adapters.peewee import PeeweeAdapter
adapter = PeeweeAdapter(base=ProjectBaseModel)
# Или PeeweeAdapter(models=[User, Order])
```

Для Peewee используйте файловую SQLite или серверную БД: обычная `:memory:`
не разделяется между потоками. Подключение и транзакция создаются и закрываются
в одном worker thread.

Общие [настройки таблиц](configuration.md) работают с любым адаптером. Для другой ORM реализуйте [Adapter](custom-adapters.md).

Для SQLModel есть явный extra `sqlmodel`, включающий адаптер SQLAlchemy.
[Диапазоны зависимостей и контракты SQLModel](dependency-compatibility.md) описаны отдельно.
