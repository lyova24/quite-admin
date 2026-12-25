"""End-to-end all-matching operations, including out-of-process worker delivery."""

import asyncio
import csv
import io

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import (
    Admin,
    ModelOptions,
    OperationHooks,
    PasswordAuth,
    Query,
    RecordAction,
    RecordPage,
    current_operation,
)

from . import test_relations
from .helpers import BACKENDS, confirmation, csrf, login

related_backend = test_relations.related_backend
TABLE = "/admin/models/items/"
JOBS = TABLE + "jobs"
START = JOBS + "/start"


@pytest.fixture(params=["fastapi", "litestar"])
async def client(request, web_admin):
    web_admin.configure(
        "items", options=ModelOptions(bulk_all=True, exclude=("internal",), search_fields=("name",))
    )
    host = FastAPI() if request.param == "fastapi" else Litestar()
    getattr(web_admin, "mount_" + request.param)(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        yield client
    await web_admin.aclose()


@pytest.fixture
def queue(web_admin):
    scheduled = []

    async def enqueue(job_id):
        scheduled.append(job_id)

    web_admin.job_executor = enqueue
    return scheduled


async def preview(client, query="", **fields):
    page = await client.get(TABLE + query)
    assert "data-bulk-matching" in page.text
    data = {"__csrf": csrf(page), "action": "delete", **fields}
    response = await client.post(START + query, data=data)
    assert response.status_code == 200, response.text
    return response


async def start(client, review):
    response = await client.post(
        review.request.url,
        data={"__csrf": csrf(review), "__confirmation": confirmation(review)},
    )
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith(JOBS + "/")
    return location


async def progress(client, url):
    response = await client.get(url, headers={"X-Quite-Admin-Job": "1"})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


async def command(client, url, token, name):
    response = await client.post(url, data={"__csrf": token, "command": name})
    assert response.status_code == 303, response.text
    assert response.headers["location"] == url


@pytest.mark.parametrize("web_backend", BACKENDS, indirect=True)
async def test_job_deletes_all_matches_across_pages_only_after_confirmation(
    client, web_admin, web_backend
):
    adapter, model = web_backend
    for name in ("target one", "target two", "target three", "kept"):
        await adapter.create(model, {"name": name, "count": 10})
    outside = await adapter.create(model, {"name": "target excluded", "count": 5})
    review = await preview(
        client,
        "?page=2&limit=1&sort=name&direction=desc&q=target&f.count.gt=5",
        keys=adapter.describe(model).record_key(outside),
    )
    assert "Matching records: 3" in review.text and "target" in review.text
    assert (await adapter.list(model, Query())).total == 5
    url = await start(client, review)
    async with asyncio.timeout(15):
        while True:
            job = await progress(client, url)
            if job["status"] not in {"preparing", "running"}:
                break
            await asyncio.sleep(0.01)
    assert job["status"] == "completed"
    assert job["succeeded"] == job["total"] == 3 and job["failed"] == 0
    remaining = (await adapter.list(model, Query())).records
    assert {row["name"] for row in remaining} == {"kept", "target excluded"}
    assert url in (await client.get(JOBS)).text
    events = (await web_admin.storage.activities()).events
    assert len(events) == 3
    assert all(event.action == "delete" and event.outcome == "success" for event in events)


async def test_job_pause_resume_preserves_snapshot_and_skips_duplicate_delivery(
    client, web_admin, web_backend, queue
):
    adapter, model = web_backend
    ids = []
    for index in range(105):
        row = await adapter.create(model, {"name": f"entry {index}", "count": 1})
        ids.append(row["id"])
    calls = []
    started, release = asyncio.Event(), asyncio.Event()

    async def reset(operation):
        calls.append(operation.key["id"])
        if len(calls) == 1:
            started.set()
            await release.wait()
        return await adapter.update(model, operation.key, {"count": 0})

    web_admin.configure(
        "items",
        options=ModelOptions(
            bulk_all=True,
            pagination="cursor",
            bulk_actions=(RecordAction("reset", "Reset counters", reset),),
        ),
    )
    review = await preview(client, "?f.count.eq=1", action="action:reset")
    url = await start(client, review)
    assert queue == [url.rsplit("/", 1)[1]] and not calls
    job_id = queue.pop()
    async with asyncio.timeout(30):
        async with asyncio.TaskGroup() as workers:
            workers.create_task(web_admin.run_bulk_job(job_id))
            await started.wait()
            assert (await progress(client, url))["prepared"] == len(ids)
            await command(client, url, csrf(review), "pause")
            release.set()
        paused = await progress(client, url)
        assert paused["status"] == "paused"
        assert 0 < paused["succeeded"] == len(calls) < len(ids)
        late = await adapter.create(model, {"name": "added after snapshot", "count": 1})
        await command(client, url, csrf(review), "resume")
        assert queue == [job_id]
        await asyncio.gather(web_admin.run_bulk_job(job_id), web_admin.run_bulk_job(job_id))
    final = await progress(client, url)
    assert final["status"] == "completed" and final["succeeded"] == len(ids)
    assert calls == ids
    assert (await adapter.get(model, {"id": late["id"]}))["count"] == 1


async def test_job_per_key_permissions_stale_writes_hooks_and_retry_failed_only(
    client, web_admin, web_backend, queue, caplog
):
    adapter, model = web_backend
    rows = [
        await adapter.create(model, {"name": name, "count": 5})
        for name in ("first", "changed", "transient", "denied")
    ]
    denied = {adapter.describe(model).record_key(rows[3])}
    calls = []
    committed = []

    def permission(request, identity, action):
        return request.path_params.get("key") not in denied

    async def reset(operation):
        assert current_operation() is operation and operation.identity.subject == "admin"
        name = operation.record["name"]
        calls.append(name)
        if name == "first":
            await adapter.update(model, {"id": rows[1]["id"]}, {"count": 9})
        if name == "transient" and calls.count(name) == 1:
            raise RuntimeError("PRIVATE_EXCEPTION_DETAILS")
        return await adapter.update(model, operation.key, {"count": 0})

    web_admin.history_level = "audit"
    web_admin.hooks = OperationHooks(after_write=lambda op, result: committed.append(result["id"]))
    web_admin.configure(
        "items",
        options=ModelOptions(
            bulk_all=True,
            actions=(RecordAction("reset", "Reset", reset, permission=permission, bulk=True),),
        ),
    )
    review = await preview(client, action="action:reset")
    url = await start(client, review)
    await web_admin.run_bulk_job(queue.pop())
    first = await progress(client, url)
    assert first["succeeded"] == 1 and first["failed"] == 3
    assert calls == ["first", "transient"] and committed == [rows[0]["id"]]
    report = await client.get(url + "/errors.csv")
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/csv")
    _, *errors = csv.reader(io.StringIO(report.content.decode("utf-8-sig")))
    assert sorted(errors) == [["2", "409"], ["3", "500"], ["4", "403"]]
    assert "PRIVATE_EXCEPTION_DETAILS" not in caplog.text + report.text + str(first)
    denied.clear()
    await command(client, url, csrf(review), "retry")
    await web_admin.run_bulk_job(queue.pop())
    retried = await progress(client, url)
    assert retried["succeeded"] == 3 and retried["failed"] == 1
    assert calls == ["first", "transient", "transient", "denied"]
    assert (await adapter.get(model, {"id": rows[1]["id"]}))["count"] == 9
    events = (await web_admin.storage.activities(action="action:reset")).events
    assert len(events) == 7 and sum(e.outcome == "success" for e in events) == 3


async def test_job_opt_in_filters_and_confirmation_are_enforced(
    client, web_admin, web_backend, queue, monkeypatch
):
    adapter, model = web_backend
    await adapter.create(model, {"name": "keep"})
    review = await preview(client, "?q=keep")
    data = {"__csrf": csrf(review), "__confirmation": confirmation(review)}
    form = {"__csrf": csrf(review), "action": "delete"}
    assert (await client.post(START + "?f.internal.eq=x", data=form)).status_code == 400
    assert (await client.post(START + "?f.count.gt=bad", data=form)).status_code == 422
    assert (await client.post(START + "?q=no-results", data=form)).status_code == 422
    assert (await client.post(START, data=data)).status_code == 400
    for bad_field, status in (("__csrf", 403), ("__confirmation", 400)):
        bad = {**data, bad_field: "invalid"}
        assert (await client.post(review.request.url, data=bad)).status_code == status
    await login(client)
    current = csrf(await client.get(TABLE))
    data["__csrf"] = form["__csrf"] = current
    assert (await client.post(review.request.url, data=data)).status_code == 400
    web_admin.configure("items", options=ModelOptions())
    assert "data-bulk-matching" not in (await client.get(TABLE)).text
    assert (await client.post(START, data=form)).status_code == 404

    # Overriding list() alone should not enable the native unrestricted window reader.
    async def scoped_list(model, query):
        return RecordPage([], 0)

    web_admin.configure("items", options=ModelOptions(bulk_all=True))
    monkeypatch.setattr(adapter, "list", scoped_list)
    assert (await client.post(START, data=form)).status_code == 404
    assert not queue


async def test_job_is_owner_only_replay_safe_and_cancellable(client, web_admin, web_backend, queue):
    adapter, model = web_backend
    row = await adapter.create(model, {"name": "keep"})
    review = await preview(client)
    url = await start(client, review)
    replay = await client.post(
        START, data={"__csrf": csrf(review), "__confirmation": confirmation(review)}
    )
    assert replay.status_code == 409 and len(queue) == 1
    assert (await client.post(url, data={"__csrf": "bad", "command": "cancel"})).status_code == 403
    client.cookies.clear()
    assert (await client.get(url)).headers["location"] == "/admin/login"
    web_admin.auth = PasswordAuth({**web_admin.auth.users, "other": web_admin.auth.users["admin"]})
    response = await client.post(
        "/admin/login",
        data={
            "__csrf": csrf(await client.get("/admin/login")),
            "username": "other",
            "password": "correct horse battery staple",
        },
    )
    assert response.status_code == 303
    assert url not in (await client.get(JOBS)).text
    for path in (url, url + "/errors.csv"):
        assert (await client.get(path)).status_code == 404
    other = {"__csrf": csrf(await client.get(TABLE)), "command": "cancel"}
    assert (await client.post(url, data=other)).status_code == 404
    await login(client)
    await command(client, url, csrf(await client.get(TABLE)), "cancel")
    await web_admin.run_bulk_job(queue.pop())
    assert (await progress(client, url))["status"] == "cancelled"
    assert await adapter.get(model, {"id": row["id"]})


@pytest.mark.parametrize("change", ["membership", "permission", "authentication"])
async def test_queued_job_rechecks_its_scope_before_any_writes(
    client, web_admin, web_backend, queue, change
):
    adapter, model = web_backend
    await adapter.create(model, {"name": "keep"})
    url = await start(client, await preview(client))
    if change == "membership":
        await adapter.create(model, {"name": "new"})
    elif change == "permission":
        web_admin.configure("items", options=ModelOptions(bulk_all=True, can_delete=False))
    else:
        web_admin.auth = PasswordAuth({"other": web_admin.auth.users["admin"]})
    await web_admin.run_bulk_job(queue.pop())
    remaining = (await adapter.list(model, Query())).records
    assert {row["name"] for row in remaining} == (
        {"keep", "new"} if change == "membership" else {"keep"}
    )
    if change == "membership":
        assert (await progress(client, url))["status"] == "changed"


@pytest.mark.parametrize("related_backend", ["sqlalchemy"], indirect=True)
async def test_job_recovers_on_a_new_worker_after_related_access_was_restored(
    related_backend, auth
):
    adapter, models = related_backend
    parent, child = models["parents"], models["children"]
    linked = await adapter.create(parent, {"name": "Selected parent"})
    await adapter.create(child, {"name": "selected", "parent_id": linked["id"]})
    await adapter.create(child, {"name": "unrelated"})
    token = adapter.describe(parent).record_key(linked)
    deliveries = asyncio.Queue()

    def application():
        admin = Admin(
            auth=auth,
            secret_key="s" * 48,
            adapters=[adapter],
            secure_cookies=False,
            job_executor=deliveries.put,
        )
        admin.register(child, options=ModelOptions(slug="items", bulk_all=True))
        return admin

    host = FastAPI()
    admin = application()
    admin.mount_fastapi(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        review = await preview(client, "?r.parent=" + token)
        assert "Matching records: 1" in review.text and "Selected parent" in review.text
        url = await start(client, review)
        admin.configure("parents", options=ModelOptions(permission=lambda r, i, a: a != "view"))
        await admin.run_bulk_job(deliveries.get_nowait())
        assert (await progress(client, url))["status"] == "stopped"
        assert (await adapter.list(child, Query())).total == 2
        admin.configure("parents", options=ModelOptions())
        await command(client, url, csrf(review), "resume")
        worker = application()
        async with worker.lifespan():
            await worker.run_bulk_job(deliveries.get_nowait())
        assert (await progress(client, url))["status"] == "completed"
        assert [row["name"] for row in (await adapter.list(child, Query())).records] == [
            "unrelated"
        ]


async def test_superseded_worker_stops_before_writing_another_row(
    client, web_admin, web_backend, queue, monkeypatch
):
    from quite_admin._admin import worker

    adapter, model = web_backend
    for name in ("before", "after"):
        await adapter.create(model, {"name": name})
    clock = 1000
    monkeypatch.setattr(worker, "time", lambda: clock)
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = []

    async def hold(operation):
        calls.append(operation.record["name"])
        entered.set()
        await finish.wait()

    web_admin.configure(
        "items",
        options=ModelOptions(bulk_all=True, bulk_actions=(RecordAction("hold", "Hold", hold),)),
    )
    review = await preview(client, action="action:hold")
    url = await start(client, review)
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        tasks.create_task(web_admin.run_bulk_job(queue.pop()))
        await entered.wait()
        clock += 301
        assert (await progress(client, url))["status"] == "stopped"
        await command(client, url, csrf(review), "cancel")
        finish.set()
    assert calls == ["before"]
    assert (await progress(client, url))["status"] == "cancelled"


async def test_job_listing_paginates_newest_first(client, web_admin, web_backend, queue):
    adapter, model = web_backend
    await adapter.create(model, {"name": "example"})
    web_admin.history_enabled = False
    urls = [await start(client, await preview(client)) for _ in range(26)]
    page = await client.get(JOBS)
    assert page.status_code == 200 and urls[0] not in page.text
    assert page.text.index(urls[-1]) < page.text.index(urls[1])
    next_page = JOBS + "?after=" + queue[1]
    assert next_page in page.text
    remaining = await client.get(next_page)
    assert urls[0] in remaining.text and urls[1] not in remaining.text


async def test_job_retry_keeps_successes_across_batches(client, web_admin, web_backend, queue):
    adapter, model = web_backend
    for index in range(103):
        await adapter.create(model, {"name": str(index)})
    calls = []
    failing = {"2", "100"}

    async def process(operation):
        name = operation.record["name"]
        calls.append(name)
        if name in failing:
            raise RuntimeError()

    web_admin.configure(
        "items",
        options=ModelOptions(
            bulk_all=True, bulk_actions=(RecordAction("process", "Process", process),)
        ),
    )
    review = await preview(client, action="action:process")
    url = await start(client, review)
    await web_admin.run_bulk_job(queue.pop())
    assert len(calls) == 103 and (await progress(client, url))["failed"] == 2
    failing.clear()
    await command(client, url, csrf(review), "retry")
    await web_admin.run_bulk_job(queue.pop())
    final = await progress(client, url)
    assert final["status"] == "completed" and final["succeeded"] == 103 and not final["failed"]
    assert sorted(calls[103:]) == ["100", "2"]
