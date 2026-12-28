"""Export fictional example metadata/data for a standalone browser demo; never a real DB."""

import argparse
import asyncio
import json
import os
import secrets
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect  # noqa: E402

from examples.common import make_demo, seed  # noqa: E402
from examples.tour import build_tour_config  # noqa: E402
from quite_admin import Query, __version__  # noqa: E402
from quite_admin import filters as list_filters  # noqa: E402
from quite_admin._admin.assets import BUILTIN_ASSETS  # noqa: E402
from quite_admin._admin.rendering import _navigation_context  # noqa: E402
from quite_admin.diagram import schema_graph  # noqa: E402
from quite_admin.exports import download  # noqa: E402
from quite_admin.i18n import MESSAGE_ALIASES, RUSSIAN, Translator  # noqa: E402

LOCAL_ACTION_EFFECTS = {
    ("products", "deactivate"): {"active": "false"},
    ("field_samples", "archive"): {"status": "archived"},
    ("field_samples", "publish"): {"status": "published"},
}
LOCAL_MINIMUMS = {
    ("field_samples", "quantity"): 0,
    ("field_samples", "ratio"): 0,
    ("regional_prices", "price"): 0,
    ("price_alerts", "threshold"): 0,
}


def action_metadata(slug, actions):
    """Only export known local effects, never Python handlers or their arguments."""
    return [
        {
            "slug": action.slug,
            "label": action.label,
            "effect": LOCAL_ACTION_EFFECTS[slug, action.slug],
            "bulk": action.bulk,
        }
        for action in actions
        if (slug, action.slug) in LOCAL_ACTION_EFFECTS
    ]


def field_metadata(resource, field, *, form_only=False):
    options = resource.options.fields.get(field.name)
    original = resource.schema.by_name.get(field.name, field)
    column = inspect(resource.model).local_table.columns.get(field.name)
    default = column.default if column is not None else None
    minimum = LOCAL_MINIMUMS.get((resource.slug, field.name), field.minimum)
    maximum = field.maximum
    return {
        "name": field.name,
        "label": field.label,
        "kind": field.kind,
        "nullable": field.nullable,
        "generated": field.generated,
        "readOnly": field.read_only,
        "hasDefault": field.has_default,
        "default": original.format(default.arg)
        if default is not None and default.is_scalar and field.kind != "password"
        else None,
        "maxLength": field.max_length,
        "minimum": str(minimum)
        if isinstance(minimum, int) and abs(minimum) > 2**53 - 1
        else minimum,
        "maximum": str(maximum)
        if isinstance(maximum, int) and abs(maximum) > 2**53 - 1
        else maximum,
        "multiline": field.multiline,
        "help": options.help_text if options is not None else "",
        "choices": field.choices,
        "operators": list_filters.field_operators(field),
        "supports_not_empty": True,
        "primaryKey": field.primary_key,
        "display": options.display if options is not None else None,
        "urlTemplate": options.url_template if options is not None else None,
        "control": "ticket"
        if resource.slug == "field_samples" and field.name == "ticket"
        else None,
        "formOnly": form_only,
    }


async def build(output):
    with TemporaryDirectory(prefix="quite-admin-static-demo-") as temporary:
        os.environ.update(
            QUITE_ADMIN_DEMO_DB=f"sqlite:///{temporary}/demo.db",
            QUITE_ADMIN_PASSWORD=secrets.token_urlsafe(32),
            QUITE_ADMIN_SECRET=secrets.token_urlsafe(48),
            QUITE_ADMIN_LANGUAGE="en",
            QUITE_ADMIN_TITLE="Quite Admin",
        )
        admin, engine, sessions = make_demo()
        try:
            seed(engine, sessions)
            resources = await admin.resources()
            slugs = {resource.model: slug for slug, resource in resources.items()}
            collections = {}
            for slug, resource in resources.items():
                schema = resource.schema
                adapter = resource.adapter
                fields = resource.options.visible_fields(schema)
                visible = {field.name for field in fields}
                server_only_writes = slug == "demo_accounts"
                rows = (await adapter.list(resource.model, Query(limit=10000))).records
                relations = [
                    relation
                    for relation in adapter.relations(resource.model)
                    if relation.target in slugs
                    and (
                        resource.options.relations is None
                        or relation.name in resource.options.relations
                    )
                ]
                records = []
                for row in rows:
                    key = {field.name: row[field.name] for field in schema.primary_keys}
                    links = {}
                    for relation in relations:
                        target_schema = resources[slugs[relation.target]].schema
                        linked = await adapter.related(
                            resource.model, relation.name, key, Query(limit=10000)
                        )
                        links[relation.name] = [
                            target_schema.record_key(item) for item in linked.records
                        ]
                    records.append(
                        {
                            "key": schema.record_key(row),
                            "values": {
                                field.name: None
                                if row[field.name] is None
                                else schema.by_name[field.name].format(row[field.name])
                                for field in fields
                            },
                            "links": links,
                        }
                    )
                collections[slug] = {
                    "slug": slug,
                    "label": resource.label,
                    "recordLabel": resource.options.record_label,
                    "searchFields": [
                        field.name
                        for field in fields
                        if field.kind == "string"
                        and (
                            resource.options.search_fields is None
                            or field.name in resource.options.search_fields
                        )
                    ],
                    "canCreate": resource.options.can_create and not server_only_writes,
                    "canEdit": resource.options.can_edit and not server_only_writes,
                    "canDelete": resource.options.can_delete and not server_only_writes,
                    "bulkAll": resource.options.bulk_all and not server_only_writes,
                    "bulkDelete": resource.options.bulk_delete and not server_only_writes,
                    "serverOnlyWrites": server_only_writes,
                    "readonlyRelations": resource.options.readonly_relations,
                    "actions": action_metadata(slug, resource.options.actions),
                    "bulkActions": action_metadata(
                        slug,
                        (
                            *resource.options.bulk_actions,
                            *(action for action in resource.options.actions if action.bulk),
                        ),
                    ),
                    "inputFields": [
                        field_metadata(resource, field, form_only=True)
                        for field in resource.options.input_fields
                    ],
                    "fields": [field_metadata(resource, field) for field in fields],
                    "columns": resource.options.list_fields or [field.name for field in fields[:6]],
                    "group": resource.options.group,
                    "inline": list(admin._inline_fields(resource))
                    if resource.options.can_edit and not server_only_writes
                    else [],
                    "importFields": resource.options.import_fields
                    if resource.options.can_edit and not server_only_writes
                    else [],
                    "aggregateFields": [
                        name for name in resource.options.aggregate_fields if name in visible
                    ],
                    "groupByFields": [
                        name for name in resource.options.group_by_fields if name in visible
                    ],
                    "pagination": resource.options.pagination,
                    "writable": {
                        "create": list(resource.options.writable_fields(schema, True)),
                        "edit": list(resource.options.writable_fields(schema, False)),
                    },
                    "unique": [
                        column.name
                        for column in inspect(resource.model).local_table.columns
                        if column.unique and column.name in visible
                    ],
                    "relations": [
                        {
                            "name": relation.name,
                            "label": relation.label,
                            "kind": relation.kind,
                            "target": slugs[relation.target],
                            "canDetach": relation.can_detach,
                            "sourceFields": relation.source_fields,
                            "sourceReferences": {
                                inspect(resource.model).get_property_by_column(local).key: inspect(
                                    relation.target
                                )
                                .get_property_by_column(remote)
                                .key
                                for local, remote in inspect(resource.model)
                                .relationships[relation.name]
                                .local_remote_pairs
                                if relation.source_fields
                            },
                            "readonly": relation.name in resource.options.readonly_relations
                            or relation.read_only,
                            "labelField": next(
                                (
                                    resource.options.fields[name].relation_label
                                    for name in relation.source_fields
                                    if name in resource.options.fields
                                    and resource.options.fields[name].relation_label
                                ),
                                None,
                            ),
                            "inverse": inspect(resource.model)
                            .relationships[relation.name]
                            .back_populates,
                        }
                        for relation in relations
                    ],
                    "records": records,
                }
            graph = await schema_graph(resources.values())
            for node in graph["nodes"]:
                node["url"] = "#/models/" + node["id"] + "/"
            for node in graph["junctions"]:
                node["url"] = None
            schema_pages = {}
            history_periods = {}
            shell_pages = {}
            home_pages = {}
            output.mkdir(parents=True, exist_ok=True)
            import_forms = {lang: {} for lang in ("en", "ru")}
            import_form = admin.templates.env.get_template("quite_admin/_import_form.html")
            for slug in ("products", "orders"):
                table = resources[slug]
                keys = [f"{slug}.{field.name}" for field in table.schema.primary_keys]
                columns = [f"{slug}.{field}" for field in table.options.import_fields]
                relations = {item["name"]: item for item in collections[slug]["relations"]}
                for name, fields in table.options.import_relations.items():
                    relation = relations[name]
                    target = relation["target"]
                    columns.extend(f"{slug}.{field}" for field in relation["sourceFields"])
                    columns.extend(
                        f"{target}.{field.name}" for field in resources[target].schema.primary_keys
                    )
                    columns.extend(f"{target}.{field}" for field in fields)
                template_urls = {fmt: f"{slug}-template.{fmt}" for fmt in ("csv", "xlsx")}
                for fmt, filename in template_urls.items():
                    template = download(f"{slug}-template", fmt, headers=keys + columns, rows=[])
                    (output / filename).write_bytes(template.body)
                for language, forms in import_forms.items():
                    forms[slug] = import_form.render(
                        t=Translator(language).gettext,
                        resource=table,
                        keys=keys,
                        columns=columns,
                        template_urls=template_urls,
                        can_create=table.options.can_create,
                        generated_key=all(field.generated for field in table.schema.primary_keys),
                        can_create_related=bool(table.options.import_relations),
                        csrf="browser-demo",
                        back_url=f"#/models/{slug}/",
                    )
            tour_configs = {}
            table_pins = {}
            filter_buttons = {}
            for language in ("en", "ru"):
                translations = Translator(language)
                demo_context = dict(
                    title=admin.title,
                    description=admin.description,
                    language=language,
                    quite_admin_version=__version__,
                    t=translations.gettext,
                    tn=translations.ngettext,
                    identity=SimpleNamespace(subject="admin", display_name="admin"),
                    resources=list(resources.values()),
                    resource=None,
                    **_navigation_context(
                        list(resources.values()), lambda path: "#" + path, translations.gettext
                    ),
                    pages=list(admin.pages.values()),
                    history_allowed=True,
                    csrf="browser-demo",
                    url=lambda path="/": "#" + path,
                    breadcrumbs=[{"label": translations.gettext("Home"), "url": None}],
                )
                shell_pages[language] = admin.templates.env.get_template(
                    "quite_admin/base.html"
                ).render(**demo_context)
                home_pages[language] = admin.templates.env.get_template(
                    "quite_admin/_home_content.html"
                ).render(**demo_context)
                tour_configs[language] = build_tour_config(
                    lambda path: "#" + path, language, "quite-admin-browser-demo-tour"
                )
                controls = admin.templates.env.get_template("quite_admin/_filter_controls.html")
                filter_buttons[language] = controls.make_module(demo_context).add_filter_button()
                table_pins[language] = {
                    slug: admin.templates.env.get_template("quite_admin/_table_pin.html").render(
                        resource=resource, t=translations.gettext
                    )
                    for slug, resource in resources.items()
                }
                schema_pages[language] = admin.templates.env.get_template(
                    "quite_admin/_schema_content.html"
                ).render(
                    graph=graph,
                    schema_messages=admin._schema_messages(translations),
                    t=translations.gettext,
                    tn=translations.ngettext,
                )
                history_periods[language] = admin.templates.env.get_template(
                    "quite_admin/_history_period.html"
                ).render(
                    history_filters=dict(date_mode="all", date="", date_from="", date_to=""),
                    history_today="",
                    history_period_label=translations.gettext("Any date"),
                    history_period_messages={
                        name: translations.gettext(name)
                        for name in (
                            "Previous month",
                            "Next month",
                            "Month",
                            "Year",
                            "Choose date",
                            "Date (UTC)",
                            "Date from (UTC)",
                            "Date to (UTC)",
                            "Invalid history date range.",
                        )
                    },
                    t=translations.gettext,
                )
            for path in (ROOT / "demo").iterdir():
                if path.is_file():
                    shutil.copyfile(path, output / path.name)
            for name in BUILTIN_ASSETS:
                shutil.copyfile(ROOT / "src/quite_admin/static" / name, output / name)
            (output / "theme.css").write_text(admin.theme.stylesheet())
            (output / "seed.json").write_text(
                json.dumps(
                    {
                        "version": __version__,
                        "title": admin.title,
                        "translations": RUSSIAN,
                        "messageAliases": MESSAGE_ALIASES,
                        "pickerMessages": admin._picker_messages(),
                        "formMessages": {
                            lang: {
                                name: Translator(lang).gettext(name)
                                for name in admin._form_messages()
                            }
                            for lang in ("en", "ru")
                        },
                        "filterMessages": {
                            lang: list_filters.messages(Translator(lang).gettext)
                            for lang in ("en", "ru")
                        },
                        "collections": collections,
                        "schemaPages": schema_pages,
                        "shellPages": shell_pages,
                        "homePages": home_pages,
                        "tourConfigs": tour_configs,
                        "tablePins": table_pins,
                        "filterButtons": filter_buttons,
                        "importForms": import_forms,
                        "importMessages": {
                            lang: admin._import_messages(Translator(lang).gettext)
                            for lang in ("en", "ru")
                        },
                        "importIcon": admin.templates.env.get_template(
                            "quite_admin/_icons.html"
                        ).module.import_icon(),
                        "aggregateIcon": admin.templates.env.get_template(
                            "quite_admin/_icons.html"
                        ).module.aggregate_icon(),
                        "historyPeriods": history_periods,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "build/docs/demo")
    args = parser.parse_args()
    asyncio.run(build(args.output))
    print(f"Standalone browser demo written to {args.output}")
