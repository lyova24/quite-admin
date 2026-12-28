"""A controlled external executor keeps delivery separate from confirming an import."""

import asyncio
import csv
import io
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from examples.common import make_demo, seed
from quite_admin import OperationHooks, PasswordAuth, Query, exports
from quite_admin._admin.import_jobs import _batch_rows, _input_key
from quite_admin._admin.spreadsheets import _MAX_COLUMNS, _MAX_TEXT
from quite_admin._admin.worker import _BATCH, job_key, part_kind
from quite_admin.storage import MAX_DOCUMENT_BYTES, StorageError

from . import test_bulk_jobs as jobs
from . import test_import_relations as orders
from . import test_imports as uploads
from .helpers import confirm_import, confirmation, csrf, login

feature_demo = orders.feature_demo
import_client = uploads.import_client
queue = jobs.queue


async def approve(client, page, scheduled):
    response = await confirm_import(client, page)
    assert response.status_code == 303, response.text
    prefix = page.request.url.path.removesuffix("actions/import")
    assert len(scheduled) == 1
    url = response.headers["location"]
    assert url == f"{prefix}jobs/{scheduled[0]}"
    return url


async def update_count(client, backend):
    adapter, model = backend
    row = await adapter.create(model, {"name": "item", "count": 7})
    content = f"items.id,items.count\n{row['id']},9"
    page = await uploads.preview(client, content, overwrite="true")
    assert "Ready: 1" in page.text
    return page, {"id": row["id"]}


async def test_import_reuses_one_sqlite_connection_only_during_worker(
    import_client, web_admin, queue, monkeypatch
):
    web_admin.configure("items", options=replace(uploads.OPTIONS, import_fields=("name",)))
    count = _BATCH + 1
    content = "items.id,items.name\n" + "".join(f",new-{i}\n" for i in range(count))
    page = await uploads.preview(import_client, content, create="true")
    url = await approve(import_client, page, queue)
    connect = sqlite3.connect
    connections = []

    def track(database, *args, **kwargs):
        connection = connect(database, *args, **kwargs)
        if str(database) == str(web_admin.storage.path):
            connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", track)
    await web_admin.run_bulk_job(queue.pop())
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")
    assert (await jobs.progress(import_client, url))["succeeded"] == count
    assert len(connections) > 1


@pytest.mark.parametrize(("bulk_all", "window"), [(False, True), (False, False), (True, False)])
async def test_import_confirmation_queues_once_without_enabling_all_matching_actions(
    import_client, web_admin, web_backend, queue, bulk_all, window
):
    adapter, model = web_backend
    if not window:
        # Keep checked writes but remove traversal of all matching records.
        methods = (
            "discover",
            "describe",
            "create",
            "get",
            "list",
            "update",
            "delete",
            "save_checked",
        )
        web_admin.sources[0].adapter = SimpleNamespace(
            **{method: getattr(adapter, method) for method in methods}
        )
    web_admin.configure("items", options=replace(uploads.OPTIONS, bulk_all=bulk_all))
    page, key = await update_count(import_client, web_backend)
    listing = await import_client.get(jobs.TABLE)
    assert f'href="{jobs.JOBS}"' in listing.text
    assert "data-bulk-matching" not in listing.text
    data = {"__csrf": csrf(page), "action": "delete"}
    assert (await import_client.post(jobs.START, data=data)).status_code == 404
    assert (await confirm_import(import_client, page, __csrf="invalid")).status_code == 403
    assert not queue
    url = await approve(import_client, page, queue)
    assert (await confirm_import(import_client, page)).status_code == 400
    assert len(queue) == 1 and (await adapter.get(model, key))["count"] == 7
    summary = await jobs.progress(import_client, url)
    assert summary["label"] == "Data import" and summary["total"] == 1
    assert not summary["succeeded"] and not summary["failed"]
    assert url in (await import_client.get(jobs.JOBS)).text
    assert (await import_client.get(url + "/results")).status_code == 404
    assert confirmation(page) not in str(summary)
    identifier = queue.pop()
    await asyncio.gather(web_admin.run_bulk_job(identifier), web_admin.run_bulk_job(identifier))
    await web_admin.run_bulk_job(identifier)
    final = await jobs.progress(import_client, url)
    assert final["status"] == "completed" and final["succeeded"] == 1
    assert (await adapter.get(model, key))["count"] == 9
    events = (await web_admin.storage.activities(action="edit")).events
    assert len(events) == 1 and events[0].outcome == "success"
    report = await import_client.get(url + "/results")
    assert report.status_code == 200 and report.headers["cache-control"] == "no-store"
    assert "Import results" in report.text and "Succeeded: 1" in report.text


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
async def test_import_job_preserves_source_numbers_and_retries_only_failed_rows(
    import_client, web_admin, web_backend, queue, kind, caplog
):
    adapter, model = web_backend
    rows = [
        await adapter.create(model, {"name": name}) for name in ("ok", "invalid", "stale", "retry")
    ]
    keys = [str(row["id"]) for row in rows]
    file = exports.download(
        "items",
        kind,
        ["items.id", "items.count", "items.note"],
        [
            [keys[0], "1", "private remark"],
            [keys[1], "invalid", ""],
            ["", "", ""],
            [keys[2], "3", ""],
            [keys[3], "4", "private error value"],
        ],
    )
    calls = []

    async def before_write(operation):
        calls.append(operation.record["name"])
        if calls[-1] == "retry" and calls.count("retry") == 1:
            raise RuntimeError("PRIVATE_EXCEPTION_DETAILS")

    web_admin.hooks = OperationHooks(before_write=before_write)
    review = await uploads.preview(import_client, file.body, "items." + kind, overwrite="true")
    assert "Ready: 3" in review.text and "Failed: 1" in review.text
    url = await approve(import_client, review, queue)
    assert not calls
    await adapter.update(model, {"id": rows[2]["id"]}, {"count": 99})
    await web_admin.run_bulk_job(queue.pop())
    first = await jobs.progress(import_client, url)
    assert first["total"] == 3 and first["succeeded"] == 1 and first["failed"] == 2
    assert calls == ["ok", "retry"]
    errors = await import_client.get(url + "/errors.csv")
    assert errors.status_code == 200 and errors.headers["cache-control"] == "no-store"
    _, *failed = csv.reader(io.StringIO(errors.content.decode("utf-8-sig")))
    assert failed == [["5", "409"], ["6", "500"]]
    result = await import_client.get(url + "/results")
    assert "Succeeded: 1" in result.text and "Failed: 2" in result.text
    for private in ("PRIVATE_EXCEPTION_DETAILS", "private error value", "private remark"):
        assert private not in caplog.text + str(first) + errors.text + result.text
    await jobs.command(import_client, url, csrf(review), "retry")
    await web_admin.run_bulk_job(queue.pop())
    final = await jobs.progress(import_client, url)
    assert final["status"] == "completed" and final["succeeded"] == 2 and final["failed"] == 1
    assert calls == ["ok", "retry", "retry"]
    assert [(await adapter.get(model, {"id": row["id"]}))["count"] for row in rows] == [1, 0, 99, 4]
    errors = await import_client.get(url + "/errors.csv")
    assert errors.content.decode("utf-8-sig").splitlines()[1:] == ["5,409"]


async def test_import_job_owner_only_controls_and_reports(
    import_client, web_admin, web_backend, queue
):
    adapter, model = web_backend
    page, key = await update_count(import_client, web_backend)
    url = await approve(import_client, page, queue)
    data = {"__csrf": "bad", "command": "cancel"}
    assert (await import_client.post(url, data=data)).status_code == 403
    await adapter.update(model, key, {"count": 11})
    await web_admin.run_bulk_job(queue.pop())
    assert (await jobs.progress(import_client, url))["failed"] == 1
    reports = (url, url + "/errors.csv", url + "/results")
    for path in reports:
        assert (await import_client.get(path)).status_code == 200
    import_client.cookies.clear()
    assert (await import_client.get(url)).headers["location"] == "/admin/login"
    web_admin.auth = PasswordAuth({**web_admin.auth.users, "other": web_admin.auth.users["admin"]})
    response = await import_client.post(
        "/admin/login",
        data={
            "__csrf": csrf(await import_client.get("/admin/login")),
            "username": "other",
            "password": "correct horse battery staple",
        },
    )
    assert response.status_code == 303
    assert url not in (await import_client.get(jobs.JOBS)).text
    for path in reports:
        assert (await import_client.get(path)).status_code == 404
    fields = {"__csrf": csrf(await import_client.get(jobs.TABLE)), "command": "retry"}
    assert (await import_client.post(url, data=fields)).status_code == 404
    assert not queue


async def test_cancelled_import_ignores_late_delivery(import_client, web_admin, web_backend, queue):
    adapter, model = web_backend
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    await jobs.command(import_client, url, csrf(review), "cancel")
    await web_admin.run_bulk_job(queue.pop())
    result = await jobs.progress(import_client, url)
    assert result["status"] == "cancelled" and not result["succeeded"]
    assert (await adapter.get(model, key))["count"] == 7


@pytest.mark.parametrize("revoked", ["edit", "authentication"])
async def test_import_job_rechecks_owner_and_collection_access_before_writes(
    import_client, web_admin, web_backend, queue, revoked
):
    adapter, model = web_backend
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    auth = web_admin.auth
    if revoked == "edit":
        web_admin.configure("items", options=replace(uploads.OPTIONS, can_edit=False))
    else:
        web_admin.auth = PasswordAuth({"other": auth.users["admin"]})
    await web_admin.run_bulk_job(queue.pop())
    assert (await adapter.get(model, key))["count"] == 7
    if revoked == "edit":
        assert (await import_client.get(url)).status_code == 403
        fields = {"__csrf": csrf(review), "command": "resume"}
        assert (await import_client.post(url, data=fields)).status_code == 403
        assert not queue
    web_admin.auth = auth
    web_admin.configure("items", options=uploads.OPTIONS)
    assert (await jobs.progress(import_client, url))["status"] == "stopped"
    await jobs.command(import_client, url, csrf(review), "resume")
    await web_admin.run_bulk_job(queue.pop())
    assert (await jobs.progress(import_client, url))["status"] == "completed"
    assert (await adapter.get(model, key))["count"] == 9


async def test_import_survives_executor_failure_without_replaying_the_confirmation(
    import_client, web_admin, web_backend, queue
):
    adapter, model = web_backend
    review, key = await update_count(import_client, web_backend)
    executor = web_admin.job_executor

    async def unavailable(identifier):
        queue.append(identifier)
        raise RuntimeError("queue unavailable")

    web_admin.job_executor = unavailable
    response = await confirm_import(import_client, review)
    assert response.status_code == 503
    assert (await confirm_import(import_client, review)).status_code == 400
    assert len(queue) == 1
    identifier = queue.pop()
    url = f"{jobs.JOBS}/{identifier}"
    assert (await jobs.progress(import_client, url))["status"] == "stopped"
    await web_admin.run_bulk_job(identifier)
    assert (await adapter.get(model, key))["count"] == 7
    web_admin.job_executor = executor
    await jobs.command(import_client, url, csrf(review), "resume")
    assert queue == [identifier]
    await web_admin.run_bulk_job(queue.pop())
    assert (await jobs.progress(import_client, url))["status"] == "completed"
    assert (await adapter.get(model, key))["count"] == 9


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("hook", ["before_write", "after_write"])
async def test_interruption_audits_the_commit_without_replaying_an_unconfirmed_write(
    import_client, web_admin, web_backend, queue, hook, legacy, monkeypatch
):
    adapter, model = web_backend
    web_admin.history_level = "audit"
    web_admin.configure("items", options=replace(uploads.OPTIONS, import_fields=("name",)))
    review = await uploads.preview(
        import_client, "items.id,items.name\n,first\n,second", create="true"
    )
    url = await approve(import_client, review, queue)
    if legacy:
        prepare = web_admin._prepare_import

        async def prepare_inline(job):
            running = await prepare(job)
            part = await web_admin._import_part(running, 0)
            source = await web_admin.storage.get_document(_input_key(part))
            rows = part.payload["progress"]
            for row, value in zip(rows, source.payload["inputs"], strict=True):
                row["input"] = value
            await web_admin.storage.save_document(
                replace(part, payload={"rows": rows}), expected_revision=part.revision
            )
            await web_admin.storage.delete_document(source.key, expected_revision=source.revision)
            return running

        monkeypatch.setattr(web_admin, "_prepare_import", prepare_inline)

    entered = asyncio.Event()
    calls = []

    async def suspend(operation, saved=None):
        calls.append(operation.values["name"])
        if len(calls) == 1:
            entered.set()
            await asyncio.Event().wait()

    web_admin.hooks = OperationHooks(**{hook: suspend})
    async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(web_admin.run_bulk_job(queue.pop()))
        await entered.wait()
        first.cancel()
    assert (await jobs.progress(import_client, url))["status"] == "stopped"
    committed = hook == "after_write"
    events = (await web_admin.storage.activities(action="create")).events
    assert len(events) == 1 and events[0].outcome == ("success" if committed else "failure")
    await jobs.command(import_client, url, csrf(review), "resume")
    await web_admin.run_bulk_job(queue.pop())
    final = await jobs.progress(import_client, url)
    assert final["status"] == "completed" and final["succeeded"] == final["failed"] == 1
    assert "retry" not in final["controls"]
    report = await import_client.get(url + "/errors.csv")
    assert report.content.decode("utf-8-sig").splitlines()[1:] == ["2,409"]
    assert calls == ["first", "second"]
    assert (await adapter.list(model, Query())).total == (2 if committed else 1)
    assert "Write interrupted" in (await import_client.get(url + "/results")).text
    (result,) = await web_admin.storage.documents("bulk-rows:" + url.split("/")[-1])
    assert all("input" not in row for row in result.payload["rows" if legacy else "progress"])


async def test_import_retries_only_remaining_failures_across_three_batches(
    import_client, web_admin, web_backend, queue
):
    adapter, model = web_backend
    web_admin.configure("items", options=replace(uploads.OPTIONS, import_fields=("name",)))
    names = [f"item-{index}" for index in range(104)]
    content = "items.id,items.name\n" + "".join(f",{name}\n" for name in names)
    page = await uploads.preview(import_client, content, create="true")
    url = await approve(import_client, page, queue)
    calls = []
    failing = {names[0], names[56], names[103]}

    async def transient(operation):
        name = operation.values["name"]
        calls.append(name)
        if name in failing:
            raise RuntimeError()

    web_admin.hooks = OperationHooks(before_write=transient)
    await web_admin.run_bulk_job(queue.pop())

    async def retained_inputs():
        parts = await web_admin.storage.documents("bulk-rows:" + url.split("/")[-1])
        return sum(value is not None for part in parts for value in part.payload.get("inputs", []))

    first = await jobs.progress(import_client, url)
    assert await retained_inputs() == 3
    assert first["succeeded"] == 101 and first["failed"] == 3 and calls == names
    calls.clear()
    failing = {names[56]}
    await jobs.command(import_client, url, csrf(page), "retry")
    await web_admin.run_bulk_job(queue.pop())
    second = await jobs.progress(import_client, url)
    assert await retained_inputs() == 1
    assert second["succeeded"] == 103 and second["failed"] == 1
    assert calls == [names[0], names[56], names[103]]
    report = await import_client.get(url + "/errors.csv")
    assert report.content.decode("utf-8-sig").splitlines()[1:] == ["58,500"]
    calls.clear()
    failing.clear()
    await jobs.command(import_client, url, csrf(page), "retry")
    await web_admin.run_bulk_job(queue.pop())
    final = await jobs.progress(import_client, url)
    assert await retained_inputs() == 0
    assert final["succeeded"] == final["total"] == 104 and final["failed"] == 0
    assert "retry" not in final["controls"] and calls == [names[56]]
    assert (await adapter.list(model, Query())).total == 104


async def test_import_related_customer_survives_pause_new_worker_and_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("QUITE_ADMIN_SECRET", "job-worker-test-" * 3)
    monkeypatch.setenv("QUITE_ADMIN_PASSWORD", "correct horse battery staple")
    monkeypatch.setenv("QUITE_ADMIN_DEMO_DB", f"sqlite:///{tmp_path}/orders.db")
    admin, engine, sessions = make_demo()
    seed(engine, sessions)
    initial, customers = orders.snapshot(sessions)
    scheduled = []
    entered, release = asyncio.Event(), asyncio.Event()

    async def enqueue(identifier):
        scheduled.append(identifier)

    async def suspend(operation):
        if operation.collection == "orders":
            entered.set()
            await release.wait()

    async def transient(operation):
        if operation.collection == "orders" and operation.values["status"] == "import-51":
            raise RuntimeError("temporary failure")

    admin.job_executor = enqueue
    admin.hooks = OperationHooks(before_write=suspend)
    app = FastAPI()
    admin.mount_fastapi(app)
    try:
        async with (
            admin.lifespan(),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            await login(client)
            rows = [["", f"import-{i}", *orders.NEW[2:]] for i in range(52)]
            page = await orders.preview(client, rows, kind="xlsx", **orders.CREATE_BOTH)
            assert "Ready: 52" in page.text
            url = await approve(client, page, scheduled)
            assert orders.snapshot(sessions) == (initial, customers)
            async with asyncio.timeout(30), asyncio.TaskGroup() as tasks:
                tasks.create_task(admin.run_bulk_job(scheduled.pop()))
                await entered.wait()
                await jobs.command(client, url, csrf(page), "pause")
                release.set()
            paused = await jobs.progress(client, url)
            assert paused["status"] == "paused" and 0 < paused["succeeded"] < 52
            await jobs.command(client, url, csrf(page), "resume")
            # No shared Python objects or database sessions with the original worker.
            worker, other_engine, _ = make_demo()
            worker.hooks = OperationHooks(before_write=transient)
            try:
                async with worker.lifespan():
                    await worker.run_bulk_job(scheduled.pop())
            finally:
                other_engine.dispose()
            interrupted = await jobs.progress(client, url)
            assert interrupted["succeeded"] == 51 and interrupted["failed"] == 1
            await jobs.command(client, url, csrf(page), "retry")
            await admin.run_bulk_job(scheduled.pop())
            final = await jobs.progress(client, url)
            assert final["status"] == "completed" and final["succeeded"] == final["total"] == 52
            updated, people = orders.snapshot(sessions)
            assert people[:-1] == customers and people[-1].email == orders.NEW[-1]
            new_orders = updated[len(initial) :]
            assert len(new_orders) == 52
            assert {item.customer_id for item in new_orders} == {people[-1].id}
            assert {item.status for item in new_orders} == {row[1] for row in rows}
    finally:
        engine.dispose()


async def test_ten_thousand_creates_can_be_queued_and_cancelled_before_delivery(
    import_client, web_admin, web_backend, queue
):
    adapter, model = web_backend
    web_admin.configure("items", options=replace(uploads.OPTIONS, import_fields=("name",)))
    # The uncompressed plan with 10,000 row digests exceeds a single service document.
    content = "items.id,items.name\n" + "".join(
        f",New product sample {i:05d}\n" for i in range(10_000)
    )
    review = await uploads.preview(import_client, content, create="true")
    assert "Ready: 10000" in review.text
    url = await approve(import_client, review, queue)
    assert (await jobs.progress(import_client, url))["total"] == 10_000
    assert (await adapter.list(model, Query())).total == 0
    await jobs.command(import_client, url, csrf(review), "cancel")
    await web_admin.run_bulk_job(queue.pop())
    assert (await jobs.progress(import_client, url))["status"] == "cancelled"
    assert (await adapter.list(model, Query())).total == 0


async def test_import_rechecks_access_between_generated_key_creates(
    import_client, web_admin, web_backend, queue
):
    adapter, model = web_backend
    allowed = True

    def permission(request, identity, action):
        return allowed or action != "edit"

    def revoke(operation, saved):
        nonlocal allowed
        allowed = False

    web_admin.configure(
        "items", options=replace(uploads.OPTIONS, import_fields=("name",), permission=permission)
    )
    web_admin.hooks = OperationHooks(after_write=revoke)
    page = await uploads.preview(
        import_client, "items.id,items.name\n,first\n,second", create="true"
    )
    url = await approve(import_client, page, queue)
    await web_admin.run_bulk_job(queue.pop())
    assert (await adapter.list(model, Query())).total == 1
    assert (await import_client.get(url + "/results")).status_code == 403
    allowed = True
    assert (await jobs.progress(import_client, url))["failed"] == 1
    assert (await import_client.get(url + "/errors.csv")).text.endswith("3,403\r\n")


async def test_import_does_not_retry_lost_insert_response(
    import_client, web_admin, web_backend, queue
):
    adapter, model = web_backend

    async def create(operation, payload):
        await adapter.create(model, dict(operation.values))
        raise TimeoutError()

    web_admin.configure(
        "items", options=replace(uploads.OPTIONS, import_fields=("name",), create_handler=create)
    )
    page = await uploads.preview(import_client, "items.id,items.name\n,first", create="true")
    url = await approve(import_client, page, queue)
    await web_admin.run_bulk_job(queue.pop())
    summary = await jobs.progress(import_client, url)
    assert summary["uncertain"] == summary["failed"] == 1 and "retry" not in summary["controls"]
    assert "Write interrupted" in (await import_client.get(url + "/results")).text
    assert (await adapter.list(model, Query())).total == 1


@pytest.mark.parametrize("report", ["/results", "/errors.csv"])
async def test_import_report_cannot_mix_attempts(
    import_client, web_admin, web_backend, queue, monkeypatch, report
):
    adapter, model = web_backend
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    await adapter.update(model, key, {"count": 11})
    await web_admin.run_bulk_job(queue.pop())
    read_part = web_admin._import_part

    async def retry_during_read(job, offset):
        await jobs.command(import_client, url, csrf(review), "retry")
        return await read_part(job, offset)

    monkeypatch.setattr(web_admin, "_import_part", retry_during_read)
    assert (await import_client.get(url + report)).status_code == 409


async def test_failure_before_related_create_allows_next_row_to_create_a_shared_customer(
    feature_demo,
):
    admin, _, sessions, client = feature_demo
    initial, customers = orders.snapshot(sessions)
    scheduled = []
    attempts = 0

    async def enqueue(identifier):
        scheduled.append(identifier)

    def fail_first_customer(operation):
        nonlocal attempts
        if operation.collection == "customers":
            attempts += 1
            if attempts == 1:
                raise RuntimeError()

    admin.job_executor = enqueue
    admin.hooks = OperationHooks(before_write=fail_first_customer)
    review = await orders.preview(client, [orders.NEW, orders.NEW], **orders.CREATE_BOTH)
    url = await approve(client, review, scheduled)
    await admin.run_bulk_job(scheduled.pop())
    first = await jobs.progress(client, url)
    assert first["succeeded"] == first["failed"] == 1
    await jobs.command(client, url, csrf(review), "retry")
    await admin.run_bulk_job(scheduled.pop())
    assert (await jobs.progress(client, url))["succeeded"] == 2
    updated, people = orders.snapshot(sessions)
    assert attempts == 2 and len(people) == len(customers) + 1 and len(updated) == len(initial) + 2
    assert {item.customer_id for item in updated[-2:]} == {people[-1].id}


def test_full_import_batch_fits_the_store_even_for_json_control_characters():
    cells = ["\x01" * (_MAX_TEXT // (_BATCH * _MAX_COLUMNS))] * _MAX_COLUMNS
    rows, inputs = _batch_rows((index, cells, True, "a" * 64) for index in range(_BATCH))
    for payload in ({"inputs": inputs}, {"progress": rows}):
        assert len(json.dumps(payload, ensure_ascii=False).encode()) <= MAX_DOCUMENT_BYTES


async def test_import_persists_cells_once_and_checkpoints_every_insert(
    import_client, web_admin, queue, monkeypatch
):
    web_admin.configure("items", options=replace(uploads.OPTIONS, import_fields=("name", "note")))
    note = "🌐" * 200
    content = "items.id,items.name,items.note\n" + "".join(
        f",product-{index},{note}\n" for index in range(_BATCH)
    )
    page = await uploads.preview(import_client, content, create="true")
    url = await approve(import_client, page, queue)
    identifier = queue.pop()
    kind = "bulk-rows:" + identifier
    save = web_admin.storage.save_document
    input_sizes, progress_sizes, in_flight = [], [], []

    async def measure(document, *, expected_revision=0):
        if document.kind == kind:
            size = len(json.dumps(document.payload, ensure_ascii=False).encode())
            if "inputs" in document.payload:
                input_sizes.append(size)
            elif "progress" in document.payload:
                progress_sizes.append(size)
                in_flight.extend(
                    row["number"]
                    for row in document.payload["progress"]
                    if "attempt" in row and "status" not in row
                )
        return await save(document, expected_revision=expected_revision)

    monkeypatch.setattr(web_admin.storage, "save_document", measure)
    await web_admin.run_bulk_job(identifier)
    assert (await jobs.progress(import_client, url))["succeeded"] == _BATCH
    assert in_flight == list(range(2, _BATCH + 2))
    (size,) = input_sizes
    # In the previous layout the cells alone were written at least 25 times
    # over this uniformly sized, progressively shrinking 50-row batch.
    assert sum(progress_sizes) + size < size * _BATCH // 8
    (result,) = await web_admin.storage.documents(kind)
    assert "progress" in result.payload


@pytest.mark.parametrize("command", ["resume", "cancel"])
@pytest.mark.parametrize("section", ["inputs", "progress"])
@pytest.mark.parametrize("committed", [False, True])
async def test_import_interrupted_during_batch_preparation(
    import_client, web_admin, web_backend, queue, monkeypatch, command, section, committed
):
    adapter, model = web_backend
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    identifier = queue.pop()
    save = web_admin.storage.save_document

    async def interrupt(document, *, expected_revision=0):
        if section in document.payload:
            if committed:
                await save(document, expected_revision=expected_revision)
            raise StorageError()
        return await save(document, expected_revision=expected_revision)

    with monkeypatch.context() as patch:
        patch.setattr(web_admin.storage, "save_document", interrupt)
        await web_admin.run_bulk_job(identifier)
    job = await web_admin.storage.get_document(job_key(identifier))
    assert job.payload["status"] == "stopped" and job.payload["source"]
    parts = await web_admin.storage.documents(part_kind(job))
    assert any("inputs" in part.payload for part in parts) == (section == "inputs" and committed)
    assert any("progress" in part.payload for part in parts) == (section == "inputs" or committed)
    await jobs.command(import_client, url, csrf(review), command)
    if command == "resume":
        await web_admin.run_bulk_job(queue.pop())
        assert (await jobs.progress(import_client, url))["succeeded"] == 1
        assert (await adapter.get(model, key))["count"] == 9
    else:
        await web_admin._close_jobs()
        assert (await jobs.progress(import_client, url))["status"] == "cancelled"
        assert not await web_admin.storage.documents(part_kind(job))
        assert (await adapter.get(model, key))["count"] == 7
    assert not (await web_admin.storage.get_document(job.key)).payload.get("source")
    assert not any(
        "inputs" in part.payload for part in await web_admin.storage.documents(part_kind(job))
    )


async def test_import_survives_store_retry_after_progress_insert(
    import_client, web_admin, web_backend, queue, monkeypatch
):
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    save = web_admin.storage.save_document

    async def retry(document, *, expected_revision=0):
        if not expected_revision and "progress" in document.payload:
            await save(document)  # The store commits, loses the reply and retries.
        return await save(document, expected_revision=expected_revision)

    monkeypatch.setattr(web_admin.storage, "save_document", retry)
    await web_admin.run_bulk_job(queue.pop())
    assert (await jobs.progress(import_client, url))["succeeded"] == 1
    adapter, model = web_backend
    assert (await adapter.get(model, key))["count"] == 9
    assert len((await web_admin.storage.activities(action="edit")).events) == 1


@pytest.mark.parametrize("deleted", [False, True])
async def test_import_resumes_after_input_cleanup_failure_without_replaying_insert(
    import_client, web_admin, web_backend, queue, monkeypatch, deleted
):
    adapter, model = web_backend
    web_admin.configure("items", options=replace(uploads.OPTIONS, import_fields=("name",)))
    page = await uploads.preview(import_client, "items.id,items.name\n,created", create="true")
    url = await approve(import_client, page, queue)
    identifier = queue.pop()
    prefix = f"bulk-rows:{identifier}:0:input:"
    delete = web_admin.storage.delete_document

    async def interrupt(key, *, expected_revision):
        if not key.startswith(prefix) or deleted:
            await delete(key, expected_revision=expected_revision)
        if key.startswith(prefix):
            raise StorageError()

    with monkeypatch.context() as patch:
        patch.setattr(web_admin.storage, "delete_document", interrupt)
        await web_admin.run_bulk_job(identifier)
    assert (await jobs.progress(import_client, url))["status"] == "stopped"
    assert (await adapter.list(model, Query())).total == 1
    await jobs.command(import_client, url, csrf(page), "resume")
    await web_admin.run_bulk_job(queue.pop())
    final = await jobs.progress(import_client, url)
    assert final["succeeded"] == 1 and not final["failed"]
    assert len((await web_admin.storage.activities(action="create")).events) == 1
    assert not any(
        "inputs" in part.payload
        for part in await web_admin.storage.documents(f"bulk-rows:{identifier}")
    )


@pytest.mark.parametrize("command", ["resume", "cancel"])
@pytest.mark.parametrize("lost_response", [False, True])
async def test_superseded_worker_cannot_restore_cleaned_import_inputs(
    import_client, web_admin, web_backend, queue, monkeypatch, command, lost_response
):
    from quite_admin._admin import worker

    adapter, model = web_backend
    clock = 1000
    monkeypatch.setattr(worker, "time", lambda: clock)
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    identifier = queue.pop()
    entered, release = asyncio.Event(), asyncio.Event()
    save = web_admin.storage.save_document
    prefix = f"bulk-rows:{identifier}:0:input:"

    async def hold_first_input(document, *, expected_revision=0):
        if (
            document.key.startswith(prefix)
            and not entered.is_set()
            and (not lost_response or "inputs" in document.payload)
        ):
            entered.set()
            await release.wait()
            if lost_response:
                # The worker cannot compensate for a committed write if its
                # response is lost. The store itself must reject the late CAS.
                await save(document, expected_revision=expected_revision)
                raise StorageError()
        return await save(document, expected_revision=expected_revision)

    monkeypatch.setattr(web_admin.storage, "save_document", hold_first_input)
    async with asyncio.timeout(15), asyncio.TaskGroup() as workers:
        workers.create_task(web_admin.run_bulk_job(identifier))
        await entered.wait()
        clock += worker._LEASE + 1
        await jobs.command(import_client, url, csrf(review), command)
        if command == "resume":
            await web_admin.run_bulk_job(queue.pop())
        else:
            await web_admin._close_jobs()
        release.set()
    final = await jobs.progress(import_client, url)
    assert final["status"] == ("completed" if command == "resume" else "cancelled")
    assert (await adapter.get(model, key))["count"] == (9 if command == "resume" else 7)
    assert not any(
        "inputs" in part.payload
        for part in await web_admin.storage.documents(f"bulk-rows:{identifier}")
    )


async def test_two_expired_workers_cannot_refill_a_recreated_input_reservation(
    import_client, web_admin, web_backend, queue, monkeypatch
):
    from quite_admin._admin import worker

    clock = 1000
    monkeypatch.setattr(worker, "time", lambda: clock)
    review, _ = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    identifier = queue.pop()
    prefix = f"bulk-rows:{identifier}:0:input:"
    save = web_admin.storage.save_document
    reserving, filling = asyncio.Event(), asyncio.Event()
    completed, recreated = asyncio.Event(), asyncio.Event()

    async def hold_writes(document, *, expected_revision=0):
        if document.key.startswith(prefix) and not reserving.is_set():
            reserving.set()
            await completed.wait()
            await save(document, expected_revision=expected_revision)
            recreated.set()
            await second
            # Neither worker can run compensating cleanup after losing the reply.
            raise StorageError()
        if document.key.startswith(prefix) and document.payload and not filling.is_set():
            filling.set()
            await recreated.wait()
            # Another slot can have the same revision, but never the same key.
            await save(document, expected_revision=expected_revision)
            raise StorageError()
        return await save(document, expected_revision=expected_revision)

    monkeypatch.setattr(web_admin.storage, "save_document", hold_writes)
    async with asyncio.timeout(15), asyncio.TaskGroup() as workers:
        workers.create_task(web_admin.run_bulk_job(identifier))
        await reserving.wait()
        clock += worker._LEASE + 1
        await jobs.command(import_client, url, csrf(review), "resume")
        second = workers.create_task(web_admin.run_bulk_job(queue.pop()))
        await filling.wait()
        clock += worker._LEASE + 1
        await jobs.command(import_client, url, csrf(review), "resume")
        await web_admin.run_bulk_job(queue.pop())
        assert not any(
            "inputs" in part.payload
            for part in await web_admin.storage.documents(f"bulk-rows:{identifier}")
        )
        completed.set()
    assert (await jobs.progress(import_client, url))["succeeded"] == 1
    assert not any(
        "inputs" in part.payload
        for part in await web_admin.storage.documents(f"bulk-rows:{identifier}")
    )


async def test_import_never_uses_another_owners_inputs(
    import_client, web_admin, web_backend, queue, monkeypatch
):
    adapter, model = web_backend
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    identifier = queue.pop()
    read = web_admin.storage.get_document

    async def mismatch(document_key):
        document = await read(document_key)
        if document and "inputs" in document.payload:
            return replace(document, owner="other")
        return document

    with monkeypatch.context() as patch:
        patch.setattr(web_admin.storage, "get_document", mismatch)
        await web_admin.run_bulk_job(identifier)
    assert (await jobs.progress(import_client, url))["status"] == "stopped"
    assert (await adapter.get(model, key))["count"] == 7
    await jobs.command(import_client, url, csrf(review), "resume")
    await web_admin.run_bulk_job(queue.pop())
    assert (await jobs.progress(import_client, url))["succeeded"] == 1


@pytest.mark.parametrize("section", ["inputs", "progress"])
async def test_current_worker_can_finish_when_expired_worker_wins_insert(
    import_client, web_admin, web_backend, queue, monkeypatch, section
):
    from quite_admin._admin import worker

    clock = 1000
    monkeypatch.setattr(worker, "time", lambda: clock)
    review, key = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    identifier = queue.pop()
    save = web_admin.storage.save_document
    first, second = asyncio.Event(), asyncio.Event()

    async def cross_inserts(document, *, expected_revision=0):
        if section in document.payload and not second.is_set():
            if not first.is_set():
                first.set()
                await second.wait()
            else:
                second.set()
                await previous
        return await save(document, expected_revision=expected_revision)

    monkeypatch.setattr(web_admin.storage, "save_document", cross_inserts)
    async with asyncio.timeout(15), asyncio.TaskGroup() as workers:
        previous = workers.create_task(web_admin.run_bulk_job(identifier))
        await first.wait()
        clock += worker._LEASE + 1
        await jobs.command(import_client, url, csrf(review), "resume")
        await web_admin.run_bulk_job(queue.pop())
    final = await jobs.progress(import_client, url)
    assert final["status"] == "completed" and final["succeeded"] == 1
    adapter, model = web_backend
    assert (await adapter.get(model, key))["count"] == 9
    assert len((await web_admin.storage.activities(action="edit")).events) == 1


@pytest.mark.parametrize("remove", [True, False])
async def test_import_cancellation_cleans_other_parts_after_concurrent_cleanup(
    import_client, web_admin, web_backend, queue, monkeypatch, remove
):
    review, _ = await update_count(import_client, web_backend)
    url = await approve(import_client, review, queue)
    identifier = queue.pop()
    prepare = web_admin._prepare_import

    async def pause_before_write(job):
        await web_admin._control_job(job, "pause")
        return await prepare(job)

    monkeypatch.setattr(web_admin, "_prepare_import", pause_before_write)
    await web_admin.run_bulk_job(identifier)
    job = await web_admin.storage.get_document(job_key(identifier))
    assert job.payload["status"] == "paused"
    parts = await web_admin.storage.documents(part_kind(job))
    assert len(parts) == 2
    delete = web_admin.storage.delete_document
    raced = False

    async def race(key, *, expected_revision):
        nonlocal raced
        if not raced:
            raced = True
            if remove:
                await delete(key, expected_revision=expected_revision)
            else:
                part = await web_admin.storage.get_document(key)
                await web_admin.storage.save_document(part, expected_revision=expected_revision)
        await delete(key, expected_revision=expected_revision)

    monkeypatch.setattr(web_admin.storage, "delete_document", race)
    await jobs.command(import_client, url, csrf(review), "cancel")
    await web_admin._close_jobs()
    assert raced and not await web_admin.storage.documents(part_kind(job))
