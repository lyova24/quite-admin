"""PostgreSQL locking and update counts for native GINO relationship saves."""

from uuid import UUID

from gino.dialects.asyncpg import DBAPICursor
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from quite_admin import Query
from quite_admin.adapters.gino import GinoAdapter
from tests.test_relation_writes import (
    selection_guard,
    test_selected_targets_must_all_exist_and_match_the_revision,  # noqa: F401
)
from tests.test_relations import relation_to


async def test_uuid_selection_locks_in_batches_and_only_updates_changed_members(db, monkeypatch):
    class Team(db.Model):
        __tablename__ = "teams"
        id = db.Column(db.Integer, primary_key=True)
        name = db.Column(db.String(50), nullable=False)

    class Member(db.Model):
        __tablename__ = "members"
        id = db.Column("member_uuid", PGUUID(as_uuid=False), primary_key=True)
        team_id = db.Column(db.Integer, db.ForeignKey("teams.id"))

    await db.gino.create_all()
    adapter = GinoAdapter(db, models=[Team, Member])
    relation = relation_to(adapter, Team, Member, "one_to_many")
    parent = await adapter.create(Team, {"name": "Before"})
    key = {"id": parent["id"]}
    keys = [{"id": UUID(int=i)} for i in range(1, 504)]
    rows = [{"member_uuid": item["id"], "team_id": key["id"]} for item in keys]
    await db.status(Member.__table__.insert().values(rows))
    statements = []
    execute = DBAPICursor.async_execute

    async def capture(cursor, query, *args, **kwargs):
        sql = " ".join(query.lower().split())
        if "members" in sql:
            statements.append(sql)
        return await execute(cursor, query, *args, **kwargs)

    monkeypatch.setattr(DBAPICursor, "async_execute", capture)
    await adapter.save_checked(
        Team,
        key,
        {"name": "After"},
        {relation.name: keys[::-1]},
        guard=selection_guard(adapter, parent, relation, keys),
    )
    assert len(statements) <= 5
    assert not any(sql.startswith("update members") for sql in statements)
    batches = [sql for sql in statements if "member_uuid in (" in sql]
    assert len(batches) == 2 and all("for update" in sql for sql in batches)
    statements.clear()
    await adapter.save_relations(Team, {}, {relation.name: keys[1:]}, key=key)
    assert sum(sql.startswith("update members") for sql in statements) == 1
    assert (await adapter.related(Team, relation.name, key, Query())).total == len(keys) - 1
