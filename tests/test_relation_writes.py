"""Bounded selection reads and updates for changed relationships."""

import pytest

from quite_admin import Query, WriteGuard
from quite_admin.concurrency import StaleRecord
from quite_admin.errors import NotFound

from .test_concurrency import fingerprint
from .test_relations import related_backend, relation_to  # noqa: F401


def selection_guard(adapter, parent, relation, keys):
    schema = adapter.describe(relation.target)
    tokens = sorted(schema.record_key(key) for key in keys)
    return WriteGuard(
        fingerprint(parent),
        {relation.name: fingerprint(tokens)},
        tuple(parent),
        fingerprint,
    )


async def test_selected_targets_must_all_exist_and_match_the_revision(related_backend):  # noqa: F811
    adapter, models = related_backend
    source, target = models["parents"], models["children"]
    relation = relation_to(adapter, source, target, "one_to_many")
    parent = await adapter.create(source, {"name": "Before"})
    key = {"id": parent["id"]}
    keys = [{"id": (await adapter.create(target, {"name": f"Child {i}"}))["id"]} for i in range(5)]
    await adapter.save_relations(source, {}, {relation.name: keys[:4]}, key=key)
    guard = selection_guard(adapter, parent, relation, keys[:4])

    async def save(selected):
        return await adapter.save_checked(
            source, key, {"name": "After"}, {relation.name: selected}, guard=guard
        )

    async def current():
        linked = await adapter.related(source, relation.name, key, Query(columns=("id",)))
        return linked.records

    with pytest.raises(NotFound):
        await save([*keys[1:], {"id": 999999}])
    assert (await adapter.get(source, key))["name"] == "Before"
    assert await current() == keys[:4]
    await save(keys[:0:-1])
    assert await current() == keys[1:]
    # Keep the parent revision valid, but change the selected records elsewhere.
    await adapter.update(source, key, {"name": "Before"})
    with pytest.raises(StaleRecord):
        await save(keys)
    assert (await adapter.get(source, key))["name"] == "Before"
    assert await current() == keys[1:]


@pytest.mark.parametrize("related_backend", ["peewee", "tortoise"], indirect=True)
async def test_backrefs_only_save_removed_and_added_members(related_backend, monkeypatch):  # noqa: F811
    adapter, models = related_backend
    source, target = models["parents"], models["children"]
    relation = relation_to(adapter, source, target, "one_to_many")
    key = {"id": (await adapter.create(source, {"name": "Parent"}))["id"]}
    keys = [{"id": (await adapter.create(target, {"name": f"Child {i}"}))["id"]} for i in range(5)]
    await adapter.save_relations(source, {}, {relation.name: keys[:4]}, key=key)
    saved = []
    original = target.save

    def track(instance, *args, **kwargs):
        saved.append({"id": instance.id})
        return original(instance, *args, **kwargs)

    monkeypatch.setattr(target, "save", track)
    await adapter.save_relations(source, {}, {relation.name: keys[1:]}, key=key)
    assert saved == [keys[0], keys[-1]]


@pytest.fixture(params=["reflection", "sqlalchemy"])
async def team_backend(request, tmp_path):
    from sqlalchemy import ForeignKey, Integer, String, create_engine
    from sqlalchemy.orm import DeclarativeBase, mapped_column, relationship, sessionmaker

    from quite_admin.adapters.sql import SQLAdapter
    from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

    from .databases import sqlalchemy_url

    class Base(DeclarativeBase):
        pass

    class Team(Base):
        __tablename__ = "teams"
        id = mapped_column(Integer, primary_key=True)
        name = mapped_column(String(50), nullable=False)
        members = relationship("Member")

    class Member(Base):
        __tablename__ = "members"
        id = mapped_column(Integer, primary_key=True)
        team_id = mapped_column(ForeignKey("teams.id"))
        notes = mapped_column(String(50), deferred=True)

    engine = create_engine(sqlalchemy_url(f"sqlite:///{tmp_path}/selection.db"))
    Base.metadata.create_all(engine)
    parent = {"id": 1, "name": "Before"}
    keys = [{"id": i} for i in range(1, 504)]
    try:
        with engine.begin() as connection:
            connection.execute(Team.__table__.insert(), parent)
            connection.execute(Member.__table__.insert(), [key | {"team_id": 1} for key in keys])
        if request.param == "sqlalchemy":
            source, target = Team, Member
            adapter = SQLAlchemyAdapter(sessionmaker(engine), base=Base)
        else:
            adapter = SQLAdapter(engine, include_tables=["teams", "members"])
            tables = {table.name: table for table in await adapter.discover()}
            source, target = tables["teams"], tables["members"]
        relation = relation_to(adapter, source, target, "one_to_many")
        yield engine, adapter, source, relation, parent, keys
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


async def test_large_checked_selection_locks_in_batches_and_skips_unchanged_rows(team_backend):
    from sqlalchemy import event

    engine, adapter, source, relation, parent, keys = team_backend
    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, many):
        sql = " ".join(statement.lower().split())
        if "members" in sql:
            statements.append(sql)

    await adapter.save_checked(
        source,
        {"id": 1},
        {"name": "After"},
        {relation.name: keys[::-1]},
        guard=selection_guard(adapter, parent, relation, keys),
    )
    assert not any(sql.startswith("update members") for sql in statements)
    assert len(statements) <= 6
    batches = [sql for sql in statements if " in (" in sql]
    assert len(batches) >= 2
    if engine.dialect.name != "sqlite":
        assert all("for update" in sql for sql in batches)
    assert (await adapter.related(source, relation.name, {"id": 1}, Query())).total == len(keys)


async def test_batch_does_not_bypass_a_custom_target_reader(team_backend, monkeypatch):
    from sqlalchemy.orm import Session, sessionmaker

    from quite_admin.adapters.sql import SQLAdapter

    engine, adapter, source, relation, parent, keys = team_backend
    if isinstance(adapter, SQLAdapter):

        def restrict(table, key):
            condition = SQLAdapter._where(table, key)
            return condition & (table.c.id != 1) if table is relation.target else condition

        monkeypatch.setattr(adapter, "_where", restrict)
    else:

        class RestrictedSession(Session):
            def get(self, entity, ident, **kwargs):
                if entity is relation.target and ident == keys[0]:
                    return None
                return super().get(entity, ident, **kwargs)

        adapter.session_factory = sessionmaker(engine, class_=RestrictedSession)

    key = {"id": 1}
    with pytest.raises(NotFound):
        await adapter.save_relations(source, {"name": "After"}, {relation.name: keys[:2]}, key=key)
    assert await adapter.get(source, key) == parent


async def test_selected_keys_respect_database_collation_and_missing_rows(tmp_path):
    from sqlalchemy import create_engine

    from quite_admin.adapters.sql import SQLAdapter

    engine = create_engine(f"sqlite:///{tmp_path}/collation.db")
    try:
        with engine.begin() as connection:
            for statement in (
                "PRAGMA foreign_keys=ON",
                "CREATE TABLE teams(id INTEGER PRIMARY KEY, name TEXT)",
                "CREATE TABLE members(code TEXT PRIMARY KEY COLLATE NOCASE,"
                " team_id INTEGER REFERENCES teams(id))",
                "INSERT INTO teams VALUES (1, 'Before')",
                "INSERT INTO members VALUES ('First', 1), ('Second', NULL)",
            ):
                connection.exec_driver_sql(statement)
        adapter = SQLAdapter(engine)
        tables = {table.name: table for table in await adapter.discover()}
        source, target = tables["teams"], tables["members"]
        name = relation_to(adapter, source, target, "one_to_many").name
        key = {"id": 1}
        selected = [{"code": "FIRST"}, {"code": "second"}]
        await adapter.save_relations(source, {}, {name: selected}, key=key)
        assert (await adapter.related(source, name, key, Query())).total == 2
        with pytest.raises(NotFound):
            await adapter.save_relations(
                source, {"name": "After"}, {name: [*selected, {"code": "missing"}]}, key=key
            )
        assert (await adapter.get(source, key))["name"] == "Before"
        assert (await adapter.related(source, name, key, Query())).total == 2
    finally:
        engine.dispose()
