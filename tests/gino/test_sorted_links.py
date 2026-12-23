"""Sorted cursor navigation over projected GINO rows on PostgreSQL."""

import re
from datetime import UTC, datetime, timedelta
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID

import pytest
from fastapi import FastAPI
from gino.dialects.asyncpg import DBAPICursor
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from quite_admin import Admin, ModelOptions
from quite_admin.adapters.gino import GinoAdapter
from tests.helpers import login


def check_page_query(sql, args, filtered):
    assert "count(" not in sql and " offset " not in sql
    assert "internal" not in sql
    outer, nested = sql.split(" join (select ", 1)
    assert "links.url" in outer and "links.url" not in nested
    projection = nested.split(" from ", 1)[0]
    assert set(re.findall(r"links\.(\w+)", projection)) == {"id", "created_at"}
    # Read the LIMIT bind sent to asyncpg, independent of parameter order or aliases.
    limit = re.search(r" limit (\$\d+|\d+)\s*\)", nested)
    assert limit is not None
    value = limit[1]
    assert (args[int(value[1:]) - 1] if value.startswith("$") else int(value)) == 26
    inner, final = nested[: limit.start()], nested[limit.end() :]
    assert ("links.user_id" in inner) == filtered
    if filtered:
        assert "links.user_id = (select " in inner and " from users " in inner
    assert " order by " in inner and " order by " in final


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_sorted_link_pages_keep_uuid_ties_and_load_text_after_limit(
    db, auth, framework, monkeypatch
):
    class User(db.Model):
        __tablename__ = "users"
        id = db.Column(PGUUID(as_uuid=False), primary_key=True)

    class Link(db.Model):
        __tablename__ = "links"
        id = db.Column(PGUUID(as_uuid=False), primary_key=True)
        user_id = db.Column(PGUUID(as_uuid=False), db.ForeignKey("users.id"), nullable=False)
        created_at = db.Column(db.DateTime(timezone=True), nullable=False)
        url = db.Column(db.Text, nullable=False)
        internal = db.Column(db.Text, nullable=False)

    await db.gino.create_all()
    owner, other = UUID(int=101), UUID(int=102)
    await db.status(User.__table__.insert().values([{"id": owner}, {"id": other}]))
    # Equal timestamps straddle both page boundaries, even after filtering by user.
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [
        {
            "id": UUID(int=i),
            "user_id": owner if i % 6 else other,
            "created_at": start + timedelta(minutes=i % 5),
            "url": f"/items/{i}/" + "x" * 4096,
            "internal": "Excluded column",
        }
        for i in range(72, 0, -1)
    ]
    await db.status(Link.__table__.insert().values(rows))
    adapter = GinoAdapter(db, models=[User, Link])
    admin = Admin(
        auth=auth,
        secret_key="s" * 48,
        adapters=[adapter],
        secure_cookies=False,
        history_enabled=False,
    )
    admin.register(
        Link,
        options=ModelOptions(
            pagination="cursor", list_fields=("id", "created_at", "url"), exclude=("internal",)
        ),
    )
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(host)
    queries = []
    execute = DBAPICursor.async_execute

    async def capture(cursor, query, deadline, args, *rest, **kwargs):
        sql = " ".join(query.lower().split())
        if sql.startswith("select ") and re.search(r"\bfrom links\b", sql):
            queries.append((sql, args))
        return await execute(cursor, query, deadline, args, *rest, **kwargs)

    monkeypatch.setattr(DBAPICursor, "async_execute", capture)
    owner_key = adapter.describe(User).record_key({"id": owner})
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        for filtered in (False, True):
            matching = [row for row in rows if not filtered or row["user_id"] == owner]
            matching.sort(key=lambda row: row["id"])
            for direction in ("asc", "desc"):
                ordered = sorted(
                    matching, key=lambda row: row["created_at"], reverse=direction == "desc"
                )
                params = {"sort": "created_at", "direction": direction, "limit": "25"}
                if filtered:
                    params["r.to_users_by_user_id"] = owner_key
                url = "/admin/models/links/?" + urlencode(params)
                for step, index in enumerate((0, 1, 2, 1, 0)):
                    query = parse_qs(urlsplit(url).query)
                    assert all(query.get(name) == [value] for name, value in params.items())
                    queries.clear()
                    page = await client.get(url)
                    assert page.status_code == 200
                    assert len(queries) == 1
                    check_page_query(*queries[0], filtered)
                    assert "Excluded column" not in page.text
                    ids = re.findall(r'class="record-id">([^<]+)</span>', page.text)
                    expected = ordered[index * 25 : (index + 1) * 25]
                    assert ids == [str(row["id"]) for row in expected]
                    previous = re.search(r'href="([^"]+)">← Previous', page.text)
                    following = re.search(r'href="([^"]+)">Next', page.text)
                    assert bool(previous) == (index > 0)
                    assert bool(following) == (index < 2)
                    if step < 4:
                        url = unescape((following if step < 2 else previous)[1])
