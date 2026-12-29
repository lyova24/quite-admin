# quite-admin site

[Русская версия](#русская-версия)

This directory builds [quiteadmin.pro](https://quiteadmin.pro/), including the English and Russian landing pages, Diplodoc guides and interactive demo. GitHub Pages serves static files. CSS, JavaScript and fonts are bundled with the site.

## Local preview

Use Node.js 24+, npm 11.5.1+ and uv. Run these commands from the **repository root**. The first two install shared dependencies on a fresh checkout.

```sh
uv sync --locked
npm ci
npm --prefix site run dev
```

Open [the English home page](http://127.0.0.1:4173/) or [the Russian home page](http://127.0.0.1:4173/ru/home.html). Press Ctrl+C to stop the server. To serve a previously built copy, use `npm --prefix site run serve` or `python3 -m http.server 4173 --bind 127.0.0.1 --directory site/dist`.

- Open `/demo/en.html` to go straight to the dashboard. The tour is optional. Use fictional data only. Changes stay in your browser. The demo has no Python backend.
- Open `/en/index.html` or `/ru/index.html`. Use Ctrl+K or ⌘K to search guide titles, file names and descriptions in the current language.
- Select a framework, package manager (pip, uv or Poetry) and data source on the home page to copy an install command. Follow the setup link for the corresponding adapter.

## Reproduce the comparison

The home pages use the same [raw measurements](public/benchmark.json). [The runner](public/benchmark.py) pins released packages from PyPI, including quite-admin. It serves a temporary local FastAPI application on loopback. SQLite generates ten million fictional products. Allow about 500 MB of temporary disk space for the database, plus space for the browser and packages.

```sh
uvx --from playwright==1.64.1 playwright install chromium --only-shell
uv run --script site/public/benchmark.py > site/dist/results.json
```

Compare the new JSON with the published sample before replacing it. The next site build clears `site/dist/`. To refresh the numbers, replace `site/public/benchmark.json` with the reviewed sample, record the test CPU in its optional `cpu` field, then run `node site/build.mjs` and `npm --prefix site test`.

The benchmark rotates six cases across three packages and two page sizes. Each case gets two warm-ups and 30 fresh Chromium contexts. The script checks visible SKUs in ID order, measures navigation to the load event, then counts same-origin requests and uncompressed response body bytes after network idle. The table shows medians. These numbers describe the first page under local conditions. They do not predict production throughput. The site build never starts a benchmark.

## Editing and checks

| File | Purpose |
| --- | --- |
| `site/content.mjs`, `site/home.mjs` | EN/RU copy and HTML for both landing pages |
| `site/public/` | Styles, interactive controls, demo entry point, Inter fonts and four shared screenshots |
| `site/demo.mjs` | Adapt the exported browser demo for access without signing in |
| `docs/en/`, `docs/ru/` | Original guides and navigation |
| `site/guides.json` | Titles and descriptions for each guide in both languages, keyed by path without the extension |
| `site/demo-pages.mjs` | Static EN/RU demo pages, titles and descriptions |
| `site/metadata.mjs` | Search metadata, language links, social cards and JSON-LD for the site |
| `site/build.mjs` | Assemble the preview and generate the sitemap and robots.txt |

`npm --prefix site run build` runs the repository's `docs:build` and `demo:build` in order. These regenerate `build/docs`. The site builder copies the result to `site/dist` and applies site-specific changes there. Each build replaces the generated directories. After a site-only edit, run `node site/build.mjs` and refresh the browser. After editing a guide or the demo, run the full site build.

Each landing page and guide has a title, description and canonical URL on `https://quiteadmin.pro/` in its HTML. The sitemap lists those pages. Language links pair each page with its translation. Guides also include structured breadcrumbs. The interactive demo has its own English and Russian link previews and uses `noindex`. Its guides are searchable.

Link previews use the 1200 × 630 PNGs in `site/public/assets/social-{en,ru}.png`. To inspect the cards locally, open [the English image](http://127.0.0.1:4173/assets/social-en.png) or [the Russian image](http://127.0.0.1:4173/assets/social-ru.png).

Install the test browser once with `npx playwright install chromium`. After building, run `npm --prefix site test`. The tests use a separate loopback port and cover mobile and desktop entry points, search, setup commands, SEO metadata, direct demo access and navigation back to the site.

The documentation job runs the site build and Chromium tests, then uploads `site/dist/` as `quite-admin-docs`. GitHub Pages publishes that exact artifact after the repository's deployment checks pass. The [release guide](../docs/en/releases.md) describes the checks for site updates and library releases.

## Русская версия

Из этой директории собирается [quiteadmin.pro](https://quiteadmin.pro/ru/home.html). На GitHub Pages размещаются главные страницы и руководства Diplodoc на двух языках, интерактивное демо, стили, JavaScript и шрифты.

### Локальный запуск

Нужны Node.js 24+, npm 11.5.1+ и uv. Выполните команды **из корня репозитория**. Первые две устанавливают общие зависимости на новой машине.

```sh
uv sync --locked
npm ci
npm --prefix site run dev
```

Откройте [русскую](http://127.0.0.1:4173/ru/home.html) или [английскую](http://127.0.0.1:4173/) главную страницу. Остановить сервер можно через Ctrl+C. Для запуска готовой сборки выполните `npm --prefix site run serve` или `python3 -m http.server 4173 --bind 127.0.0.1 --directory site/dist`.

- По адресу `/demo/ru.html` сразу откроется главная админки. Тур можно пропустить. Используйте только вымышленные данные. Изменения сохраняются в браузере. В демо нет сервера на Python.
- Откройте `/ru/index.html` или `/en/index.html`. Поиск по Ctrl+K или ⌘K находит руководства по заголовкам, именам файлов и описаниям на выбранном языке.
- На главной выберите фреймворк, менеджер пакетов (pip, uv или Poetry) и источник данных. Скопируйте команду установки и перейдите к настройке выбранного адаптера.

### Как повторить сравнение

Обе главные страницы используют одни [исходные замеры](public/benchmark.json). В [скрипте](public/benchmark.py) зафиксированы версии пакетов из PyPI, включая quite-admin. Скрипт поднимает временное приложение FastAPI на локальном интерфейсе. SQLite создаёт десять миллионов вымышленных товаров. Для базы понадобится около 500 МБ свободного места, дополнительно потребуется место для браузера и пакетов.

```sh
uvx --from playwright==1.64.1 playwright install chromium --only-shell
uv run --script site/public/benchmark.py > site/dist/results.json
```

Сравните полученный JSON с опубликованными данными перед заменой. При сборке сайта каталог `site/dist/` очищается. Для обновления цифр замените `site/public/benchmark.json` проверенными результатами, укажите процессор в необязательном поле `cpu`, затем выполните `node site/build.mjs` и `npm --prefix site test`.

Скрипт чередует шесть сценариев для трёх админок и двух размеров страницы. После двух прогревочных запусков каждого сценария он выполняет 30 замеров в отдельных контекстах Chromium. Скрипт проверяет видимые артикулы в порядке ID и измеряет время от начала перехода до события load. Когда запросы завершены, он считает локальные запросы и объём ответов без заголовков и сжатия. В таблице показаны медианы. Это результаты загрузки первой страницы на локальной машине. Для оценки пропускной способности в продакшене нужен отдельный тест. При сборке сайта замеры не запускаются.

### Изменения и проверки

| Файл | Назначение |
| --- | --- |
| `site/content.mjs`, `site/home.mjs` | Тексты и HTML главной страницы на двух языках |
| `site/public/` | Стили, интерактивные элементы, вход в демо, шрифты Inter и четыре общих скриншота |
| `site/demo.mjs` | Настройка входа в публичное браузерное демо без авторизации |
| `docs/en/`, `docs/ru/` | Исходники руководств и навигации проекта |
| `site/guides.json` | Заголовки и описания руководств на двух языках. Ключ — путь без расширения |
| `site/demo-pages.mjs` | Статические страницы демо на двух языках, их заголовки и описания |
| `site/metadata.mjs` | Метаданные для поиска, ссылки на переводы, карточки ссылок и JSON-LD |
| `site/build.mjs` | Сборка сайта, карты сайта и robots.txt |

Команда `npm --prefix site run build` последовательно запускает `docs:build` и `demo:build` из корня проекта. Они пересобирают `build/docs`. Сборщик сайта копирует результат в `site/dist` и применяет изменения к этой копии. При пересборке содержимое выходных папок заменяется. После правок только в `site/` выполните `node site/build.mjs` и обновите страницу. При изменениях документации или демо нужна полная сборка сайта.

Главные страницы и руководства входят в карту сайта. В их HTML есть заголовок, описание, канонический адрес на `https://quiteadmin.pro/` и ссылка на перевод. У руководств также размечен путь от главной до текущей страницы. У интерактивного демо есть карточки ссылок на русском и английском и директива `noindex`. В поиск попадают руководства по демо.

Изображения для карточек лежат в `site/public/assets/social-{en,ru}.png`, их размер — 1200 × 630. В локальной сборке можно посмотреть [русскую](http://127.0.0.1:4173/assets/social-ru.png) и [английскую карточку](http://127.0.0.1:4173/assets/social-en.png).

Один раз установите Chromium командой `npx playwright install chromium`. После сборки выполните `npm --prefix site test`. Тесты поднимают сервер на отдельном локальном порту. Они проверяют мобильные и десктопные переходы, поиск, команды установки, SEO-разметку, открытие демо без авторизации и возврат на сайт.

Задача CI для документации собирает сайт, проверяет его в Chromium и загружает `site/dist/` как артефакт `quite-admin-docs`. После проверок GitHub Pages публикует этот же артефакт. Условия публикации сайта и выпуска библиотеки описаны в [руководстве по релизам](../docs/ru/releases.md).
