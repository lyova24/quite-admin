from html.parser import HTMLParser

import pytest
from fastapi import FastAPI
from httpx import URL, ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import Admin, FieldOptions, ModelOptions

from .helpers import csrf, login, revision
from .test_relations import related_backend, relation_to  # noqa: F401


class PickerParser(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.pickers = {}
        self.endpoints = []
        self.select = None
        self.option = None
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "div":
            self.endpoints.append(
                attributes.get("data-endpoint", self.endpoints[-1] if self.endpoints else None)
            )
        elif tag == "select":
            self.select = {
                "endpoint": self.endpoints[-1] if self.endpoints else None,
                "options": {},
                "identities": {},
                "native_labels": {},
                "selected": set(),
            }
            self.pickers[attributes.get("name")] = self.select
        elif tag == "option" and self.select is not None:
            self.option = (attributes, "")

    def handle_data(self, data):
        if self.option is not None:
            attrs, content = self.option
            self.option = (attrs, content + data)

    def handle_endtag(self, tag):
        if tag == "div":
            self.endpoints.pop()
        elif tag == "option" and self.option is not None:
            attrs, content = self.option
            self.select["options"][attrs.get("value", "")] = content
            self.select["native_labels"][attrs.get("value", "")] = attrs.get("label", content)
            if "data-identity" in attrs:
                self.select["identities"][attrs["value"]] = attrs["data-identity"]
            if "selected" in attrs:
                self.select["selected"].add(attrs.get("value", ""))
            self.option = None
        elif tag == "select":
            self.select = None


def picker(page, name):
    assert page.status_code == 200, page.text
    found = PickerParser(page.text).pickers
    assert name in found, page.text
    assert found[name]["endpoint"], page.text
    return found[name]


async def lookup(client, endpoint, **params):
    return await client.get(URL(endpoint).copy_merge_params(params))


def configure(auth, adapter, models, framework="fastapi"):
    source, target = models["children"], models["parents"]
    fk = next(item.name for item in adapter.describe(source).fields if item.foreign_key)
    relation = relation_to(adapter, source, target, "many_to_one")
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    admin.configure(
        "children",
        options=ModelOptions(fields={fk: FieldOptions(relation_label="name")}),
    )
    # A per-FK label must work without changing the target's own label or search setup.
    admin.configure("parents", options=ModelOptions(record_label="id", search_fields=()))
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(app, path="/tools/admin")
    return admin, app, fk, relation


def form_selection(relation, value):
    return {
        "__relation_present__" + relation.name: "true",
        "__relation__" + relation.name: value,
    }


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_form_relation_label_and_picker_search_by_label_or_exact_id(
    auth,
    related_backend,  # noqa: F811
    framework,
):
    adapter, models = related_backend
    admin, app, fk, relation = configure(auth, adapter, models, framework)
    target, source = models["parents"], models["children"]
    alex = await adapter.create(target, {"name": "Alex Smith <safe>"})
    brown = await adapter.create(target, {"name": "alex Brown"})
    by_text = await adapter.create(target, {"name": f"Code {alex['id']}"})
    # Numeric ID lookup must be exact, even when another ID has the same prefix.
    for _ in range(10):
        await adapter.create(target, {"name": "Other parent"})
    child = await adapter.create(source, {"name": "Child", fk: alex["id"]})
    target_token = adapter.describe(target).record_key(alex)
    child_token = adapter.describe(source).record_key(child)
    name = "__relation__" + relation.name
    selected = target_token
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client, "/tools/admin")
        edit_url = f"/tools/admin/models/children/{child_token}"
        form = await client.get(edit_url)
        control = picker(form, name)
        assert control["selected"] == {selected}
        assert control["options"][selected] == alex["name"]
        assert control["identities"][selected] == str(alex["id"])
        assert "Alex Smith &lt;safe&gt;" in form.text
        create_url = "/tools/admin/models/children/new"
        new_form = await client.get(create_url)
        new_control = picker(new_form, name)
        assert new_control["options"][selected] == alex["name"]
        for endpoint in (control["endpoint"], new_control["endpoint"]):
            assert endpoint.startswith("/tools/admin/")
            response = await lookup(client, endpoint, q="sMi")
            assert response.status_code == 200, response.text
            assert response.json()["total"] == 1
            assert response.json()["items"] == [
                {
                    "key": selected,
                    "label": alex["name"],
                    "identity": str(alex["id"]),
                    "description": alex["name"],
                }
            ]
            response = await lookup(client, endpoint, q="Alex")
            assert {item["label"] for item in response.json()["items"]} == {
                alex["name"],
                brown["name"],
            }
            response = await lookup(client, endpoint, q=str(alex["id"]))
            assert response.json()["total"] == 2
            assert {item["label"] for item in response.json()["items"]} == {
                alex["name"],
                by_text["name"],
            }
        changed_value = adapter.describe(target).record_key(brown)
        saved = await client.post(
            edit_url,
            data={
                "__csrf": csrf(form),
                "__revision": revision(form),
                "name": "Updated child",
                **form_selection(relation, changed_value),
            },
        )
        assert saved.status_code == 303, saved.text
        assert (await adapter.get(source, {"id": child["id"]}))[fk] == brown["id"]
        created = await client.post(
            create_url,
            data={
                "__csrf": csrf(new_form),
                "name": "New child",
                **form_selection(relation, selected),
            },
        )
        assert created.status_code == 303, created.text
        new_token = created.headers["location"].rsplit("/", 1)[-1]
        created_row = await adapter.get(source, adapter.describe(source).parse_key(new_token))
        assert created_row[fk] == alex["id"]


async def test_form_relation_label_restored_after_invalid_submission(
    auth,
    related_backend,  # noqa: F811
):
    adapter, models = related_backend
    admin, app, fk, relation = configure(auth, adapter, models)
    source, target = models["children"], models["parents"]
    first = await adapter.create(target, {"name": "Original parent"})
    for index in range(30):
        await adapter.create(target, {"name": f"Parent {index:02}"})
    last = await adapter.create(target, {"name": "Selected beyond first page <safe>"})
    child = await adapter.create(source, {"name": "Child", fk: first["id"]})
    source_token = adapter.describe(source).record_key(child)
    selected = adapter.describe(target).record_key(last)
    name = "__relation__" + relation.name
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client, "/tools/admin")
        url = "/tools/admin/models/children/" + source_token
        form = await client.get(url)
        assert selected not in picker(form, name)["options"]
        rejected = await client.post(
            url,
            data={
                "__csrf": csrf(form),
                "__revision": revision(form),
                "name": "Unsaved",
                "unknown_field": "invalid",
                **form_selection(relation, selected),
            },
        )
        assert rejected.status_code == 422, rejected.text
        restored = PickerParser(rejected.text).pickers[name]
        assert restored["selected"] == {selected}
        assert restored["options"][selected] == last["name"]
        assert restored["identities"][selected] == str(last["id"])
        assert "Selected beyond first page &lt;safe&gt;" in rejected.text
        assert (await adapter.get(source, {"id": child["id"]}))[fk] == first["id"]


async def test_duplicate_relation_labels_only_include_visible_keys(
    auth,
    related_backend,  # noqa: F811
):
    adapter, models = related_backend
    source, target = models["parents"], models["children"]
    relation = relation_to(adapter, source, target, "one_to_many")
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    admin.configure("parents", options=ModelOptions(relations=(relation.name,)))
    parent = await adapter.create(source, {"name": "Parent"})
    fk = next(field.name for field in adapter.describe(target).fields if field.foreign_key)
    rows = [await adapter.create(target, {"name": "Duplicate", fk: parent["id"]}) for _ in range(2)]
    expected = {adapter.describe(target).record_key(row): str(row["id"]) for row in rows}
    url = "/models/parents/" + adapter.describe(source).record_key(parent)
    async with AsyncClient(transport=ASGITransport(app=admin), base_url="http://test") as client:
        await login(client, "")
        for hidden in (False, True):
            admin.configure("children", options=ModelOptions(exclude=("id",) if hidden else ()))
            control = picker(await client.get(url), "__relation__" + relation.name)
            assert control["selected"] == set(expected)
            assert control["identities"] == ({} if hidden else expected)
            assert control["native_labels"] == {
                key: "Duplicate" if hidden else f"Duplicate · {value}"
                for key, value in expected.items()
            }
            items = (await client.get(control["endpoint"])).json()["items"]
            assert {item["key"] for item in items} == set(expected)
            for item in items:
                assert item["label"] == "Duplicate"
                assert item["identity"] == ("" if hidden else expected[item["key"]])


async def test_form_relation_label_respects_hidden_fields_and_permissions(
    auth,
    related_backend,  # noqa: F811
):
    adapter, models = related_backend
    admin, app, fk, relation = configure(auth, adapter, models)
    target, source = models["parents"], models["children"]
    parent = await adapter.create(target, {"name": "Hidden confidential label"})
    child = await adapter.create(source, {"name": "Child", fk: parent["id"]})
    source_token = adapter.describe(source).record_key(child)
    name = "__relation__" + relation.name
    selected = adapter.describe(target).record_key(parent)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client, "/tools/admin")
        url = "/tools/admin/models/children/" + source_token
        control = picker(await client.get(url), name)
        endpoint = control["endpoint"]
        admin.configure(
            "parents",
            options=ModelOptions(record_label="id", search_fields=(), exclude=("name",)),
        )
        form = await client.get(url)
        hidden_control = picker(form, name)
        assert hidden_control["options"][selected] == str(parent["id"])
        assert "Hidden confidential label" not in form.text
        hidden_search = await lookup(client, endpoint, q="confidential")
        unrelated_search = await lookup(client, endpoint, q="nonexistent private value")
        assert hidden_search.status_code == unrelated_search.status_code == 200
        assert hidden_search.json() == unrelated_search.json()
        assert "confidential" not in hidden_search.text
        by_id = await lookup(client, endpoint, q=str(parent["id"]))
        assert by_id.json()["items"][0]["label"] == str(parent["id"])
        assert by_id.json()["items"][0]["identity"] == str(parent["id"])
        for denied_action in ("list", "view"):
            admin.configure(
                "parents",
                options=ModelOptions(
                    permission=lambda request, identity, action, denied=denied_action: (
                        action not in ({"view", "edit"} if denied == "view" else {denied})
                    )
                ),
            )
            denied = await lookup(client, endpoint, q="confidential")
            assert denied.status_code == 403
            assert "Hidden confidential label" not in denied.text
        admin.configure("parents", options=ModelOptions(record_label="id", search_fields=()))
        admin.configure(
            "children",
            options=ModelOptions(
                fields={fk: FieldOptions(relation_label="name")},
                can_edit=False,
            ),
        )
        assert (await client.get(endpoint)).status_code == 403


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_form_restores_selected_labels_in_projected_batches(
    auth,
    related_backend,  # noqa: F811
    framework,
    monkeypatch,
):
    adapter, models = related_backend
    source, target = models["parents"], models["children"]
    relation = relation_to(adapter, source, target, "one_to_many")
    schema = adapter.describe(target)
    rows = [await adapter.create(target, {"name": f"Child {i}"}) for i in range(29)]
    keys = [schema.record_key(row) for row in rows]
    unavailable = schema.record_key({"id": rows[-1]["id"] + 1})
    selected = [keys[0], *reversed(keys[25:]), unavailable]
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    admin.configure("parents", options=ModelOptions(relations=(relation.name,)))
    app = FastAPI() if framework == "fastapi" else Litestar()
    getattr(admin, "mount_" + framework)(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await login(client)
        url = "/admin/models/parents/new"
        form = await client.get(url)
        name = "__relation__" + relation.name
        assert keys[-1] not in picker(form, name)["options"]
        reads = []
        native_read = admin._read

        async def track(operation, *args, **kwargs):
            if args and args[0] is target:
                reads.append((operation, *args[1:]))
            return await native_read(operation, *args, **kwargs)

        monkeypatch.setattr(admin, "_read", track)
        rejected = await client.post(
            url,
            data={
                "__csrf": csrf(form),
                "unknown_field": "invalid",
                **form_selection(relation, selected),
            },
        )
        assert rejected.status_code == 422
        restored = PickerParser(rejected.text).pickers[name]
        assert restored["selected"] == set(selected)
        assert restored["options"][unavailable] == "Unavailable record"
        assert unavailable not in restored["identities"]
        assert restored["identities"][keys[-1]] == str(rows[-1]["id"])
        assert [restored["options"][key] for key in selected[1:-1]] == [
            row["name"] for row in reversed(rows[25:])
        ]
        # First page plus one indexed lookup, with no full-record get calls.
        assert [read[0] for read in reads] == [adapter.list_slice, adapter.list_slice]
        query = reads[-1][1]
        assert set(query.columns) == {"id", "name"}
        assert query.limit == len(selected) - 1
        (condition,) = query.filters
        assert (condition.field, condition.operator) == ("id", "in")
        assert set(condition.value) == {schema.parse_key(key)["id"] for key in selected[1:]}

        # A long selection can span batches. Invalid keys must not reach the adapter.
        reads.clear()
        stale = [schema.record_key({"id": rows[-1]["id"] + i}) for i in range(1, 501)]
        long_selection = [*stale, "invalid", keys[-1]]
        rejected = await client.post(
            url,
            data={"__csrf": csrf(form), **form_selection(relation, long_selection)},
        )
        assert rejected.status_code == 422
        restored = PickerParser(rejected.text).pickers[name]
        assert restored["selected"] == set(long_selection)
        assert restored["options"]["invalid"] == "Unavailable record"
        assert restored["options"][keys[-1]] == rows[-1]["name"]
        assert [read[0] for read in reads] == [adapter.list_slice] * 3
        assert [read[1].limit for read in reads[1:]] == [500, 1]


@pytest.mark.parametrize("related_backend", ["sqlalchemy"], indirect=True)
@pytest.mark.parametrize("delegating", [True, False])
async def test_form_restores_labels_with_the_configured_get_policy(
    auth,
    related_backend,  # noqa: F811
    delegating,
    monkeypatch,
):
    from quite_admin import DelegatingAdapter

    native, models = related_backend
    source, target = models["parents"], models["children"]
    relation = relation_to(native, source, target, "one_to_many")
    schema = native.describe(target)
    for i in range(25):
        await native.create(target, {"name": f"Child {i}"})
    visible = await native.create(target, {"name": "Visible child"})
    hidden = await native.create(target, {"name": "Restricted child"})
    native_get = native.get

    async def scoped_get(model, key):
        if model is target and key["id"] == hidden["id"]:
            return None
        return await native_get(model, key)

    if delegating:

        class ScopedAdapter(DelegatingAdapter):
            relations = native.relations
            related = native.related
            save_relations = native.save_relations

            async def get(self, model, key):
                return await scoped_get(model, key)

        adapter = ScopedAdapter(native)
    else:
        adapter = native
        monkeypatch.setattr(adapter, "get", scoped_get)
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    admin.configure("parents", options=ModelOptions(relations=(relation.name,)))
    async with AsyncClient(transport=ASGITransport(app=admin), base_url="http://test") as client:
        await login(client, "")
        url = "/models/parents/new"
        form = await client.get(url)
        selected = [schema.record_key(row) for row in [visible, hidden]]
        rejected = await client.post(
            url,
            data={
                "__csrf": csrf(form),
                "unknown_field": "invalid",
                **form_selection(relation, [*selected, "invalid"]),
            },
        )
        assert rejected.status_code == 422
        restored = PickerParser(rejected.text).pickers["__relation__" + relation.name]
        assert restored["options"][selected[0]] == visible["name"]
        assert restored["options"][selected[1]] == "Unavailable record"
        assert selected[1] not in restored["identities"]
        assert restored["options"]["invalid"] == "Unavailable record"
        assert hidden["name"] not in rejected.text


async def test_form_restores_exact_composite_keys(auth, tmp_path):
    from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table, create_engine

    from quite_admin.adapters.sql import SQLAdapter

    engine = create_engine(f"sqlite:///{tmp_path}/labels.sqlite3")
    metadata = MetaData()
    Table("parents", metadata, Column("id", Integer, primary_key=True))
    children = Table(
        "children",
        metadata,
        Column("group_id", Integer, primary_key=True),
        Column("id", Integer, primary_key=True),
        Column("name", String(100)),
        Column("parent_id", ForeignKey("parents.id")),
    )
    metadata.create_all(engine)
    rows = [{"group_id": i, "id": 1, "name": f"Child {i}"} for i in range(27)]
    with engine.begin() as conn:
        conn.execute(children.insert(), rows)
    adapter = SQLAdapter(engine)
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    resources = await admin.resources()
    relation = relation_to(
        adapter, resources["parents"].model, resources["children"].model, "one_to_many"
    )
    selected = [resources["children"].schema.record_key(row) for row in rows[25:]]
    try:
        async with AsyncClient(
            transport=ASGITransport(app=admin), base_url="http://test"
        ) as client:
            await login(client, "")
            url = "/models/parents/new"
            form = await client.get(url)
            rejected = await client.post(
                url,
                data={
                    "__csrf": csrf(form),
                    "unknown_field": "invalid",
                    **form_selection(relation, selected),
                },
            )
            assert rejected.status_code == 422
            restored = PickerParser(rejected.text).pickers["__relation__" + relation.name]
            assert restored["selected"] == set(selected)
            assert [restored["options"][key] for key in selected] == ["Child 25", "Child 26"]
            assert [restored["identities"][key] for key in selected] == ["25 · 1", "26 · 1"]
            admin.configure("children", options=ModelOptions(exclude=("group_id",)))
            control = picker(await client.get(url), "__relation__" + relation.name)
            assert set(control["identities"].values()) == {"1"}
            items = (await client.get(control["endpoint"])).json()["items"]
            assert {item["identity"] for item in items} == {"1"}
    finally:
        await admin.aclose()
        engine.dispose()
