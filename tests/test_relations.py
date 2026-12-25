import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import Admin, Filter, ModelOptions, Query, RelationAdapter
from quite_admin.errors import Conflict

from .helpers import BACKENDS, csrf, login, revision


@pytest.fixture(params=BACKENDS)
async def related_backend(request, tmp_path):
    from types import ModuleType

    import peewee as pw
    from sqlalchemy import Column, ForeignKey, Integer, String, Table, create_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.orm import DeclarativeBase, mapped_column, relationship, sessionmaker
    from tortoise import Tortoise, fields
    from tortoise.models import Model

    from quite_admin.adapters.peewee import PeeweeAdapter
    from quite_admin.adapters.sql import SQLAdapter
    from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter
    from quite_admin.adapters.tortoise import TortoiseAdapter

    from .databases import drop_tortoise_tables, peewee_database, sqlalchemy_url, tortoise_url

    mode = request.param
    if mode.startswith("sql"):

        class Base(DeclarativeBase):
            pass

        junction = Table(
            "parent_tags",
            Base.metadata,
            Column("parent_id", ForeignKey("parents.id"), primary_key=True),
            Column("tag_id", ForeignKey("tags.id"), primary_key=True),
        )

        class Parent(Base):
            __tablename__ = "parents"
            id = mapped_column(Integer, primary_key=True)
            name = mapped_column(String(100))
            children = relationship("Child", back_populates="parent")
            profile = relationship("Profile", uselist=False)
            strict_children = relationship("StrictChild", back_populates="parent")
            tags = relationship("Tag", secondary=junction)

        class Child(Base):
            __tablename__ = "children"
            id = mapped_column(Integer, primary_key=True)
            name = mapped_column(String(100))
            parent_id = mapped_column(ForeignKey("parents.id"), nullable=True)
            parent = relationship(Parent, back_populates="children")

        class Profile(Base):
            __tablename__ = "profiles"
            id = mapped_column(Integer, primary_key=True)
            name = mapped_column(String(100))
            parent_id = mapped_column(
                ForeignKey("parents.id"), nullable=True, unique=True, index=True
            )

        class StrictChild(Base):
            __tablename__ = "strict_children"
            id = mapped_column(Integer, primary_key=True)
            name = mapped_column(String(100))
            parent_id = mapped_column(ForeignKey("parents.id"), nullable=False)
            parent = relationship(Parent, back_populates="strict_children")

        class Tag(Base):
            __tablename__ = "tags"
            id = mapped_column(Integer, primary_key=True)
            name = mapped_column(String(100))

        if mode.endswith("async"):
            engine = create_async_engine(
                sqlalchemy_url(f"sqlite+aiosqlite:///{tmp_path}/relations.db", asynchronous=True)
            )
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine)
        else:
            engine = create_engine(sqlalchemy_url(f"sqlite:///{tmp_path}/relations.db"))
            Base.metadata.create_all(engine)
            factory = sessionmaker(engine)
        if mode in {"sql", "sql_async"}:
            adapter = SQLAdapter(engine)
            models = {adapter.describe(table).name: table for table in await adapter.discover()}
        else:
            adapter = SQLAlchemyAdapter(factory, base=Base)
            models = {model.__tablename__: model for model in adapter.discover()}
        yield adapter, models
        if mode.endswith("async"):
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.drop_all)
            await engine.dispose()
        else:
            Base.metadata.drop_all(engine)
            engine.dispose()
    elif mode == "peewee":
        db = peewee_database(
            pw.SqliteDatabase(str(tmp_path / "relations.db"), pragmas={"foreign_keys": 1})
        )

        class Base(pw.Model):
            class Meta:
                database = db

        class Tag(Base):
            name = pw.CharField()

            class Meta:
                table_name = "tags"

        class Parent(Base):
            name = pw.CharField()
            tags = pw.ManyToManyField(Tag, backref="parents")

            class Meta:
                table_name = "parents"

        class Child(Base):
            name = pw.CharField()
            parent = pw.ForeignKeyField(Parent, null=True, backref="children")

            class Meta:
                table_name = "children"

        class Profile(Base):
            name = pw.CharField()
            parent = pw.ForeignKeyField(Parent, null=True, unique=True, backref="profile")

            class Meta:
                table_name = "profiles"

        class StrictChild(Base):
            name = pw.CharField()
            parent = pw.ForeignKeyField(Parent, backref="strict_children")

            class Meta:
                table_name = "strict_children"

        all_models = [Parent, Child, Tag, Profile, StrictChild, Parent.tags.get_through_model()]
        db.create_tables(all_models)
        db.close()
        yield PeeweeAdapter(models=all_models), {m._meta.table_name: m for m in all_models}
        with db.connection_context():
            db.drop_tables(all_models)
    else:

        class Parent(Model):
            name = fields.CharField(max_length=100)
            tags = fields.ManyToManyField("models.Tag", related_name="parents")

            class Meta:
                table = "parents"

        class Tag(Model):
            name = fields.CharField(max_length=100)

            class Meta:
                table = "tags"

        class Child(Model):
            name = fields.CharField(max_length=100)
            parent = fields.ForeignKeyField("models.Parent", null=True, related_name="children")

            class Meta:
                table = "children"

        class Profile(Model):
            name = fields.CharField(max_length=100)
            parent = fields.OneToOneField("models.Parent", null=True, related_name="profile")

            class Meta:
                table = "profiles"

        class StrictChild(Model):
            name = fields.CharField(max_length=100)
            parent = fields.ForeignKeyField("models.Parent", related_name="strict_children")

            class Meta:
                table = "strict_children"

        module = ModuleType("related_models")
        module.__models__ = [Parent, Child, Tag, Profile, StrictChild]
        await Tortoise.init(db_url=tortoise_url(), modules={"models": [module]})
        await Tortoise.generate_schemas()
        try:
            yield TortoiseAdapter(), {m._meta.db_table: m for m in module.__models__}
        finally:
            await Tortoise.close_connections()
            drop_tortoise_tables(module.__models__)


def key(adapter, model, row):
    schema = adapter.describe(model)
    return schema.parse_key(schema.record_key(row))


def relation_to(adapter, source, target, kind):
    return next(r for r in adapter.relations(source) if r.target is target and r.kind == kind)


@pytest.mark.parametrize("index_kind", ["unique", "composite", "nonunique", "partial"])
def test_reflected_relationship_cardinality_respects_index_scope(index_kind):
    from sqlalchemy import (
        Column,
        ForeignKey,
        Index,
        Integer,
        MetaData,
        String,
        Table,
        create_engine,
    )

    from quite_admin.adapters.sql import SQLAdapter

    metadata = MetaData()
    parent = Table("parents", metadata, Column("id", Integer, primary_key=True))
    child = Table(
        "children",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_id", ForeignKey("parents.id")),
        Column("name", String),
    )
    Index(
        "child_parent",
        child.c.parent_id,
        *([child.c.name] if index_kind == "composite" else []),
        unique=index_kind != "nonunique",
        **({"sqlite_where": child.c.name == "selected"} if index_kind == "partial" else {}),
    )
    adapter = SQLAdapter(create_engine("sqlite://"))
    expected = "one_to_one" if index_kind == "unique" else "one_to_many"
    relation_to(adapter, parent, child, expected)
    relation_to(adapter, child, parent, "one_to_one" if expected == "one_to_one" else "many_to_one")


async def seed(adapter, models):
    parent = await adapter.create(models["parents"], {"name": "Before"})
    child = await adapter.create(models["children"], {"name": "A child"})
    profile = await adapter.create(models["profiles"], {"name": "A profile"})
    tags = [await adapter.create(models["tags"], {"name": name}) for name in ("Red", "Blue")]
    return parent, child, profile, tags


async def test_relationship_contract_and_atomic_rollback(related_backend):
    adapter, models = related_backend
    assert isinstance(adapter, RelationAdapter)
    parent, child, profile, tags = await seed(adapter, models)
    model = models["parents"]
    parent_key = key(adapter, model, parent)
    children = relation_to(adapter, model, models["children"], "one_to_many")
    tag_relation = relation_to(adapter, model, models["tags"], "many_to_many")
    profile_relation = relation_to(adapter, model, models["profiles"], "one_to_one")
    saved = await adapter.save_relations(
        model,
        {"name": "After"},
        {
            children.name: [key(adapter, models["children"], child)],
            tag_relation.name: [key(adapter, models["tags"], tag) for tag in tags],
            profile_relation.name: [key(adapter, models["profiles"], profile)],
        },
        key=parent_key,
    )
    assert saved["name"] == "After"
    for relation, count in ((children, 1), (tag_relation, 2), (profile_relation, 1)):
        assert (await adapter.related(model, relation.name, parent_key, Query())).total == count
    replacement = await adapter.create(models["profiles"], {"name": "Replacement"})
    for row in (replacement, profile):
        await adapter.save_relations(
            model,
            {},
            {profile_relation.name: [key(adapter, models["profiles"], row)]},
            key=parent_key,
        )
    required_field = next(
        f for f in adapter.describe(models["strict_children"]).fields if f.foreign_key
    )
    strict = await adapter.create(
        models["strict_children"], {"name": "Required", required_field.name: parent["id"]}
    )
    required = relation_to(adapter, model, models["strict_children"], "one_to_many")
    with pytest.raises(Conflict):
        await adapter.save_relations(
            model, {"name": "MUST ROLL BACK"}, {required.name: []}, key=parent_key
        )
    assert (await adapter.get(model, parent_key))["name"] == "After"
    assert await adapter.get(
        models["strict_children"], key(adapter, models["strict_children"], strict)
    )
    await adapter.save_relations(
        model,
        {},
        {children.name: [], tag_relation.name: [], profile_relation.name: []},
        key=parent_key,
    )
    for relation in (children, tag_relation, profile_relation):
        assert (await adapter.related(model, relation.name, parent_key, Query())).total == 0
    assert await adapter.get(models["children"], key(adapter, models["children"], child))
    assert await adapter.get(models["tags"], key(adapter, models["tags"], tags[0]))


async def test_required_forward_relation_can_be_reassigned_but_not_cleared(related_backend):
    adapter, models = related_backend
    parent_model, child_model = models["parents"], models["strict_children"]
    first = await adapter.create(parent_model, {"name": "Original parent"})
    second = await adapter.create(parent_model, {"name": "Replacement parent"})
    foreign = next(field for field in adapter.describe(child_model).fields if field.foreign_key)
    child = await adapter.create(child_model, {"name": "Required child", foreign.name: first["id"]})
    child_key = key(adapter, child_model, child)
    relation = relation_to(adapter, child_model, parent_model, "many_to_one")
    assert not relation.can_detach
    saved = await adapter.save_relations(
        child_model,
        {"name": "Moved child"},
        {relation.name: [key(adapter, parent_model, second)]},
        key=child_key,
    )
    assert saved[foreign.name] == second["id"] and saved["name"] == "Moved child"
    with pytest.raises(Conflict):
        await adapter.save_relations(
            child_model, {"name": "Must roll back"}, {relation.name: []}, key=child_key
        )
    saved = await adapter.get(child_model, child_key)
    assert saved[foreign.name] == second["id"] and saved["name"] == "Moved child"


async def test_create_with_forward_and_collection_relationships(related_backend):
    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    parent_model = models["parents"]
    tags_relation = relation_to(adapter, parent_model, models["tags"], "many_to_many")
    created = await adapter.save_relations(
        parent_model,
        {"name": "New with tags"},
        {tags_relation.name: [key(adapter, models["tags"], tags[0])]},
    )
    parent_key = key(adapter, parent_model, created)
    assert (await adapter.related(parent_model, tags_relation.name, parent_key, Query())).total == 1
    child_model = models["children"]
    forward = relation_to(adapter, child_model, parent_model, "many_to_one")
    new_child = await adapter.save_relations(
        child_model, {"name": "New child"}, {forward.name: [parent_key]}
    )
    related = await adapter.related(
        child_model, forward.name, key(adapter, child_model, new_child), Query()
    )
    assert related.records[0]["id"] == created["id"]


async def test_related_queries_share_filter_sort_and_projection_contract(related_backend):
    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    model = models["parents"]
    relation = relation_to(adapter, model, models["tags"], "many_to_many")
    parent_key = key(adapter, model, parent)
    await adapter.save_relations(
        model,
        {},
        {relation.name: [key(adapter, models["tags"], tag) for tag in tags]},
        key=parent_key,
    )
    result = await adapter.related(
        model, relation.name, parent_key, Query(order_by="name", columns=("name",), limit=1)
    )
    assert result.total == 2
    assert result.records == [{"name": "Blue"}]
    result = await adapter.related(
        model,
        relation.name,
        parent_key,
        Query(filters=(Filter("name", "eq", "Red"),), columns=("name",)),
    )
    assert result.total == 1
    assert result.records == [{"name": "Red"}]


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_inline_relationship_fields_share_the_record_save(auth, related_backend, framework):
    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    model = models["parents"]
    children = relation_to(adapter, model, models["children"], "one_to_many")
    tag_relation = relation_to(adapter, model, models["tags"], "many_to_many")
    admin = Admin(auth=auth, secret_key="s" * 32, secure_cookies=False, adapters=[adapter])
    host = FastAPI() if framework == "fastapi" else Litestar()
    if framework == "fastapi":
        admin.mount_fastapi(host)
    else:
        admin.mount_litestar(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        token = adapter.describe(model).record_key(parent)
        path = f"/admin/models/parents/{token}"
        form = await client.get(path)
        assert form.status_code == 200, form.text
        assert f'name="__relation__{tag_relation.name}"' in form.text
        assert "Red" in form.text and "A child" in form.text
        response = await client.post(
            path,
            data={
                "__csrf": csrf(form),
                "__revision": revision(form),
                "name": "Changed together",
                "__relation_present__" + children.name: "true",
                "__relation__" + children.name: adapter.describe(models["children"]).record_key(
                    child
                ),
                "__relation_present__" + tag_relation.name: "true",
                "__relation__" + tag_relation.name: [
                    adapter.describe(models["tags"]).record_key(tag) for tag in tags
                ],
            },
        )
        assert response.status_code == 303, response.text
        assert (await adapter.get(model, key(adapter, model, parent)))["name"] == "Changed together"
        history = (await admin.storage.activities(collection="parents", action="edit")).events[0]
        assert history.details is not None
        change = next(item for item in history.details.changes if item.name == tag_relation.name)
        assert change.kind == "relation" and change.target_collection == "tags"
        assert change.after == "\n".join(sorted(str(tag["id"]) for tag in tags))
        assert (
            await adapter.related(model, tag_relation.name, key(adapter, model, parent), Query())
        ).total == 2
        child_model = models["children"]
        forward = relation_to(adapter, child_model, model, "many_to_one")
        create_form = await client.get("/admin/models/children/new")
        assert f'name="__relation__{forward.name}"' in create_form.text
        assert f'name="{forward.source_fields[0]}"' not in create_form.text
        created_child = await client.post(
            "/admin/models/children/new",
            data={
                "__csrf": csrf(create_form),
                "name": "Created through the same form",
                "__relation_present__" + forward.name: "true",
                "__relation__" + forward.name: token,
            },
        )
        assert created_child.status_code == 303, created_child.text
        admin.configure("parents", options=ModelOptions(readonly_relations=(tag_relation.name,)))
        rejected = await client.post(
            path,
            data={
                "__csrf": csrf(form),
                "name": "Forbidden mutation",
                "__relation_present__" + tag_relation.name: "true",
            },
        )
        assert rejected.status_code == 422
        assert (await adapter.get(model, key(adapter, model, parent)))["name"] == "Changed together"


@pytest.mark.parametrize(
    "kind,target_name",
    [("one_to_many", "children"), ("one_to_one", "profiles"), ("many_to_many", "tags")],
)
async def test_checked_relationship_changes_are_atomic(related_backend, kind, target_name):
    from quite_admin import WriteGuard
    from quite_admin.concurrency import StaleRecord
    from tests.test_concurrency import fingerprint

    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    model, target = models["parents"], models[target_name]
    relation = relation_to(adapter, model, target, kind)
    parent_key = key(adapter, model, parent)
    fields = tuple(f.name for f in adapter.describe(model).fields if f.kind != "unsupported")
    guard = WriteGuard(
        fingerprint({name: parent[name] for name in fields}),
        {relation.name: fingerprint([])},
        fields,
        fingerprint,
    )
    selected = {"children": child, "profiles": profile, "tags": tags[0]}[target_name]
    await adapter.save_relations(
        model, {}, {relation.name: [key(adapter, target, selected)]}, key=parent_key
    )
    with pytest.raises(StaleRecord):
        await adapter.save_checked(
            model, parent_key, {"name": "Must roll back"}, {relation.name: []}, guard=guard
        )
    assert (await adapter.get(model, parent_key))["name"] == parent["name"]
    assert (await adapter.related(model, relation.name, parent_key, Query())).total == 1
    current = await adapter.get(model, parent_key)
    guard = WriteGuard(
        fingerprint({name: current[name] for name in fields}),
        {relation.name: fingerprint([adapter.describe(target).record_key(selected)])},
        fields,
        fingerprint,
    )
    saved = await adapter.save_checked(
        model, parent_key, {"name": "Accepted"}, {relation.name: []}, guard=guard
    )
    assert saved["name"] == "Accepted"
    assert (await adapter.related(model, relation.name, parent_key, Query())).total == 0


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_searchable_picker_pagination_and_permissions(auth, related_backend, framework):
    import base64
    import hashlib
    from pathlib import Path

    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    model, target = models["parents"], models["tags"]
    relation = relation_to(adapter, model, target, "many_to_many")
    for i in range(30):
        await adapter.create(target, {"name": f"Option {i:03}"})
    last = await adapter.create(target, {"name": "Outside first page <safe>"})
    last_token = adapter.describe(target).record_key(last)
    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    host = FastAPI() if framework == "fastapi" else Litestar()
    if framework == "fastapi":
        admin.mount_fastapi(host, path="/tools/admin")
    else:
        admin.mount_litestar(host, path="/tools/admin")
    base = "/tools/admin"
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        url = f"{base}/models/parents/relationships/{relation.name}/options"
        assert (await client.get(url)).status_code == 303
        await login(client, base)
        first = await client.get(url)
        assert first.status_code == 200
        assert len(first.json()["items"]) == 25
        assert first.json()["total"] == 33 and first.json()["has_next"]
        second = await client.get(url, params={"page": 2})
        assert len(second.json()["items"]) == 8
        assert not second.json()["has_next"]
        assert not set(i["key"] for i in first.json()["items"]) & set(
            i["key"] for i in second.json()["items"]
        )
        found = await client.get(url, params={"q": "Outside"})
        assert found.json()["items"] == [
            {
                "key": last_token,
                "label": last["name"],
                "identity": str(last["id"]),
                "description": last["name"],
            }
        ]
        assert set(found.json()["items"][0]) == {"key", "label", "identity", "description"}
        assert (await client.get(url, params={"page": "bad"})).status_code == 400
        assert (await client.get(url, params={"q": "a" * 501})).status_code == 400
        token = adapter.describe(model).record_key(parent)
        path = f"{base}/models/parents/{token}"
        form = await client.get(path)
        assert 'data-endpoint="/tools/admin/' in form.text
        asset = Path(__file__).parents[1] / "src/quite_admin/static/relations.js"
        digest = "sha256-" + base64.b64encode(hashlib.sha256(asset.read_bytes()).digest()).decode()
        assert f'integrity="{digest}"' in form.text
        policy = form.headers["content-security-policy"]
        assert f"script-src '{digest}'" in policy
        assert "unsafe-inline" not in policy and "unsafe-eval" not in policy
        overview = await client.get(base + "/")
        navigation = Path(__file__).parents[1] / "src/quite_admin/static/navigation.js"
        navigation_digest = (
            "sha256-" + base64.b64encode(hashlib.sha256(navigation.read_bytes()).digest()).decode()
        )
        assert navigation_digest in overview.headers["content-security-policy"]
        assert digest not in overview.headers["content-security-policy"]
        bad = await client.post(
            path,
            data={
                "__csrf": csrf(form),
                "__revision": revision(form),
                "name": "Unsaved",
                "__relation_present__" + relation.name: "true",
                "__relation__" + relation.name: last_token,
                "unknown_field": "invalid",
            },
        )
        assert bad.status_code == 422
        assert f'value="{last_token}" selected' in bad.text
        assert "Outside first page &lt;safe&gt;" in bad.text
        admin.configure("tags", options=ModelOptions(exclude=("name",)))
        hidden = await client.get(url, params={"q": "Outside"})
        assert hidden.json()["total"] == 33  # Hidden text cannot be searched.
        assert all("Outside" not in item["label"] for item in hidden.json()["items"])
        admin.configure(
            "tags", options=ModelOptions(permission=lambda r, i, action: action != "view")
        )
        assert (await client.get(url)).status_code == 403
        admin.configure("tags", options=ModelOptions())
        admin.configure("parents", options=ModelOptions(readonly_relations=(relation.name,)))
        assert (await client.get(url)).status_code == 403
        admin.configure("parents", options=ModelOptions(can_create=False, can_edit=True))
        assert (await client.get(url)).status_code == 403
        assert (await client.get(url, params={"record": token})).status_code == 200


@pytest.mark.parametrize("related_backend", ["sqlalchemy"], indirect=True)
async def test_picker_search_reaches_records_beyond_the_old_1000_limit(auth, related_backend):
    from sqlalchemy import insert

    adapter, models = related_backend
    target = models["tags"]
    with adapter.session_factory.begin() as session:
        session.execute(insert(target), [{"name": f"Candidate {n:04}"} for n in range(1006)])
    model = models["parents"]
    relation = relation_to(adapter, model, target, "many_to_many")
    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    host = FastAPI()
    admin.mount_fastapi(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        url = f"/admin/models/parents/relationships/{relation.name}/options"
        found = await client.get(url, params={"q": "1005"})
        assert "Candidate 1005" in {item["label"] for item in found.json()["items"]}
        assert any(item["identity"] == "1005" for item in found.json()["items"])
        final_page = await client.get(url, params={"page": 41})
        assert final_page.json()["total"] == 1006
        assert len(final_page.json()["items"]) == 6
        assert not final_page.json()["has_next"]


async def test_related_filters_count_before_pagination_and_combine_with_scalars(related_backend):
    from quite_admin import RelatedFilter

    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    model = models["parents"]
    other = await adapter.create(model, {"name": "Other"})
    parent_key = key(adapter, model, parent)
    relations = {
        "children": relation_to(adapter, model, models["children"], "one_to_many"),
        "profiles": relation_to(adapter, model, models["profiles"], "one_to_one"),
        "tags": relation_to(adapter, model, models["tags"], "many_to_many"),
    }
    rows = {"children": child, "profiles": profile, "tags": tags[0]}
    await adapter.save_relations(
        model,
        {},
        {
            relation.name: [key(adapter, models[name], rows[name])]
            for name, relation in relations.items()
        },
        key=parent_key,
    )
    for name, relation in relations.items():
        related = RelatedFilter(relation.name, key(adapter, models[name], rows[name]))
        result = await adapter.list(model, Query(related=(related,), limit=1))
        assert result.total == 1 and result.records[0]["id"] == parent["id"]
        assert (await adapter.list(model, Query(related=(related,), offset=1))).total == 1
        assert (
            await adapter.list(
                model, Query(related=(related,), filters=(Filter("name", "eq", "Other"),))
            )
        ).total == 0
    forward = relation_to(adapter, models["children"], model, "many_to_one")
    result = await adapter.list(
        models["children"], Query(related=(RelatedFilter(forward.name, parent_key),))
    )
    assert result.total == 1 and result.records[0]["id"] == child["id"]
    assert (
        await adapter.list(
            models["children"],
            Query(related=(RelatedFilter(forward.name, key(adapter, model, other)),)),
        )
    ).total == 0
    for related in (
        RelatedFilter("__unknown__", parent_key),
        RelatedFilter(forward.name, {}),
        RelatedFilter(forward.name, {"id": "1 OR 1=1"}),
    ):
        with pytest.raises(ValueError):
            await adapter.list(models["children"], Query(related=(related,)))


async def test_forward_filter_resolves_the_target_even_when_foreign_keys_are_not_enforced(tmp_path):
    from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table, create_engine

    from quite_admin import RelatedFilter
    from quite_admin.adapters.sql import SQLAdapter

    engine = create_engine(f"sqlite:///{tmp_path}/forward.db")
    metadata = MetaData()
    parents = Table(
        "parents",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("code", Integer, unique=True),
    )
    children = Table(
        "children",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_code", Integer, ForeignKey("parents.code")),
    )
    try:
        metadata.create_all(engine)
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
            connection.execute(parents.insert(), {"id": 1, "code": 2})
            connection.execute(
                children.insert(),
                [
                    {"id": 1, "parent_code": 2},
                    {"id": 2, "parent_code": 1},
                    {"id": 3, "parent_code": None},
                ],
            )
        adapter = SQLAdapter(engine)
        tables = {table.name: table for table in await adapter.discover()}
        child = tables["children"]
        relation = relation_to(adapter, child, tables["parents"], "many_to_one")
        for parent_id, expected in ((1, [1]), (2, [])):
            query = Query(related=(RelatedFilter(relation.name, {"id": parent_id}),))
            result = await adapter.list(child, query)
            assert result.total == len(expected)
            assert [row["id"] for row in result.records] == expected
    finally:
        engine.dispose()


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_read_only_users_can_filter_by_related_records(auth, related_backend, framework):
    adapter, models = related_backend
    parent, child, profile, tags = await seed(adapter, models)
    model, target = models["parents"], models["tags"]
    relation = relation_to(adapter, model, target, "many_to_many")
    await adapter.create(model, {"name": "Other parent"})
    await adapter.save_relations(
        model, {}, {relation.name: [key(adapter, target, tags[0])]}, key=key(adapter, model, parent)
    )
    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    admin.configure("parents", options=ModelOptions(can_create=False, can_edit=False))
    admin.configure("tags", options=ModelOptions(can_edit=False))
    host = FastAPI() if framework == "fastapi" else Litestar()
    if framework == "fastapi":
        admin.mount_fastapi(host)
    else:
        admin.mount_litestar(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        token = adapter.describe(target).record_key(tags[0])
        path = "/admin/models/parents/"
        result = await client.get(path, params={"r." + relation.name: token})
        assert result.status_code == 200 and "1 record" in result.text
        assert "Other parent" not in result.text
        assert "Red" in result.text and 'name="r.' in result.text
        options = f"{path}relationships/{relation.name}/options"
        assert (await client.get(options, params={"purpose": "filter"})).status_code == 200
        assert (await client.get(options)).status_code == 403
        admin.configure(
            "tags", options=ModelOptions(permission=lambda r, i, action: action != "view")
        )
        assert (await client.get(path, params={"r." + relation.name: token})).status_code == 400
        assert (await client.get(options, params={"purpose": "filter"})).status_code == 403


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_related_filter_lookup_matches_visible_ids_and_searchable_labels(
    auth, related_backend, framework
):
    adapter, models = related_backend
    target, model = models["tags"], models["parents"]
    alex = await adapter.create(target, {"name": "Alex Smith"})
    await adapter.create(target, {"name": "alex Brown"})
    by_text = await adapter.create(target, {"name": f"Code {alex['id']}"})
    relation = relation_to(adapter, model, target, "many_to_many")
    admin = Admin(auth=auth, secret_key="s" * 48, secure_cookies=False, adapters=[adapter])
    admin.configure("tags", options=ModelOptions(record_label="id", search_fields=("name",)))
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        url = f"/admin/models/parents/relationships/{relation.name}/options"
        response = await client.get(url, params={"purpose": "filter", "q": "Alex"})
        assert response.status_code == 200 and response.json()["total"] == 2
        assert {item["description"] for item in response.json()["items"]} == {
            "Alex Smith",
            "alex Brown",
        }
        response = await client.get(url, params={"purpose": "filter", "q": str(alex["id"])})
        assert response.json()["total"] == 2
        assert {item["key"] for item in response.json()["items"]} == {
            adapter.describe(target).record_key(alex),
            adapter.describe(target).record_key(by_text),
        }
        # Hidden keys cannot be probed through the new lookup path or secondary label.
        admin.configure("tags", options=ModelOptions(exclude=("id",), search_fields=("name",)))
        response = await client.get(url, params={"purpose": "filter", "q": str(alex["id"])})
        assert response.json()["total"] == 1
        assert all(item["identity"] == "" for item in response.json()["items"])
        assert response.json()["items"][0]["description"] == by_text["name"]
        admin.configure("tags", options=ModelOptions(permission=lambda r, i, a: False))
        assert (
            await client.get(url, params={"purpose": "filter", "q": str(alex["id"])})
        ).status_code in {403, 404}


@pytest.mark.parametrize("composite", [False, True])
async def test_related_lookup_accepts_uuid_and_complete_composite_keys(auth, tmp_path, composite):
    import json
    from uuid import uuid4

    from sqlalchemy import ForeignKeyConstraint, Integer, String, Uuid, create_engine
    from sqlalchemy.orm import DeclarativeBase, mapped_column, relationship, sessionmaker

    from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

    class Base(DeclarativeBase):
        pass

    class Target(Base):
        __tablename__ = "lookup_targets"
        id = mapped_column(Uuid, primary_key=True)
        code = mapped_column(String(40), primary_key=composite, nullable=False)
        caption = mapped_column(String(100))

    class Source(Base):
        __tablename__ = "lookup_sources"
        id = mapped_column(Integer, primary_key=True)
        target_id = mapped_column(Uuid)
        target_code = mapped_column(String(40))
        __table_args__ = (
            ForeignKeyConstraint(
                ["target_id", "target_code"] if composite else ["target_id"],
                ["lookup_targets.id", "lookup_targets.code"]
                if composite
                else ["lookup_targets.id"],
            ),
        )
        target = relationship(Target)

    engine = create_engine(f"sqlite:///{tmp_path}/lookup.db")
    Base.metadata.create_all(engine)
    try:
        adapter = SQLAlchemyAdapter(sessionmaker(engine), base=Base)
        identity = uuid4()
        row = await adapter.create(Target, {"id": identity, "code": "a/b", "caption": "Alex Smith"})
        admin = Admin(auth=auth, secret_key="s" * 48, secure_cookies=False, adapters=[adapter])
        admin.configure("lookup_targets", options=ModelOptions(search_fields=("caption",)))
        app = FastAPI()
        admin.mount_fastapi(app)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await login(client)
            url = "/admin/models/lookup_sources/relationships/target/options"
            raw = json.dumps({"id": str(identity), "code": "a/b"}) if composite else str(identity)
            result = await client.get(url, params={"purpose": "filter", "q": raw})
            assert result.status_code == 200 and result.json()["total"] == 1
            item = result.json()["items"][0]
            assert item["key"] == adapter.describe(Target).record_key(row)
            assert item["label"] == item["description"] == "Alex Smith"
            assert str(identity) in item["identity"]
            for invalid in (str(uuid4()), '{"id":"invalid"}', "1 OR 1=1"):
                result = await client.get(url, params={"purpose": "filter", "q": invalid})
                assert result.status_code == 200 and result.json()["total"] == 0
    finally:
        engine.dispose()


async def test_drawer_requires_a_writable_picker_and_checked_target(auth, related_backend):
    adapter, models = related_backend
    parent, _, _, tags = await seed(adapter, models)
    source, target = models["parents"], models["tags"]
    relation = relation_to(adapter, source, target, "many_to_many")
    admin = Admin(auth=auth, secret_key="s" * 32, adapters=[adapter], secure_cookies=False)
    admin.configure("parents", options=ModelOptions(relations=(relation.name,)))
    parent_key = adapter.describe(source).record_key(parent)
    tag_key = adapter.describe(target).record_key(tags[0])
    path = "/models/tags/" + tag_key
    headers = {"X-Quite-Admin-Drawer": "1"}
    params = {"source": "parents", "relation": relation.name, "record": parent_key}
    async with AsyncClient(transport=ASGITransport(app=admin), base_url="http://test") as client:
        assert (await client.get(path, headers=headers, params=params)).status_code == 303
        await login(client, "")
        page = await client.get("/models/parents/" + parent_key)
        assert 'data-can-create="true"' in page.text and 'data-can-edit="true"' in page.text
        assert 'data-target-url="/models/tags/"' in page.text
        drawer = await client.get(path, headers=headers, params=params)
        assert drawer.status_code == 200 and "data-drawer-fragment" in drawer.text
        assert "data-can-create" not in drawer.text and "data-can-edit" not in drawer.text
        assert "data-admin-shell" not in drawer.text
        assert "script-src 'none'" in drawer.headers["content-security-policy"]
        assert "data-drawer-cancel" in drawer.text
        data = {"__csrf": csrf(drawer), "__revision": revision(drawer), "name": "New <tag>"}

        async def submit(**changes):
            return await client.post(path, headers=headers, params=params, data={**data, **changes})

        assert (await submit(__csrf="invalid")).status_code == 403
        invalid = await submit(id="123")
        assert invalid.status_code == 422 and "data-drawer-fragment" in invalid.text
        assert (await submit(__revision="invalid")).status_code == 409
        saved = await submit()
        assert saved.status_code == 200 and saved.json() == {
            "key": tag_key,
            "identity": str(tags[0]["id"]),
            "label": "New <tag>",
        }
        stale = await submit(name="Another draft")
        assert stale.status_code == 409 and "data-drawer-reload" in stale.text
        assert "Another draft" in stale.text
        assert (
            await adapter.related(source, relation.name, key(adapter, source, parent), Query())
        ).total == 0

        admin.configure("tags", options=ModelOptions(can_create=False, can_edit=False))
        page = await client.get("/models/parents/" + parent_key)
        assert "data-can-create" not in page.text and "data-can-edit" not in page.text
        assert (await submit()).status_code == 403
        assert (
            await client.get("/models/tags/new", headers=headers, params=params)
        ).status_code == 403
        admin.configure("tags", options=ModelOptions(permission=lambda r, i, a: a != "view"))
        assert (await submit()).status_code == 403
        admin.configure("tags", options=ModelOptions())
        admin.configure("parents", options=ModelOptions(readonly_relations=(relation.name,)))
        assert (await submit()).status_code == 403
        admin.configure("parents", options=ModelOptions(can_edit=False))
        assert (await submit()).status_code == 403
        row = await adapter.get(target, key(adapter, target, tags[0]))
        assert row["name"] == "New <tag>"
