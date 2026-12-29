# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#     "quite-admin[fastapi,sqlalchemy]==0.11.6",
#     "sqladmin==0.34.0",
#     "starlette-admin==1.0.5",
#     "fastapi==0.162.0",
#     "starlette==1.10.0",
#     "sqlalchemy==2.0.55",
#     "uvicorn==0.54.0",
#     "playwright==1.64.1",
# ]
# ///
"""Compare cold list loads on loopback. Requires uv and ~500 MB of temporary space.

uvx --from playwright==1.64.1 playwright install chromium --only-shell
uv run --script benchmark.py > results.json
"""

import asyncio
import json
import platform
import re
import secrets
import socket
import sqlite3
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import sqladmin
import uvicorn
from fastapi import FastAPI, Request, Response
from playwright.async_api import async_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from starlette_admin.contrib import sqla

from quite_admin import Admin, PasswordAuth
from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

RECORDS = 10_000_000
SIZES = (25, 100)
WARMUPS = 2
RUNS = 30
PAGES = {
    "quite-admin": "/quite/models/product/?sort=id&limit=",
    "sqladmin": "/sql/product/list?pageSize=",
    "starlette-admin": "/star/product/list?page_size=",
}


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "product"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    sku: Mapped[str]
    stock: Mapped[int]
    price: Mapped[int]


class ProductAdmin(sqladmin.ModelView, model=Product):
    column_list = [Product.id, Product.name, Product.sku, Product.stock, Product.price]
    page_size_options = [25, 100]


def fixture(engine, folder, password):
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        # Generate the fixture inside SQLite without holding millions of Python objects.
        conn.exec_driver_sql(
            """WITH RECURSIVE seq(i) AS (
                SELECT 1 UNION ALL SELECT i + 1 FROM seq WHERE i < ?
            )
            INSERT INTO product (id, name, sku, stock, price)
            SELECT i, 'Item ' || i, printf('SKU%08d', i), i % 100, i + 100 FROM seq""",
            (RECORDS,),
        )
        assert conn.exec_driver_sql("SELECT count(*) FROM product").scalar_one() == RECORDS
    app = FastAPI()
    sessions = sessionmaker(engine)

    @app.middleware("http")
    async def read_only(request: Request, call_next):
        if request.method != "GET" and not (
            request.method == "POST" and request.url.path == "/quite/login"
        ):
            return Response(status_code=405)
        return await call_next(request)

    quite = Admin(
        adapters=[SQLAlchemyAdapter(sessions, base=Base)],
        auth=PasswordAuth.single_user("tester", password),
        secret_key=secrets.token_urlsafe(48),
        storage=str(folder / "state.db"),
        secure_cookies=False,  # Local, ephemeral HTTP only.
        check_for_updates=False,
    )
    quite.mount_fastapi(app, path="/quite")
    sqladmin.Admin(app, engine, base_url="/sql").add_view(ProductAdmin)
    star = sqla.Admin(
        sessions, base_url="/star", route_name="star", secret_key=secrets.token_urlsafe(48)
    )
    star.add_view(sqla.ModelView(Product))
    star.mount_to(app)
    return app


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if task.done():
                    raise RuntimeError("Server startup failed")
                await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await task


async def login(playwright, origin, password):
    client = await playwright.request.new_context(base_url=origin)
    try:
        form = await client.get("/quite/login")
        csrf = re.search(r'name="__csrf" value="([^"]+)"', await form.text())
        assert csrf
        response = await client.post(
            "/quite/login",
            form={"__csrf": csrf[1], "username": "tester", "password": password},
            max_redirects=0,
        )
        assert response.status == 303
        return await client.storage_state()
    finally:
        await client.dispose()


async def measure(browser, origin, state, package, size):
    context = await browser.new_context(
        storage_state=state if package == "quite-admin" else None,
        viewport={"width": 1440, "height": 900},
        locale="en-US",
    )
    try:
        page = await context.new_page()
        # Exclude third-party fonts and services from all three runs.
        await page.route(re.compile(r"^https?://(?!127\.0\.0\.1:)"), lambda route: route.abort())
        errors = []
        page.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)
        page.on(
            "requestfailed",
            lambda r: errors.append("request failed") if r.url.startswith(origin) else None,
        )
        await page.add_init_script("""
            addEventListener('load', () => {
                window.loadedRows = [...document.querySelectorAll('tbody tr')]
                    .filter(row => row.getBoundingClientRect().height > 0)
                    .map(row => row.innerText.match(/SKU[0-9]{8}/)?.[0]).filter(Boolean);
            }, {once: true});
        """)
        response = await page.goto(origin + PAGES[package] + str(size))
        assert response.status == 200 and not response.request.redirected_from
        rows = await page.evaluate("window.loadedRows")
        assert rows == [f"SKU{i:08}" for i in range(1, size + 1)], (package, size, len(rows))
        await page.wait_for_load_state("networkidle")
        assert not errors, (package, errors)
        return await page.evaluate("""() => {
            const nav = performance.getEntriesByType('navigation')[0];
            const assets = performance.getEntriesByType('resource')
                .filter(entry => new URL(entry.name).origin === location.origin);
            const bytes = [nav, ...assets].reduce((n, entry) => n + entry.decodedBodySize, 0);
            return [Number(nav.loadEventStart.toFixed(1)), bytes, assets.length + 1];
        }""")
    finally:
        await context.close()


async def compare(app, password):
    async with serve(app) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        state = await login(playwright, origin, password)
        results = {str(n): {key: [] for key in PAGES} for n in SIZES}
        cases = [(n, key) for n in SIZES for key in PAGES]
        for index in range(WARMUPS + RUNS):
            for size, package in cases:
                sample = await measure(browser, origin, state, package, size)
                if index == WARMUPS:
                    print(package, size, sample, file=sys.stderr)
                if index >= WARMUPS:
                    results[str(size)][package].append(sample)
            cases.append(cases.pop(0))
            print(f"Round {index + 1}/{WARMUPS + RUNS}", file=sys.stderr)
        await browser.close()
        return {
            "date": datetime.now(UTC).date().isoformat(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "chromium": browser.version,
            "sqlite": sqlite3.sqlite_version,
            "versions": {
                name: version(name)
                for name in (*PAGES, "fastapi", "sqlalchemy", "starlette", "uvicorn", "playwright")
            },
            "records": RECORDS,
            "warmups": WARMUPS,
            "samples": RUNS,
            "columns": ["loadEventStartMs", "decodedBodyBytes", "requests"],
            "results": results,
        }


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        path = Path(directory)
        engine = create_engine(f"sqlite:///{path}/catalog.db")
        password = secrets.token_urlsafe(24)
        try:
            print(json.dumps(asyncio.run(compare(fixture(engine, path, password), password))))
        finally:
            engine.dispose()
