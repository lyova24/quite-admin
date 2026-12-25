"""Record forms, atomic writes and optimistic concurrency."""

from __future__ import annotations

import hashlib
import hmac
import inspect
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from itsdangerous import BadData
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from .._display import display_kind, display_value
from .._validation import validate_payload
from ..concurrency import CheckedAdapter, StaleRecord, WriteGuard, canonical
from ..config import FieldOptions
from ..errors import Conflict, NotFound, QueryTimeout, ValidationError
from ..operations import Operation, _operation, current_operation

if TYPE_CHECKING:
    from ..admin import Resource


class RecordViews:
    def _inline_fields(self, resource):
        visible = resource.options.visible_fields(resource.schema)
        listed = resource.options.list_fields
        listed = set(listed if listed is not None else [item.name for item in visible[:6]])
        configured = resource.options.list_editable
        writable = resource.options.writable_fields(resource.schema, False)
        return {
            name: item
            for name, item in writable.items()
            if name in listed
            and name not in resource.options.deferred_fields
            and name in resource.schema.by_name
            and (configured is None or name in configured)
            and item.kind not in {"binary", "unsupported", "password"}
            and not item.foreign_key
            and not resource.options.fields.get(name, FieldOptions()).template
            and resource.options.fields.get(name, FieldOptions()).display in {None, "text"}
            and resource.options.fields.get(name, FieldOptions()).url_template is None
        }

    async def _deferred_value(self, request):
        resource = await self._resource(request, "view")
        if not await self._allowed(request, resource, "list"):
            raise HTTPException(403, "Permission denied.")
        name = request.path_params["field"]
        visible = {field.name: field for field in resource.options.visible_fields(resource.schema)}
        if name not in resource.options.deferred_fields or name not in visible:
            raise NotFound("Record not found.")
        record = await self._record(resource, request.path_params["key"])
        value = record.get(name)
        return JSONResponse({"text": visible[name].format(value) if value is not None else "—"})

    async def _inline_edit(self, request):
        resource = await self._resource(request, "edit")
        request.state.quite_admin_activity = (
            resource.slug,
            "inline_edit" if request.method == "POST" else "view",
        )
        if not await self._allowed(request, resource, "list"):
            raise HTTPException(403, "Permission denied.")
        name = request.path_params["field"]
        field = self._inline_fields(resource).get(name)
        if field is None:
            raise HTTPException(403, "This field is not writable in the listing.")
        record = await self._record(resource, request.path_params["key"])
        if request.method == "POST":
            form = await self._form(request)
            if set(form) != {"__csrf", "__revision", name}:
                raise HTTPException(422, "Submit exactly one editable field.")
            try:
                changes = resource.options.parse_values(resource.schema, {name: form[name]}, False)
                changes, payload = validate_payload(resource.options.update_schema, changes)
                guard = (
                    self._write_guard(request, resource, form["__revision"], {})
                    if isinstance(resource.adapter, CheckedAdapter)
                    else None
                )
                key = resource.schema.parse_key(request.path_params["key"])

                async def execute():
                    return await self._save_record(
                        resource, changes, payload, {}, key=key, guard=guard
                    )

                record = await self._perform_write(
                    request, resource, "edit", record, changes, {}, key, execute
                )
                await self._logging.emit(
                    "info", "quite_admin.record_updated", collection=resource.slug, status_code=200
                )
            except ValidationError as exc:
                return JSONResponse(
                    {"errors": {k: self.gettext(v) for k, v in exc.errors.items()}}, status_code=422
                )
            except Conflict as exc:
                return JSONResponse(
                    {"errors": {"__all__": self.gettext(str(exc))}}, status_code=409
                )
        visible = resource.options.visible_fields(resource.schema)
        listed = resource.options.list_fields or tuple(item.name for item in visible[:6])
        listed = set(listed) - set(resource.options.deferred_fields)
        refresh_required = False
        try:
            related = await self._foreign_key_cells(
                request,
                resource,
                [item for item in visible if item.name in listed],
                [record],
            )
        except QueryTimeout:
            if request.method != "POST":
                raise
            # Only label lookup timed out. The edit has already committed.
            related = {}
            refresh_required = True
        return JSONResponse(
            {
                **({"refresh_required": True} if refresh_required else {}),
                "name": name,
                "label": field.label,
                "kind": field.kind,
                "multiline": field.multiline,
                "nullable": field.nullable,
                "choices": field.choices,
                "max_length": field.max_length,
                "value": field.format(record.get(name)),
                "raw_boolean": record.get(name) if field.kind == "boolean" else None,
                "csrf": self._csrf(request),
                "revision": self._revision_token(request, resource, record, []),
                "label_record": resource._row_formatter(
                    {item.name: item for item in visible}, deferred=resource.options.deferred_fields
                )(record).label,
                "cells": {
                    item.name: {
                        "text": self.gettext("True" if record[item.name] else "False")
                        if item.kind == "boolean" and record.get(item.name) is not None
                        else item.format(record.get(item.name))
                        if record.get(item.name) is not None
                        else "—",
                        "null": record.get(item.name) is None,
                        "kind": item.kind,
                        "boolean": record.get(item.name) is True,
                        **(
                            {
                                "related": related.get(resource.schema.record_key(record), {}).get(
                                    item.name
                                )
                            }
                            if item.foreign_key
                            else {}
                        ),
                        **(
                            {"display": display_value(resource, item, record.get(item.name))}
                            if display_kind(resource.options.fields.get(item.name, FieldOptions()))
                            != "text"
                            else {}
                        ),
                    }
                    for item in visible
                    if item.name in listed
                },
            }
        )

    async def _record(self, resource: Resource, token: str) -> dict[str, Any]:
        record = await self._read(
            resource.adapter.get, resource.model, resource.schema.parse_key(token)
        )
        if record is None:
            raise NotFound("Record not found.")
        return record

    async def _record_page(self, request: Request) -> Response:
        resource = await self._resource(
            request,
            "edit" if request.method == "POST" else "view",
            alternatives=() if request.method == "POST" else ("edit",),
        )
        return await self._edit_form(
            request,
            resource,
            creating=False,
            editable=await self._allowed(request, resource, "edit"),
        )

    async def _create(self, request: Request) -> Response:
        resource = await self._resource(request, "create")
        return await self._edit_form(request, resource, creating=True)

    async def _edit(self, request: Request) -> Response:
        resource = await self._resource(request, "edit")
        if request.method == "POST":
            return await self._edit_form(request, resource, creating=False)
        navigation = await self._return_context(request)
        return self._redirect(
            request,
            self._with_return(
                f"/models/{resource.slug}/{request.path_params['key']}",
                navigation[0] if navigation else None,
            ),
        )

    def _fingerprint(self, value):
        return hmac.new(
            self._revision_secret, canonical(value).encode(), hashlib.sha256
        ).hexdigest()

    def _revision_fields(self, resource):
        return tuple(f.name for f in resource.schema.fields if f.kind != "unsupported")

    def _revision_token(self, request, resource, record, editors):
        if not record or not isinstance(resource.adapter, CheckedAdapter):
            return ""
        return self._revision_signer.dumps(
            {
                "resource": resource.slug,
                "subject": request.state.identity.subject,
                "key": resource.schema.record_key(record),
                "record": self._fingerprint(
                    {name: record.get(name) for name in self._revision_fields(resource)}
                ),
                "relations": {
                    editor["relation"].name: self._fingerprint(sorted(editor["selected"]))
                    for editor in editors
                    if editor["editable"]
                },
            }
        )

    def _write_guard(self, request, resource, token, selections):
        try:
            if not token or len(token) > 65536:
                raise StaleRecord()
            data = self._revision_signer.loads(token, max_age=self._revision_max_age)
            if (
                data["resource"] != resource.slug
                or data["subject"] != request.state.identity.subject
                or data["key"] != request.path_params["key"]
                or set(selections) - data["relations"].keys()
            ):
                raise StaleRecord()
            return WriteGuard(
                data["record"],
                {name: data["relations"][name] for name in selections},
                self._revision_fields(resource),
                self._fingerprint,
            )
        except (BadData, KeyError, TypeError, AttributeError) as exc:
            raise StaleRecord() from exc

    async def _edit_form(
        self, request: Request, resource: Resource, *, creating: bool, editable: bool = True
    ) -> Response:
        drawer = (
            await self._drawer_editor(request, resource, editable)
            if request.headers.get("x-quite-admin-drawer") == "1"
            else None
        )
        navigation = await self._return_context(request)
        return_to = navigation[0] if navigation else None
        record = {} if creating else await self._record(resource, request.path_params["key"])
        editors = await self._relation_editors(
            request, resource, record, creating=creating, allow_edit=editable
        )
        history_editors = (
            tuple({**editor, "selected": tuple(editor["selected"])} for editor in editors)
            if self.history_enabled
            else ()
        )
        managed = frozenset(name for editor in editors for name in editor["relation"].source_fields)
        ordered = (
            resource.options.form_fields(resource.schema, creating)
            if editable
            else resource.options.visible_fields(resource.schema)
        )
        if not creating:
            selected = {item.name for item in ordered}
            ordered += tuple(
                item
                for item in resource.options.visible_fields(resource.schema)
                if item.name not in selected
            )
        fields = tuple(item for item in ordered if item.name not in managed)
        inputs = {item.name for item in resource.options.input_fields}
        writable = resource.options.writable_fields(resource.schema, creating) if editable else {}
        plain_text = {
            item.name: item
            for item in fields
            if not creating
            and item.name in writable
            and item.name not in inputs
            and item.kind == "string"
            and item.python_type is str
            and not (item.choices or item.parser or item.formatter)
            and not resource.options.fields.get(item.name, FieldOptions()).template
        }
        preserve_text = {
            name
            for name, item in plain_text.items()
            if isinstance(original := record.get(name), str)
            and ((item.nullable and original == "") or "\n" in original or "\r" in original)
        }
        values = {
            item.name: ""
            if item.name in inputs or item.kind == "password"
            else item.format(record.get(item.name))
            for item in fields
        }
        errors = {}
        defaults = {item.name for item in fields if creating and item.has_default}
        status = 200
        revision_token = self._revision_token(request, resource, record, editors)
        stale = False
        if request.method == "POST":
            if not editable:
                raise HTTPException(403, "You do not have permission to perform this action.")
            multi = frozenset(
                "__relation__" + editor["relation"].name
                for editor in editors
                if editor["editable"] and editor["multiple"]
            )
            form = await self._form(request, multi_fields=multi)
            if not creating:
                revision_token = str(form.get("__revision", ""))
            form = FormData(
                (name, value) for name, value in form.multi_items() if name != "__revision"
            )
            passwords = {item.name for item in fields if item.kind == "password"}
            values.update(
                {
                    name: str(value)
                    for name, value in form.items()
                    if name in values and name not in passwords
                }
            )
            defaults = {
                name.removeprefix("__default__")
                for name in form
                if name.startswith("__default__") and form[name] == "true"
            }
            try:
                selections, scalar = self._relation_selections(editors, form)
                # Browsers strip newlines in text inputs and submit CRLF for textareas.
                # Restore only an exact round trip of a native edit control. Direct
                # POSTs without a marker keep the usual empty-string-to-NULL rule.
                unchanged = {}
                for name, item in plain_text.items():
                    marker = "__preserve_text__" + name
                    if scalar.get(marker) != "true" or name not in scalar:
                        continue
                    del scalar[marker]
                    if name in preserve_text:
                        original = record[name]
                        lines = original.replace("\r\n", "\n").replace("\r", "\n")
                        if scalar[name] == lines.replace("\n", "\r\n" if item.multiline else ""):
                            scalar[name] = unchanged[name] = original
                changes = resource.options.parse_values(
                    resource.schema, scalar, creating, managed_fields=managed
                )
                changes.update(unchanged)
                changes, payload = validate_payload(
                    resource.options.create_schema if creating else resource.options.update_schema,
                    changes,
                )
                key = None if creating else resource.schema.parse_key(request.path_params["key"])

                guard = (
                    self._write_guard(request, resource, revision_token, selections)
                    if not creating and isinstance(resource.adapter, CheckedAdapter)
                    else None
                )

                async def execute():
                    return await self._save_record(
                        resource,
                        changes,
                        payload,
                        selections,
                        key=key,
                        guard=guard,
                        creating=creating,
                    )

                saved = await self._perform_write(
                    request,
                    resource,
                    "create" if creating else "edit",
                    record,
                    changes,
                    selections,
                    key,
                    execute,
                    relation_editors=history_editors,
                )
                await self._logging.emit(
                    "info",
                    "quite_admin.record_created" if creating else "quite_admin.record_updated",
                    collection=resource.slug,
                    status_code=200 if drawer else 303,
                )
                if drawer:
                    return await self._drawer_result(request, drawer, saved)
                if await self._allowed(request, resource, "view") or await self._allowed(
                    request, resource, "edit"
                ):
                    return self._redirect(
                        request,
                        self._with_return(
                            f"/models/{resource.slug}/" + resource.schema.record_key(saved),
                            return_to,
                        ),
                    )
                if return_to:
                    return RedirectResponse(return_to, status_code=303)
                return self._redirect(request, f"/models/{resource.slug}/")
            except ValidationError as exc:
                await self._logging.emit(
                    "debug",
                    "quite_admin.validation_failed",
                    collection=resource.slug,
                    status_code=422,
                )
                errors, status = exc.errors, 422
            except Conflict as exc:
                await self._logging.emit(
                    "warning",
                    "quite_admin.record_conflict",
                    collection=resource.slug,
                    status_code=409,
                )
                errors, status = {"__all__": str(exc)}, 409
                stale = isinstance(exc, StaleRecord)
        if request.method == "POST":
            await self._restore_relation_labels(editors)
        has_drawer = False
        for editor in editors:
            editor["label_counts"] = Counter(label for _, label in editor["choices"])
            if not drawer and editor["editable"]:
                has_drawer |= await self._drawer_controls(request, resource, editor)
        return await self._render(
            request,
            "quite_admin/form.html",
            relation_drawer=bool(drawer),
            trusted_scripts=(
                (("relations.js",) if any(item["editable"] for item in editors) else ())
                + (("values.js", "forms.js") if has_drawer else ())
                + (
                    ("forms.js",)
                    if editable
                    and any(
                        item.name in writable
                        and (
                            item.kind in {"json", "date", "datetime", "time", "boolean"}
                            or (creating and item.has_default)
                        )
                        for item in fields
                    )
                    else ()
                )
            ),
            form_messages=self._form_messages(),
            status=status,
            resource=resource,
            return_to=return_to,
            back_url=return_to or self._url(request, f"/models/{resource.slug}/"),
            back_label=navigation[1] if navigation else resource.label,
            fields=fields,
            values=values,
            errors=errors,
            defaults=defaults,
            preserve_text=preserve_text,
            creating=creating,
            writable=writable,
            relation_editors=editors,
            picker_messages=self._picker_messages(),
            revision_token=revision_token,
            stale=stale,
            editable=editable,
            record=record,
            can_delete=not (creating or drawer)
            and await self._allowed(request, resource, "delete"),
            form_action=self._navigation_url(
                request,
                f"/models/{resource.slug}/new"
                if creating
                else f"/models/{resource.slug}/{resource.schema.record_key(record)}",
                return_to,
            ),
            record_actions=[]
            if creating or drawer
            else [
                action
                for action in resource.options.actions
                if await self._action_allowed(request, resource, action)
            ],
        )

    async def _save_record(
        self, resource, values, payload, selections, *, key=None, guard=None, creating=False
    ):
        handler = resource.options.create_handler if creating else resource.options.update_handler
        if handler is not None:
            kwargs = {} if creating else {"guard": guard}
            saved = handler(current_operation(), payload, **kwargs)
            if inspect.isawaitable(saved):
                saved = await saved
            if isinstance(saved, Mapping):
                saved = {name: saved[name] for name in resource.schema.by_name if name in saved}
            else:
                saved = {item.name: getattr(saved, item.name) for item in resource.schema.fields}
            resource.schema.validate_key(
                {item.name: saved.get(item.name) for item in resource.schema.primary_keys}
            )
            return saved
        if guard is not None:
            return await resource.adapter.save_checked(
                resource.model, key, values, selections, guard=guard
            )
        if selections:
            return await resource.adapter.save_relations(
                resource.model, values, selections, key=key
            )
        if creating:
            return await resource.adapter.create(resource.model, values)
        return await resource.adapter.update(resource.model, key, values)

    async def _perform_write(
        self,
        request,
        resource,
        action,
        record,
        values,
        relations,
        key,
        execute,
        *,
        relation_editors=(),
    ):
        def snapshot(value):
            return MappingProxyType(deepcopy(dict(value)))

        operation = Operation(
            request=request,
            identity=request.state.identity,
            collection=resource.slug,
            model=resource.model,
            action=action,
            key=snapshot(key) if key is not None else None,
            values=snapshot(values),
            record=snapshot(record),
            relations=MappingProxyType(
                {name: tuple(snapshot(item) for item in keys) for name, keys in relations.items()}
            ),
        )
        token = _operation.set(operation)
        try:
            if self.hooks.before_write is not None:
                result = self.hooks.before_write(operation)
                if inspect.isawaitable(result):
                    await result
            saved = execute()
            if inspect.isawaitable(saved):
                saved = await saved
            request.state.quite_admin_committed = True
            if self.history_enabled:
                try:
                    await self._capture_activity_details(
                        request,
                        resource,
                        action,
                        operation.record,
                        saved,
                        key,
                        relations,
                        relation_editors,
                    )
                except Exception as exc:
                    await self._logging.emit(
                        "warning",
                        "quite_admin.activity_details_failed",
                        error_type=type(exc).__name__,
                    )
            if self.hooks.after_write is not None:
                try:
                    result = self.hooks.after_write(
                        operation, snapshot(saved) if saved is not None else None
                    )
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:
                    await self._logging.emit(
                        "warning",
                        "quite_admin.after_write_failed",
                        collection=resource.slug,
                        operation=action,
                        error_type=type(exc).__name__,
                    )
            return saved
        finally:
            _operation.reset(token)

    async def _action_allowed(self, request, resource, action):
        if not await self._allowed(request, resource, action.required_permission):
            return False
        return await self._permission_allowed(
            request, action.permission, action.required_permission
        )

    async def _record_action(self, request):
        await self._identity(request)
        resource = (await self._request_resources(request)).get(request.path_params["slug"])
        if resource is None:
            raise NotFound("Table not found.")
        action = next(
            (
                action
                for action in resource.options.actions
                if action.slug == request.path_params["action"]
            ),
            None,
        )
        if action is None:
            raise NotFound("Action not found.")
        request.state.quite_admin_activity = (resource.slug, "action:" + action.slug)
        if not await self._action_allowed(request, resource, action):
            raise HTTPException(403, "You do not have permission to perform this action.")
        await self._form(request)
        key = resource.schema.parse_key(request.path_params["key"])
        record = await self._record(resource, request.path_params["key"])
        await self._perform_write(
            request,
            resource,
            "action:" + action.slug,
            record,
            {},
            {},
            key,
            lambda: action.handler(_operation.get()),
        )
        await self._logging.emit(
            "info",
            "quite_admin.record_action",
            collection=resource.slug,
            operation=action.slug,
            status_code=303,
        )
        navigation = await self._return_context(request)
        return self._redirect(
            request,
            self._with_return(
                f"/models/{resource.slug}/{request.path_params['key']}",
                navigation[0] if navigation else None,
            ),
        )

    async def _delete(self, request: Request) -> Response:
        resource = await self._resource(request, "delete")
        navigation = await self._return_context(request)
        return_to = navigation[0] if navigation else None
        token = request.path_params["key"]
        record = await self._record(resource, token)
        if request.method == "POST":
            await self._form(request)
            key = resource.schema.parse_key(token)
            await self._perform_write(
                request,
                resource,
                "delete",
                record,
                {},
                {},
                key,
                lambda: resource.adapter.delete(resource.model, key),
            )
            await self._logging.emit(
                "info", "quite_admin.record_deleted", collection=resource.slug, status_code=303
            )
            return RedirectResponse(
                return_to or self._url(request, f"/models/{resource.slug}/"), status_code=303
            )
        return await self._render(
            request,
            "quite_admin/delete.html",
            resource=resource,
            record=record,
            return_to=return_to,
            back_url=return_to or self._url(request, f"/models/{resource.slug}/"),
            back_label=navigation[1] if navigation else resource.label,
        )
