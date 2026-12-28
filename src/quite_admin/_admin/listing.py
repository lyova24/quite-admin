"""Filtered listings and signed pagination cursors."""

from __future__ import annotations

from dataclasses import replace
from functools import cache
from typing import Any
from urllib.parse import quote, urlencode

from itsdangerous import BadData
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from .. import filters as list_filters
from ..errors import NotFound, QueryTimeout
from ..pagination import RecordWindow, WindowAdapter, slice_reader
from ..schema import Query, RecordPage, RelatedFilter


class ListingViews:
    async def _list(self, request: Request) -> Response:
        resource = await self._resource(request, "list")
        cursor_mode = resource.options.pagination == "cursor"
        simple = not cursor_mode and not resource.options.show_total
        deferred = resource.options.deferred_fields
        try:
            page = max(1, int(request.query_params.get("page", "1")))
            limit = min(100, max(1, int(request.query_params.get("limit", "25"))))
            if page > 10**7:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(400, "Invalid pagination.") from exc
        fields = resource.options.visible_fields(resource.schema)
        visible = {item.name: item for item in fields}
        selected = resource.options.list_fields
        columns = (
            tuple(visible[name] for name in selected if name in visible)
            if selected is not None
            else fields[:6]
        )
        order = request.query_params.get("sort")
        if order is not None and order not in visible:
            raise HTTPException(400, "Invalid sort field.")
        cursor_sortable = {resource.schema.primary_keys[0].name}
        if getattr(resource.adapter, "supports_window_sorting", False):
            cursor_sortable = {
                item.name
                for item in fields
                if item.kind not in {"json", "binary", "unsupported", "password"}
            }
        cursor_sortable.difference_update(deferred)
        if cursor_mode and (page != 1 or order is not None and order not in cursor_sortable):
            raise HTTPException(
                400, "Cursor pagination requires a supported sort field and no page number."
            )
        (
            selection,
            filter_fields,
            relation_filters,
            filter_errors,
            active,
        ) = await self._list_selection(request, resource, fields)
        if not filter_errors and any(
            not value and name.startswith(("f.", "r."))
            for name, value in request.query_params.items()
        ):
            params = request.query_params.__class__(
                [
                    (name, value)
                    for name, value in request.query_params.multi_items()
                    if value or not name.startswith(("f.", "r."))
                ]
            )
            return self._redirect(request, f"/models/{resource.slug}/?{params}")
        query = replace(
            selection,
            offset=0 if cursor_mode else (page - 1) * limit,
            limit=limit,
            order_by=order,
            descending=request.query_params.get("direction") == "desc",
            columns=resource._projection(
                [item.name for item in columns if item.name not in deferred]
                + ([order] if cursor_mode and order else []),
                deferred=deferred,
            ),
        )
        if "export" in request.query_params:
            if filter_errors:
                raise HTTPException(422, "Correct the filters before exporting.")
            return await self._export(request, resource, query)
        base = self._url(request, f"/models/{resource.slug}/")
        window = after = before = None
        if filter_errors:
            result = RecordWindow([], False, False) if simple else RecordPage([], 0)
        else:
            if cursor_mode:
                if not isinstance(resource.adapter, WindowAdapter):
                    raise HTTPException(400, "This adapter does not support cursor pagination.")
                after, before = self._window_boundaries(request, resource)
                read = resource.adapter.list_window
                boundaries = {"after": after, "before": before}
            else:
                if "after" in request.query_params or "before" in request.query_params:
                    raise HTTPException(400, "Cursor parameters require cursor pagination.")
                read = slice_reader(resource.adapter) if simple else resource.adapter.list
                if read is None:
                    raise HTTPException(400, "This adapter requires page totals.")
                boundaries = {}
            try:
                result = await self._read(read, resource.model, query, **boundaries)
            except QueryTimeout:
                if order:
                    # Offer a fresh first page without retrying an expensive read.
                    params = urlencode(
                        [
                            (key, value)
                            for key, value in request.query_params.items()
                            if key in {"q", "limit"} or key.startswith(("f.", "r."))
                        ]
                    )
                    request.state.quite_admin_unsorted_url = base + ("?" + params if params else "")
                raise
            if cursor_mode:
                window = result
        return_to = base + ("?" + str(request.query_params) if request.query_params else "")

        def query_url(**updates: Any) -> str:
            if cursor_mode and any(name not in {"after", "before", "page"} for name in updates):
                updates.setdefault("after", None)
                updates.setdefault("before", None)
            params = [
                (key, value)
                for key, value in request.query_params.multi_items()
                if key not in updates and (value or not key.startswith(("f.", "r.")))
            ]
            params.extend((key, value) for key, value in updates.items() if value is not None)
            return base + ("?" + str(request.query_params.__class__(params)) if params else "")

        # A delete or edit can empty the page a record links back to. Preserve
        # the selection, but restart cursor traversal without an extra COUNT.
        if not result.records and not filter_errors:
            if after is not None or before is not None:
                return RedirectResponse(
                    query_url(after=None, before=None, page=None), status_code=303
                )
            if simple and page > 1:
                return RedirectResponse(query_url(page=1), status_code=303)
            if not cursor_mode and page > 1 and query.offset >= result.total:
                last = max(1, (result.total + limit - 1) // limit)
                return RedirectResponse(query_url(page=last), status_code=303)
        permissions = {
            action: await self._allowed(request, resource, action)
            for action in ("view", "create", "edit", "delete")
        }
        clear = {item["parameter"]: None for item in active}
        clear.update(q=None, page=1)
        filter_descriptors, active = list_filters.presentation(
            filter_fields, relation_filters, active, self.gettext, list_filters.supported(resource)
        )
        for item in active:
            item["remove_url"] = query_url(**{**dict.fromkeys(item["parameters"]), "page": 1})

        filter_parameters = list_filters.parameters(
            filter_fields, list_filters.supported(resource), request.query_params
        )
        filters_by_field = {}
        for name, pair in filter_parameters.items():
            filters_by_field.setdefault(pair[0].name, []).append((name, pair))

        @cache
        def encoded_field(name):
            return quote(name, safe="")

        def inline_endpoint(record, name, key=None):
            # Existing custom templates can still pass just the record and field.
            if key is None:
                key = resource.schema.record_key(record)
            return f"{base}{key}/inline/{encoded_field(name)}"

        row_keys = tuple(resource.schema.record_key(record) for record in result.records)
        export_columns = []
        if permissions["view"]:
            export_columns = await self._export_columns(request, resource)
        inline_fields = self._inline_fields(resource) if permissions["edit"] else {}
        bulk_actions = await self._bulk_choices(request, resource)
        return await self._render(
            request,
            "quite_admin/list.html",
            listing_page=True,
            simple=simple,
            deferred_endpoint=lambda key, name: f"{base}{key}/field/{encoded_field(name)}",
            list_fragment=(
                resource.options.partial_navigation
                and request.headers.get("X-Quite-Admin-List") == "1"
            ),
            return_to=return_to,
            inline_fields=inline_fields,
            row_keys=row_keys,
            foreign_key_cells=await self._foreign_key_cells(
                request, resource, columns, result.records, row_keys=row_keys, return_to=return_to
            ),
            aggregate_url=self._summary_link(request, resource)
            if permissions["view"] and not filter_errors
            else None,
            bulk_actions=bulk_actions,
            can_import=permissions["edit"]
            and permissions["view"]
            and self._import_enabled(resource),
            bulk_all=self._job_enabled(resource),
            inline_endpoint=inline_endpoint,
            display_row=resource._row_formatter(visible, deferred=deferred),
            form_messages=self._form_messages(),
            export_columns=export_columns,
            export_params=[
                (key, value)
                for key, value in request.query_params.multi_items()
                if key not in {"page", "export", "columns", "after", "before"}
            ],
            status=422 if filter_errors else 200,
            trusted_scripts=("listing.js",)
            + (("forms.js",) if inline_fields or filter_descriptors else ())
            + (("filters.js",) if filter_descriptors else ())
            + (("inline.js",) if inline_fields else ())
            + (("list-navigation.js",) if resource.options.partial_navigation else ()),
            filter_descriptors=filter_descriptors,
            filter_messages=list_filters.messages(self.gettext),
            filter_errors_json={key: self.gettext(value) for key, value in filter_errors.items()},
            filter_fields=filter_fields,
            filter_parameters=filter_parameters,
            filters_by_field=filters_by_field,
            filter_values=dict(request.query_params),
            filter_errors=filter_errors,
            active_filters=active,
            clear_filters_url=query_url(**clear),
            relation_filters=relation_filters,
            picker_messages=self._picker_messages(),
            resource=resource,
            columns=columns,
            result=result,
            cursor_mode=cursor_mode,
            cursor_sortable=cursor_sortable,
            cursor_next_url=query_url(
                after=self._window_token(request, resource, window.next_key), before=None, page=None
            )
            if window and window.next_key is not None
            else None,
            cursor_previous_url=query_url(
                before=self._window_token(request, resource, window.previous_key),
                after=None,
                page=None,
            )
            if window and window.previous_key is not None
            else None,
            page_number=page,
            limit=limit,
            query=query,
            query_url=query_url,
            permissions=permissions,
        )

    async def _list_selection(self, request, resource, fields):
        """Share precisely the same search and typed filters with full-selection actions."""
        visible = {item.name for item in fields}
        search = request.query_params.get("q", "")[:500]
        search_fields = resource.options.search_fields
        if search_fields is None:
            search_fields = tuple(item.name for item in fields if item.kind == "string")
        search_fields = tuple(name for name in search_fields if name in visible)
        filter_fields = list_filters.controls(resource)
        try:
            filters, filter_errors, active = list_filters.parse(
                resource, filter_fields, request.query_params
            )
        except ValueError as exc:
            raise HTTPException(400, "Invalid filter.") from exc
        relation_filters = await self._list_relation_filters(request, resource)
        related = []
        allowed_relations = {"r." + item["relation"].name: item for item in relation_filters}
        for name, token in request.query_params.items():
            if not name.startswith("r."):
                continue
            if name not in allowed_relations or len(request.query_params.getlist(name)) != 1:
                raise HTTPException(400, "Invalid filter.")
            if not token:
                continue
            editor = allowed_relations[name]
            try:
                selected_record = await self._record(editor["target"], token)
                label = editor["target"].record_label(selected_record)
                editor["selected"] = [token]
                editor["choices"] = [(token, label)]
                related.append(
                    RelatedFilter(editor["relation"].name, editor["target"].schema.parse_key(token))
                )
                active.append(
                    {
                        "parameter": name,
                        "value": token,
                        "label": editor["relation"].label + ": " + label,
                    }
                )
            except NotFound as exc:
                raise HTTPException(400, "Invalid filter.") from exc
        if len(related) > 10:
            filter_errors["__all__"] = "At most 10 relationship filters are supported."
        query = Query(
            search=search, search_fields=search_fields, filters=filters, related=tuple(related)
        )
        return query, filter_fields, relation_filters, filter_errors, active

    def _window_shape(self, request):
        return self._fingerprint(
            sorted(
                (name, value)
                for name, value in request.query_params.multi_items()
                if name not in {"after", "before", "page", "export", "columns"}
            )
        )

    def _window_token(self, request, resource, key):
        order = request.query_params.get("sort")
        return self._cursor_signer.dumps(
            {
                "collection": resource.slug,
                "subject": request.state.identity.subject,
                "shape": self._window_shape(request),
                "key": resource.schema.record_key(dict(key)),
                "sort": {
                    order: None
                    if key[order] is None
                    else resource.schema.by_name[order].format(key[order])
                }
                if order and order not in {item.name for item in resource.schema.primary_keys}
                else {},
            }
        )

    def _window_boundaries(self, request, resource):
        result = []
        for name in ("after", "before"):
            values = request.query_params.getlist(name)
            if len(values) > 1:
                raise HTTPException(400, "Invalid pagination cursor.")
            if not values or not values[0]:
                result.append(None)
                continue
            try:
                if len(values[0]) > 16384:
                    raise ValueError
                data = self._cursor_signer.loads(values[0], max_age=self._revision_max_age)
                if (
                    data["collection"] != resource.slug
                    or data["subject"] != request.state.identity.subject
                    or data["shape"] != self._window_shape(request)
                ):
                    raise ValueError
                boundary = resource.schema.parse_key(data["key"])
                order = request.query_params.get("sort")
                if order and order not in boundary:
                    field = resource.schema.by_name[order]
                    value = data["sort"][order]
                    boundary[order] = (
                        value
                        if value is None or (value == "" and field.kind == "string")
                        else field.parse(value)
                    )
                result.append(boundary)
            except (BadData, KeyError, TypeError, ValueError, NotFound) as exc:
                raise HTTPException(400, "Invalid pagination cursor.") from exc
        if all(boundary is not None for boundary in result):
            raise HTTPException(400, "Choose either after or before.")
        return tuple(result)
