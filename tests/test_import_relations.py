"""Orders with a required customer, through both hosts of the real example."""

import re
from collections import Counter
from dataclasses import replace
from decimal import Decimal

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import Session, sessionmaker

from examples.common import Customer, Order
from quite_admin import Admin, ModelOptions, exports
from quite_admin._admin.spreadsheets import read_sheet
from quite_admin.adapters.sql import SQLAdapter
from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter
from quite_admin.adapters.tortoise import TortoiseAdapter
from quite_admin.errors import QueryTimeout, ValidationError

from . import test_demo_features, test_relations
from .helpers import apply_import, confirm_import, confirmation, csrf, login

feature_demo = test_demo_features.feature_demo
related_backend = test_relations.related_backend

ORDERS = "/admin/models/orders/actions/import"
PRODUCTS = "/admin/models/products/actions/import"
HEADER = [
    "orders.id",
    "orders.status",
    "orders.total",
    "orders.customer_id",
    "customers.id",
    "customers.name",
    "customers.email",
]
CREATE_BOTH = {"create": "true", "create_related": "true"}
NEW = ["", "packed", "18.25", "", "", "Нина Ли", "nina@example.com"]


def snapshot(sessions):
    with sessions() as session:
        orders = session.execute(
            select(Order.id, Order.status, Order.total, Order.customer_id).order_by(Order.id)
        ).all()
        customers = session.execute(
            select(Customer.id, Customer.name, Customer.email).order_by(Customer.id)
        ).all()
    return orders, customers


async def preview(client, rows, *, header=HEADER, kind="csv", path=ORDERS, **flags):
    content = exports.download("orders", kind, header, rows).body
    fields = {"__csrf": csrf(await client.get(path)), **flags}
    return await client.post(path, data=fields, files={"file": (f"changes.{kind}", content)})


async def test_order_template_and_new_customer_require_explicit_opt_in(feature_demo):
    _, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    form = await client.get(ORDERS)
    for name in ("create", "overwrite", "clear_empty", "create_related"):
        control = re.search(rf'<input[^>]*name="{name}"[^>]*>', form.text)
        assert control and 'type="checkbox"' in control[0] and 'value="true"' in control[0]
        assert "checked" not in control[0]
    for kind in ("csv", "xlsx"):
        template = await client.get(f"{ORDERS}?template={kind}")
        assert template.status_code == 200 and template.headers["cache-control"] == "no-store"
        assert read_sheet(f"orders.{kind}", template.content) == (HEADER, [])

    existing = [str(initial[0][0].id), "updated", "19.25", "", "", "", ""]
    skipped = await preview(client, [NEW, existing])
    assert "Skipped: 2" in skipped.text and "__confirmation" not in skipped.text
    invalid = await preview(client, [NEW], create_related="true")
    assert invalid.status_code == 422 and "__confirmation" not in invalid.text
    missing = await preview(client, [NEW], create="true")
    assert "Failed: 1" in missing.text and "__confirmation" not in missing.text
    assert snapshot(sessions) == initial


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
async def test_orders_reuse_existing_and_new_customers_and_record_each_write(feature_demo, kind):
    admin, _, sessions, client = feature_demo
    orders, customers = snapshot(sessions)
    first, second = (str(customer.id) for customer in customers[:2])
    rows = [
        ["", "direct", "11", first, "", "", ""],
        ["", "target", "12", "", second, "", ""],
        ["", "both", "13", first, first, "", ""],
        NEW,
        ["", "sent", "21.40", *NEW[3:]],
    ]
    page = await preview(client, rows, kind=kind, **CREATE_BOTH)
    assert page.status_code == 200 and "Ready: 5" in page.text and "Failed: 0" in page.text
    assert snapshot(sessions) == (orders, customers)
    assert "Related records to create: 1" in page.text
    result = await apply_import(client, page)
    assert "Related records created: 1" in result.text
    assert "Succeeded: 5" in result.text and "Failed: 0" in result.text
    assert (await confirm_import(client, page)).status_code == 400
    updated, people = snapshot(sessions)
    assert people[:-1] == customers and people[-1][1:] == tuple(NEW[-2:])
    assert updated[: len(orders)] == orders
    assert [(row.status, row.total, row.customer_id) for row in updated[len(orders) :]] == [
        ("direct", Decimal("11"), int(first)),
        ("target", Decimal("12"), int(second)),
        ("both", Decimal("13"), int(first)),
        ("packed", Decimal("18.25"), people[-1].id),
        ("sent", Decimal("21.40"), people[-1].id),
    ]
    events = (await admin.storage.activities()).events
    assert Counter(
        (event.collection, event.action)
        for event in events
        if event.outcome == "success" and event.collection in {"customers", "orders"}
    ) == {("orders", "create"): 5, ("customers", "create"): 1}


async def test_order_import_rejects_bad_links_and_invalid_orders_before_creating_customers(
    feature_demo,
):
    _, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    first, second = (str(customer.id) for customer in initial[1][:2])
    rows = [
        ["", "no-customer", "10", "", "", "", ""],
        ["", "missing", "11", "", "999999", "", ""],
        ["", "ambiguous", "12", first, second, "", ""],
        ["", "mixed", "13", first, "", *NEW[-2:]],
        ["", "partial", "14", "", "", NEW[-2], ""],
        ["", "invalid-order", "bad", "", "", *NEW[-2:]],
    ]
    page = await preview(client, rows + [["", "ok", "15", first, "", "", ""]], **CREATE_BOTH)
    assert "Failed: 6" in page.text and "Ready: 1" in page.text
    assert snapshot(sessions) == initial
    assert "Succeeded: 1" in (await apply_import(client, page)).text
    orders, customers = snapshot(sessions)
    assert orders[:-1] == initial[0] and customers == initial[1]
    assert orders[-1][1:] == ("ok", Decimal("15"), int(first))


async def test_order_overwrite_preserves_blank_cells_and_never_reassigns_customers(feature_demo):
    _, _, sessions, client = feature_demo
    orders, customers = snapshot(sessions)
    first, second, third, fourth = orders[:4]
    rows = [
        [str(first.id), "packed", "", "", "", "", ""],
        [str(second.id), "", "51.25", "", "", "", ""],
        [str(third.id), "reassign", "1", str(first.customer_id), "", "", ""],
        [str(fourth.id), "rename", "2", "", str(fourth.customer_id), *NEW[-2:]],
    ]
    assert third.customer_id != first.customer_id
    page = await preview(client, rows, overwrite="true", **CREATE_BOTH)
    assert "Ready: 2" in page.text and "Failed: 2" in page.text
    assert "Succeeded: 2" in (await apply_import(client, page)).text
    updated, people = snapshot(sessions)
    assert people == customers and updated[2:] == orders[2:]
    assert updated[0] == (first.id, "packed", first.total, first.customer_id)
    assert updated[1] == (second.id, second.status, Decimal("51.25"), second.customer_id)

    clear = await preview(client, [rows[0]], overwrite="true", clear_empty="true")
    assert "Failed: 1" in clear.text and "__confirmation" not in clear.text
    assert snapshot(sessions) == (updated, customers)


async def test_import_only_accepts_configured_columns_from_the_correct_tables(feature_demo):
    _, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    for header in (
        HEADER + ["customers.email"],
        HEADER + ["customers.active"],
        HEADER + ["orders.created_at"],
        HEADER + ["other.email"],
        HEADER + ["customers.orders.total"],
    ):
        page = await preview(client, [NEW + ["extra"]], header=header, **CREATE_BOTH)
        assert page.status_code == 422 and "__confirmation" not in page.text
    products = await client.get(PRODUCTS)
    assert 'name="create_related"' not in products.text
    forged = await preview(
        client,
        [["", "2.50", "1"]],
        path=PRODUCTS,
        header=["products.id", "products.price", "customers.id"],
        create="true",
    )
    assert forged.status_code == 422 and "__confirmation" not in forged.text
    assert snapshot(sessions) == initial


async def test_related_import_is_bound_to_the_table_session_and_reviewed_flags(feature_demo):
    _, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    page = await preview(client, [NEW], **CREATE_BOTH)
    assert "Ready: 1" in page.text
    assert (await confirm_import(client, page, __csrf="invalid")).status_code == 403
    assert (await confirm_import(client, page, create_related="true")).status_code == 422
    assert (await confirm_import(client, page, path=PRODUCTS)).status_code == 400
    assert (
        await confirm_import(client, page, __confirmation=confirmation(page) + "x")
    ).status_code == 400
    await login(client)
    fresh = await client.get(ORDERS)
    assert (await confirm_import(client, page, __csrf=csrf(fresh))).status_code == 400
    assert snapshot(sessions) == initial


@pytest.mark.parametrize("permission", ["list", "view", "create"])
async def test_import_checks_customer_permission_at_preview_and_apply(feature_demo, permission):
    admin, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    resource = (await admin.resources())["customers"]
    denied = set()
    target = initial[1][0]

    def allowed(request, identity, action):
        return action not in denied

    admin.configure("customers", options=replace(resource.options, permission=allowed))
    if permission == "create":
        rows, flags = [NEW], CREATE_BOTH
    else:
        rows = [["", "ship", "18", str(target.id), "", "", ""]]
        flags = {"create": "true"}
    page = await preview(client, rows, **flags)
    assert "Ready: 1" in page.text
    denied.add(permission)
    expected = 403 if permission == "create" else 422
    template = await client.get(ORDERS + "?template=csv")
    header, _ = read_sheet("orders.csv", template.content)
    assert header == (HEADER[:5] if permission == "create" else HEADER[:3])
    assert (await confirm_import(client, page)).status_code == expected
    blocked = await preview(client, rows, **flags)
    assert blocked.status_code == expected
    assert "__confirmation" not in blocked.text and target.email not in blocked.text
    assert snapshot(sessions) == initial


async def test_order_links_check_every_customer_key_twice(feature_demo):
    admin, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    resource = (await admin.resources())["customers"]
    first, second = initial[1][:2]
    denied = {resource.schema.record_key({"id": first.id})}

    def can_view(request, identity, action):
        return action != "view" or request.path_params.get("key") not in denied

    admin.configure("customers", options=replace(resource.options, permission=can_view))
    page = await preview(
        client,
        [["", "10.5", str(first.id)], ["", "11.5", str(second.id)]],
        header=["orders.id", "orders.total", "customers.id"],
        create="true",
    )
    assert "Ready: 1" in page.text and "Failed: 1" in page.text
    assert first.email not in page.text and first.name not in page.text
    denied.clear()
    denied.add(resource.schema.record_key({"id": second.id}))
    result = await apply_import(client, page)
    assert "Succeeded: 0" in result.text and "Failed: 1" in result.text
    assert second.email not in result.text and second.name not in result.text
    assert snapshot(sessions) == initial


@pytest.mark.parametrize("change", ["delete", "edit"])
async def test_changed_target_after_preview_prevents_creating_an_order(feature_demo, change):
    _, _, sessions, client = feature_demo
    with sessions.begin() as session:
        customer = Customer(name="Temporary", email="temp@example.com")
        session.add(customer)
        session.flush()
        customer_id = customer.id
    page = await preview(
        client,
        [["", "22.45", str(customer_id)]],
        header=["orders.id", "orders.total", "orders.customer_id"],
        create="true",
    )
    assert "Ready: 1" in page.text
    with sessions.begin() as session:
        customer = session.get(Customer, customer_id)
        if change == "delete":
            session.delete(customer)
        else:
            customer.name = "Changed since preview"
    initial = snapshot(sessions)
    result = await apply_import(client, page)
    assert "Succeeded: 0" in result.text and "Failed: 1" in result.text
    assert snapshot(sessions) == initial


async def test_order_links_existing_customer_without_target_write_access(feature_demo):
    admin, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    resource = (await admin.resources())["customers"]
    admin.configure(
        "customers", options=replace(resource.options, can_create=False, can_edit=False)
    )
    customer = initial[1][0]
    page = await preview(
        client,
        [["", "31.50", str(customer.id)]],
        header=["orders.id", "orders.total", "customers.id"],
        create="true",
    )
    assert "Ready: 1" in page.text
    result = await apply_import(client, page)
    assert "Succeeded: 1" in result.text
    orders, customers = snapshot(sessions)
    assert orders[:-1] == initial[0] and customers == initial[1]
    assert orders[-1][1:] == ("pending", Decimal("31.50"), customer.id)


async def test_preview_batches_distinct_targets_only_with_native_reads(feature_demo, monkeypatch):
    admin, _, sessions, client = feature_demo
    _, customers = snapshot(sessions)
    target = (await admin.resources())["customers"]
    first, second = (str(customer.id) for customer in customers[:2])
    rows = [
        ["", "12", first, ""],
        ["", "13", "", "0" + first],
        ["", "14", second, second],
        ["", "15", "", "999999"],
    ] * 15
    header = ["orders.id", "orders.total", "orders.customer_id", "customers.id"]
    sizes = []
    read = target.adapter._list

    async def count(model, query, **kwargs):
        if model is Customer:
            sizes.append(query.limit)
        return await read(model, query, **kwargs)

    monkeypatch.setattr(target.adapter, "_list", count)
    for attempt in (1, 2):
        page = await preview(client, rows, header=header, create="true")
        assert "Ready: 45" in page.text and "Failed: 15" in page.text
        assert sizes == [3] * attempt

    calls = 0

    async def restricted_get(model, key):
        nonlocal calls
        calls += 1
        return None

    monkeypatch.setattr(target.adapter, "get", restricted_get)
    page = await preview(client, rows[:4], header=header, create="true")
    assert "Failed: 4" in page.text and "__confirmation" not in page.text
    assert sizes == [3, 3] and calls == 4


async def test_preview_uses_the_same_target_reader_as_get(related_backend, auth, monkeypatch):
    adapter, models = related_backend
    parent, child = models["parents"], models["children"]
    relation = test_relations.relation_to(adapter, child, parent, "many_to_one")
    key = (await adapter.create(parent, {"name": "Parent"}))["id"]
    admin = Admin(auth=auth, secret_key="s" * 48, adapters=[adapter], secure_cookies=False)
    options = ModelOptions(import_fields=("name",), import_relations={relation.name: ()})
    admin.configure("children", options=options)
    app = FastAPI()
    admin.mount_fastapi(app)

    async def upload():
        return await preview(
            client,
            [["", "Child", str(key)]],
            header=["children.id", "children.name", "parents.id"],
            path="/admin/models/children/actions/import",
            create="true",
        )

    async with (
        admin.lifespan(),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        await login(client)
        assert "Ready: 1" in (await upload()).text
        if isinstance(adapter, SQLAlchemyAdapter):

            class RestrictedSession(Session):
                def get(self, entity, ident, **kwargs):
                    if entity is parent:
                        return None
                    return super().get(entity, ident, **kwargs)

            if adapter.async_mode:
                factory = async_sessionmaker(
                    sync_session_class=RestrictedSession, **adapter.session_factory.kw
                )
            else:
                factory = sessionmaker(class_=RestrictedSession, **adapter.session_factory.kw)
            monkeypatch.setattr(adapter, "session_factory", factory)
        elif isinstance(adapter, SQLAdapter):
            monkeypatch.setattr(adapter, "_where", lambda model, values: model.c.id != key)
        elif isinstance(adapter, TortoiseAdapter):

            async def restricted_get(**kwargs):
                return None

            monkeypatch.setattr(parent, "get_or_none", restricted_get)
        else:
            monkeypatch.setattr(parent, "get_or_none", lambda *args: None)
        denied = await upload()
        assert "Failed: 1" in denied.text and "__confirmation" not in denied.text


@pytest.mark.parametrize("related", [True, False])
@pytest.mark.parametrize("error", [None, ValidationError, QueryTimeout])
async def test_preview_loads_objects_and_isolates_key_errors(feature_demo, error, related):
    admin, _, sessions, client = feature_demo
    _, customers = snapshot(sessions)
    first, second = customers[:2]

    def on_load(customer, context):
        if customer.id == second.id:
            if error is QueryTimeout:
                raise QueryTimeout()
            if error is ValidationError:
                raise ValidationError({"id": "Invalid key"})
        customer.name = customer.name.upper()

    event.listen(Customer, "load", on_load)
    try:
        if related:
            page = await preview(
                client,
                [["", "12", str(first.id)], ["", "13", str(second.id)]],
                header=["orders.id", "orders.total", "customers.id"],
                create="true",
            )
        else:
            admin.configure("customers", options=ModelOptions(import_fields=("name",)))
            page = await preview(
                client,
                [[str(first.id), "First"], [str(second.id), "Second"]],
                header=["customers.id", "customers.name"],
                path="/admin/models/customers/actions/import",
                overwrite="true",
            )
        if error is QueryTimeout:
            assert page.status_code == 504
            return
        expected = 1 if error else 2
        assert f"Ready: {expected}" in page.text and f"Failed: {2 - expected}" in page.text
        assert f"Succeeded: {expected}" in (await apply_import(client, page)).text
    finally:
        event.remove(Customer, "load", on_load)


async def test_repeated_customer_still_checks_permission_for_each_row(feature_demo):
    admin, _, sessions, client = feature_demo
    _, customers = snapshot(sessions)
    target = (await admin.resources())["customers"]
    checks = 0

    def allow_first(request, identity, action):
        nonlocal checks
        if action == "view" and "key" in request.path_params:
            checks += 1
            return checks == 1
        return True

    admin.configure("customers", options=replace(target.options, permission=allow_first))
    page = await preview(
        client,
        [["", "12", str(customers[0].id)]] * 2,
        header=["orders.id", "orders.total", "customers.id"],
        create="true",
    )
    assert "Ready: 1" in page.text and "Failed: 1" in page.text
    assert checks == 2


async def test_duplicate_email_cannot_modify_or_silently_link_an_existing_customer(feature_demo):
    _, _, sessions, client = feature_demo
    initial = snapshot(sessions)
    existing = initial[1][0]
    page = await preview(client, [[*NEW[:-1], existing.email]], **CREATE_BOTH)
    assert "Ready: 1" in page.text
    result = await apply_import(client, page)
    assert "Succeeded: 0" in result.text and "Failed: 1" in result.text
    assert snapshot(sessions) == initial
