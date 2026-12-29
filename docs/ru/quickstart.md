# Подключение к своему приложению

Нужны CPython **3.11–3.15**, существующее приложение, база и модели.
Установите quite-admin из PyPI в окружение приложения:

```bash
pip install 'quite-admin[sqlalchemy,fastapi]'
# Для Litestar: uv add 'quite-admin[sqlalchemy,litestar]'
```

Для воспроизводимой установки сохраняйте зависимости приложения в lock-файле.
Также поддерживается установка из исходного checkout или архива.

## Существующее FastAPI-приложение

Добавьте код рядом с созданием `app`. Замените импорт на свои существующие
SQLAlchemy/SQLModel base и фабрику сессий:

```python
import os
from quite_admin import Admin, PasswordAuth
from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter
from myapp.database import Base, SessionFactory

admin = Admin(
    auth=PasswordAuth.single_user('admin', os.environ['QUITE_ADMIN_PASSWORD']),
    secret_key=os.environ['QUITE_ADMIN_SECRET'],
    adapters=[SQLAlchemyAdapter(SessionFactory, base=Base)],
    secure_cookies=False,  # Локальный HTTP; в production с HTTPS используйте True.
)
admin.mount_fastapi(app)
```

В конфигурации приложения задайте `QUITE_ADMIN_PASSWORD` и постоянный случайный
`QUITE_ADMIN_SECRET` длиной не менее 32 байт. Импортируйте модули моделей до startup.
Запустите приложение как обычно и откройте `/admin/`; логин — `admin`, пароль из
настройки. Дополнительные схемы и классы admin-моделей не нужны. Lifespan базы
и миграции остаются под управлением приложения.

## Существующее Litestar-приложение

Используйте тот же `Admin`, заменив вызов mount:

```python
admin.mount_litestar(app)
```

Подключайте до запуска приложения. Для Tortoise выполните инициализацию в lifespan
до обнаружения моделей и выберите `TortoiseAdapter`. Все адаптеры, вложенные пути
и прокси описаны в [подключении](integration.md).

## Любая ORM через её базу

Для обнаружения физических таблиц передайте engine существующей базы:

```python
from quite_admin.adapters.sql import SQLAdapter
adapter = SQLAdapter(engine)
```

Укажите `adapters=[adapter]` в `Admin`. Reflection выполняет правила и триггеры БД;
для Python-хуков и бизнес-правил нужен нативный или сервисный адаптер. Перед
открытием таблиц проверьте [защиту секретных и служебных полей](configuration.md)
и [матрицу СУБД](data-safety.md).

## Проверка подключения {#zapusk-gotovogo-primera}

Откройте `/admin/` в своём приложении. После входа выберите **Список таблиц**
и откройте одну из своих моделей. Если таблица не появилась, проверьте, что модуль
модели импортирован до запуска приложения и подключён [нужный адаптер](integration.md).

## Интерфейс

[![Список записей](../assets/screenshots/products.png)](../assets/screenshots/products.png)

Одна форма содержит поля и редакторы связей. Поля только для чтения, например
дату регистрации, можно оставить на этой же странице.

[![Единая страница записи](../assets/screenshots/record.png)](../assets/screenshots/record.png)

[![Связи в той же форме](../assets/screenshots/relationships.png)](../assets/screenshots/relationships.png)

[![Настройка полей только для чтения](../assets/screenshots/fields.png)](../assets/screenshots/fields.png)

[В обзоре интерфейса](interface-tour.md) показаны вход, календари и журнал действий.

## Хранилище и развёртывание

При переходе с локальной разработки используйте [руководство по развёртыванию](deployment.md).

Админка инициализирует собственное сервисное хранилище `.quite-admin/state.sqlite3`.
Нужен постоянный доступный для записи каталог. Для контейнеров и реплик настройте
`storage` / `QUITE_ADMIN_STORAGE_URL`. По умолчанию в библиотеке история записывает
завершённые изменения (`history_level="changes"`); `"audit"` и `"all"` включают больше
событий, `history_enabled=False` отключает её.
См. [хранилище, резервные копии и уровни записи](storage.md).

При развёртывании с HTTPS сохраняйте `secure_cookies=True`, общий постоянный секрет
для процессов, проверьте таблицы и права. Приложение управляет запуском и остановкой БД.
[Лимиты чтения](configuration.md) позволяют оставить часть пула запросам приложения.
[Сессии](authentication.md) описывают отзыв доступа и cookies,
[интеграция](integration.md) — пути монтирования и префиксы reverse proxy.

## Дальше

Попробуйте [фильтры списков](filters.md), [поиск связанных записей](relationships.md)
и [интерактивную схему БД](database-schema.md). Перед открытием админки настройте
[авторизацию и права](authentication.md), затем адаптируйте [палитру, плотность и шаблоны](styling.md)
под своё приложение.
