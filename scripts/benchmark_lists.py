"""Measure warm, authenticated list requests on a private SQLite fixture."""

import asyncio
import re
import secrets
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, event

from quite_admin import Admin, ModelOptions, PasswordAuth
from quite_admin.adapters.sql import SQLAdapter

SAMPLES = 30
ROWS = 100


async def measure(client, url, statements, *, fragment, expected_queries):
    headers = {"X-Quite-Admin-List": "1"} if fragment else {}
    times = []
    sizes = []
    for sample in range(SAMPLES + 3):
        statements.clear()
        start = perf_counter()
        response = await client.get(url, params={"limit": ROWS, "sort": "rank"}, headers=headers)
        elapsed = (perf_counter() - start) * 1000
        response.raise_for_status()
        assert response.content.count(b'<tr class="record-row') == ROWS
        assert (b'data-list-fragment="' in response.content) == fragment
        if sample >= 3:
            assert len(statements) == expected_queries, f"Unexpected SQL count: {len(statements)}"
            assert sum(statements) == expected_queries - 1
            times.append(elapsed)
            sizes.append(len(response.content))
    size = max(sizes)
    label = url.rstrip("/").split("/")[-1] + (" (fragment)" if fragment else "")
    p95 = quantiles(times, n=100, method="inclusive")[94]
    print(f"| {label} | {expected_queries} | {median(times):.1f} | {p95:.1f} | {size:,} |")
    return size


async def run(folder):
    engine = create_engine(f"sqlite:///{folder}/lists.db")
    metadata = MetaData()
    for name in ("standard", "optimized"):
        Table(
            name,
            metadata,
            Column("id", Integer, primary_key=True),
            Column("rank", Integer, nullable=False),
            Column("name", String, nullable=False),
            Column("body", String),
            *(Column(f"field_{index}", String) for index in range(36)),
        )
    metadata.create_all(engine)
    with engine.begin() as connection:
        data = [
            {"id": i, "rank": i % 9, "name": f"Item {i}", "body": "x" * 2048}
            for i in range(3 * ROWS)
        ]
        for table in metadata.tables.values():
            connection.execute(table.insert(), data)

    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def count_queries(conn, cursor, statement, params, context, many):
        statements.append("count(" in statement.lower())

    password = secrets.token_urlsafe(24)
    admin = Admin(
        auth=PasswordAuth.single_user("tester", password),
        secret_key=secrets.token_urlsafe(48),
        storage=str(folder / "state.db"),
        adapters=[SQLAdapter(engine)],
    )
    admin.configure(
        "optimized",
        options=ModelOptions(show_total=False, deferred_fields=("body",), partial_navigation=True),
    )
    app = FastAPI()
    admin.mount_fastapi(app)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
            form = await client.get("/admin/login")
            csrf = re.search(r'name="__csrf" value="([^"]+)"', form.text)
            assert csrf
            login = await client.post(
                "/admin/login", data={"__csrf": csrf[1], "username": "tester", "password": password}
            )
            assert login.status_code == 303
            print(f"### List performance ({SAMPLES} warm requests, {ROWS} rows, 40 columns)")
            print("| Mode | SQL | Median ms | p95 ms | HTML bytes |")
            print("| --- | ---: | ---: | ---: | ---: |")
            standard = await measure(
                client, "/admin/models/standard/", statements, fragment=False, expected_queries=2
            )
            full = await measure(
                client, "/admin/models/optimized/", statements, fragment=False, expected_queries=1
            )
            partial = await measure(
                client, "/admin/models/optimized/", statements, fragment=True, expected_queries=1
            )
            assert partial < full < standard
            assert standard < 750_000 and full < 500_000 and partial < 410_000
    finally:
        engine.dispose()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
