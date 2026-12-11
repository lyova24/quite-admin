import asyncio
import json
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import pytest
from anyio import to_thread
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar, Router

import quite_admin
from quite_admin import Admin
from quite_admin._admin import updates

from .helpers import csrf, login


@pytest.fixture
def package_index(monkeypatch):
    index = SimpleNamespace(calls=[], body=b'{"files": []}')

    def open_index(request, *, timeout):
        index.calls.append((request, timeout))
        return BytesIO(index.body)

    monkeypatch.setattr(updates, "build_opener", lambda *handlers: SimpleNamespace(open=open_index))
    monkeypatch.setattr(updates, "checker", updates.UpdateChecker())
    monkeypatch.setattr(quite_admin, "__version__", "0.9.0")
    return index


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
@pytest.mark.parametrize("enabled", [True, False])
async def test_update_status_auth_and_mount(auth, framework, enabled, package_index):
    package_index.body = json.dumps(
        {
            "files": [
                {"filename": "quite_admin-0.8.99-py3-none-any.whl"},
                {"filename": "quite_admin-0.9.9.tar.gz"},
                {"filename": "quite_admin-0.9.10-py3-none-any.whl", "requires-python": ">=3.11"},
                {"filename": "quite_admin-0.10.0.tar.gz", "requires-python": ">=99"},
                {"filename": "quite_admin-0.10.1-py99-none-any.whl"},
                {"filename": "quite_admin-0.10.2rc1.tar.gz"},
                {"filename": "quite_admin-0.10.3.tar.gz", "yanked": True},
                {"filename": "quite_admin-0.10.4.tar.gz", "yanked": ""},
                {"filename": "quite_admin-0.10.5.tar.gz", "requires-python": "invalid"},
                {"filename": "another_project-99.0.0.tar.gz"},
            ]
        }
    ).encode()
    options = {} if enabled else {"check_for_updates": False}
    admin = Admin(auth=auth, secret_key="s" * 32, secure_cookies=False, **options)
    assert admin.check_for_updates is enabled
    if framework == "fastapi":
        host = FastAPI()
        child = FastAPI()
        admin.mount_fastapi(child, "/control")
        host.mount("/internal", child)
    else:
        host = Litestar(
            route_handlers=[
                Router(path="/internal", route_handlers=[admin.litestar_route("/control")])
            ]
        )

    async with AsyncClient(
        transport=ASGITransport(app=host, root_path="/proxy"), base_url="http://test"
    ) as client:
        prefix = "/proxy/internal/control"
        endpoint = prefix + "/update-status"
        anonymous = await client.get(endpoint)
        assert anonymous.status_code == (303 if enabled else 404)
        assert not anonymous.content
        if enabled:
            assert anonymous.headers["location"] == prefix + "/login"
        await login(client, prefix)
        assert (await client.get(prefix + "/")).status_code == 200
        assert not package_index.calls

        response = await client.get(endpoint)
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
        if enabled:
            assert response.status_code == 200
            assert response.json() == {"version": "0.9.10"}
            assert (await client.get(endpoint)).json() == response.json()
            [(request, timeout)] = package_index.calls
            assert request.full_url == "https://pypi.org/simple/quite-admin/"
            assert request.get_method() == "GET"
            assert request.data is None
            assert dict(request.header_items()) == {
                "Accept": "application/vnd.pypi.simple.v1+json",
                "User-agent": "quite-admin-update-check",
            }
            assert timeout == updates._SOCKET_TIMEOUT
        else:
            assert response.status_code == 404
            assert not package_index.calls


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_pending_update_check_cannot_restore_logged_out_session(auth, framework, monkeypatch):
    started = asyncio.Event()
    finish = asyncio.Event()

    async def delayed_check(_installed):
        started.set()
        await finish.wait()
        return None

    monkeypatch.setattr(updates.checker, "newer_than", delayed_check)
    host = FastAPI() if framework == "fastapi" else Litestar()
    admin = Admin(
        auth=auth,
        secret_key="s" * 32,
        secure_cookies=False,
        session_cookie="update_test_session",
    )
    getattr(admin, "mount_" + framework)(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        form = await client.get("/admin/")
        pending = asyncio.create_task(client.get("/admin/update-status"))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            logout = await client.post("/admin/logout", data={"__csrf": csrf(form)})
            assert logout.headers["location"] == "/admin/login"
        finally:
            finish.set()
            response = await pending

        assert response.status_code == 200
        assert "set-cookie" not in response.headers
        assert (await client.get("/admin/")).headers["location"] == "/admin/login"


async def test_update_cache_retries_failures_and_expires_success(package_index, monkeypatch):
    now = 0.0
    monkeypatch.setattr(updates, "monotonic", lambda: now)
    monkeypatch.setattr(updates, "_MAX_INDEX_BYTES", 128)
    package_index.body = b"x" * 129
    assert await updates.checker.newer_than("0.9.0") is None

    now = updates._RETRY_SECONDS - 1
    package_index.body = b'{"files": [{"filename": "quite_admin-0.9.1.tar.gz"}]}'
    assert await updates.checker.newer_than("0.9.0") is None
    assert len(package_index.calls) == 1

    now += 1
    assert await updates.checker.newer_than("0.9.0") == "0.9.1"
    assert await updates.checker.newer_than("0.9.1") is None
    assert await updates.checker.newer_than("0.9.2") is None
    assert len(package_index.calls) == 2

    now += updates._CACHE_SECONDS - 1
    package_index.body = b'{"files": [{"filename": "quite_admin-0.9.2.tar.gz"}]}'
    assert await updates.checker.newer_than("0.9.0") == "0.9.1"
    now += 1
    assert await updates.checker.newer_than("0.9.0") == "0.9.2"
    assert len(package_index.calls) == 3


async def test_concurrent_update_checks_share_result(package_index):
    package_index.body = b'{"files": [{"filename": "quite_admin-0.9.1.tar.gz"}]}'
    results = await asyncio.gather(*(updates.checker.newer_than("0.9.0") for _ in range(5)))
    assert results == ["0.9.1"] * 5
    assert len(package_index.calls) == 1


async def test_update_cache_limits_wait_and_keeps_one_network_worker(package_index, monkeypatch):
    started = Event()
    release = Event()
    finished = Event()
    now = 0.0
    monkeypatch.setattr(updates, "monotonic", lambda: now)
    monkeypatch.setattr(updates, "_REQUEST_TIMEOUT", 0.1)

    def slow_index():
        started.set()
        try:
            release.wait(5)
        finally:
            finished.set()

    monkeypatch.setattr(updates, "_fetch_version", slow_index)
    try:
        assert await updates.checker.newer_than("0.9.0") is None
        assert started.is_set()
        assert not finished.is_set()

        now += updates._RETRY_SECONDS
        assert await updates.checker.newer_than("0.9.0") is None
        assert not finished.is_set()
    finally:
        release.set()
    assert await to_thread.run_sync(finished.wait, 1)
