import html
import re
from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import Admin, ModelOptions
from quite_admin.errors import QueryTimeout

from .helpers import login
from .test_relations import related_backend, relation_to  # noqa: F401

PREFIX = "/ops/admin"
LINK = {"en": "Open without this sort", "ru": "Открыть без выбранной сортировки"}


def mounted(admin, framework):
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host, PREFIX)
    return AsyncClient(transport=ASGITransport(app=host), base_url="http://test")


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
@pytest.mark.parametrize("pagination,language", [("offset", "en"), ("cursor", "ru")])
@pytest.mark.parametrize("related_backend", ["sqlalchemy"], indirect=True)
async def test_sorted_timeout_offers_first_page_with_same_selection(
    framework,
    pagination,
    language,
    related_backend,  # noqa: F811
    auth,
    monkeypatch,
):
    adapter, models = related_backend
    model, target = models["children"], models["parents"]
    relation = relation_to(adapter, model, target, "many_to_one")
    parent = await adapter.create(target, {"name": "Parent"})
    for index in range(3):
        await adapter.create(model, {"name": f"A & B+ item {index}", "parent_id": parent["id"]})
    admin = Admin(
        auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False, language=language
    )
    admin.configure("children", options=ModelOptions(pagination=pagination))
    path = PREFIX + "/models/children/"
    selection = {
        "q": "A & B+",
        "limit": "1",
        "f.name.icontains": "item",
        "f.name.icontains~1": "A & B",
        "r." + relation.name: adapter.describe(target).record_key(parent),
    }
    params = dict(selection, sort="name", direction="desc", return_to="//other.invalid/")
    async with mounted(admin, framework) as client:
        await login(client, PREFIX)
        first = await client.get(path, params=params)
        assert first.status_code == 200
        next_url = html.unescape(re.search(r'href="([^"]+)">(?:Next|Далее) →', first.text)[1])
        assert ("after=" if pagination == "cursor" else "page=2") in next_url

        # A separate timeout resolving a relationship label on the same page
        # is unrelated to the requested sort.
        original_list = adapter.list

        async def timeout_on_label(table, query):
            if table is target:
                raise QueryTimeout()
            return await original_list(table, query)

        with monkeypatch.context() as patch:
            patch.setattr(adapter, "list", timeout_on_label)
            failed_label = await client.get(next_url)
            assert failed_label.status_code == 504
            assert LINK[language] not in failed_label.text

        method = "list_window" if pagination == "cursor" else "list"
        read = getattr(adapter, method)
        attempts = []

        async def timeout_on_sort(table, query, **kwargs):
            if table is model:
                attempts.append(query.order_by)
                if query.order_by:
                    raise QueryTimeout()
            return await read(table, query, **kwargs)

        monkeypatch.setattr(adapter, method, timeout_on_sort)
        failed = await client.get(next_url)
        assert failed.status_code == 504
        assert attempts == ["name"]
        assert "location" not in failed.headers
        assert "other.invalid" not in failed.text
        href = html.unescape(re.search(r'href="([^"]+)">' + LINK[language], failed.text)[1])
        assert href.startswith(path + "?")
        assert dict(parse_qsl(urlsplit(href).query)) == selection
        recovered = await client.get(href)
        assert recovered.status_code == 200
        assert "A &amp; B+ item 0" in recovered.text
        assert attempts == ["name", None]

        admin.configure("children", options=ModelOptions(permission=lambda r, i, action: False))
        assert (await client.get(href)).status_code == 403
        assert attempts == ["name", None]
    await admin.aclose()


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
@pytest.mark.parametrize("pagination", ["offset", "cursor"])
async def test_sort_recovery_excludes_other_reads_and_errors(
    framework, pagination, web_admin, web_backend, monkeypatch
):
    adapter, model = web_backend
    record = await adapter.create(model, {"name": "Existing"})
    web_admin.configure("items", options=ModelOptions(pagination=pagination, exclude=("internal",)))
    path = PREFIX + "/models/items/"
    record_path = path + adapter.describe(model).record_key(record)

    async def timeout(*args, **kwargs):
        raise QueryTimeout()

    async with mounted(web_admin, framework) as client:
        await login(client, PREFIX)
        monkeypatch.setattr(adapter, "list", timeout)
        monkeypatch.setattr(adapter, "list_window", timeout)
        monkeypatch.setattr(adapter, "get", timeout)
        for url, status in (
            (path, 504),
            (path + "?sort=name&export=csv&columns=name", 504),
            (path + "?sort=note&export=csv&columns=name", 504),
            (record_path + "?sort=name", 504),
            (path + "?sort=internal", 400),
            (path + "?sort=name&after=invalid", 400),
        ):
            response = await client.get(url)
            assert response.status_code == status
            assert LINK["en"] not in response.text

        failed = await client.get(path + "?sort=name")
        assert failed.status_code == 504
        assert f'href="{path}">' + LINK["en"] in failed.text
        monkeypatch.setattr(adapter, "discover", timeout)
        discovery = await client.get(path + "?sort=name")
        assert discovery.status_code == 504
        assert LINK["en"] not in discovery.text
