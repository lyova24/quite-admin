"""On-demand summaries use a listing's filters, never its pagination or projection."""

from __future__ import annotations

from decimal import Decimal
from urllib.parse import urlencode

from starlette.exceptions import HTTPException

from .. import filters
from ..aggregates import GROUP_LIMIT, aggregate_reader

_LIST_PARAMS = {"q", "sort", "direction", "limit", "page", "before", "after"}
_INVALID = "Invalid summary options."


def _list_param(name):
    return name in _LIST_PARAMS or name.startswith(("f.", "r."))


def _number(value, *, average=False):
    if value is None:
        return "—"
    if isinstance(value, int):
        return str(value)
    number = Decimal(str(value))
    if not number.is_finite():
        raise OverflowError()
    text = format(number, ".6f" if average else "f")
    if average and number and not Decimal(text):
        # A nonzero mean smaller than the display precision is still meaningful.
        return format(number, ".6g")
    return text.rstrip("0").rstrip(".") if "." in text else text


class AggregateViews:
    @staticmethod
    def _summary_reader(resource):
        options = resource.options
        if not (options.aggregate_fields or options.group_by_fields):
            return None
        return aggregate_reader(resource.adapter)

    def _summary_link(self, request, resource):
        if self._summary_reader(resource) is None:
            return None
        params = [(k, v) for k, v in request.query_params.multi_items() if _list_param(k)]
        path = self._url(request, f"/models/{resource.slug}/actions/aggregate")
        return path + ("?" + urlencode(params) if params else "")

    def _group_label(self, field, value):
        if value is None:
            return "NULL"
        if value == "":
            return self.gettext("Empty string")
        if field.kind == "boolean":
            return self.gettext("True" if value else "False")
        return field.format(value)

    async def _aggregate(self, request):
        resource = await self._resource(request, "list")
        read = self._summary_reader(resource)
        if read is None or not await self._allowed(request, resource, "view"):
            raise HTTPException(403, "Permission denied.")
        params = request.query_params
        if any(
            len(params.getlist(name)) != 1
            or (not _list_param(name) and name not in {"field", "group_by"})
            for name in params
        ):
            raise HTTPException(400, _INVALID)
        metrics = resource.options.aggregate_fields
        groups = resource.options.group_by_fields
        field = params.get("field", metrics[0] if metrics else "")
        group = params.get("group_by", "")
        if (field and field not in metrics) or (group and group not in groups):
            raise HTTPException(400, _INVALID)

        fields = resource.options.visible_fields(resource.schema)
        visible = {item.name: item for item in fields}
        selection, _, _, errors, active = await self._list_selection(request, resource, fields)
        if errors or (selection.search and not selection.search_fields):
            raise HTTPException(422, "Correct the filters before calculating the summary.")
        criteria = [self.gettext("Search") + " · " + selection.search] if selection.search else []
        _, chips = filters.presentation((), (), active, self.gettext)
        criteria.extend(item["label"] for item in chips)
        headings = [visible[group].label] if group else []
        headings.append(self.gettext("Rows"))
        if field:
            headings.extend(
                self.gettext(key)
                for key in ("With a value", "Sum", "Average", "Minimum", "Maximum")
            )
        values = []
        try:
            rows = await self._read(
                read, resource.model, selection, field=field or None, group_by=group or None
            )
            for row in rows[:GROUP_LIMIT]:
                cells = [self._group_label(visible[group], row.group)] if group else []
                cells.append(str(row.count))
                if field:
                    cells.extend(
                        (
                            str(row.non_null),
                            _number(row.sum),
                            _number(row.avg, average=True),
                            _number(row.min),
                            _number(row.max),
                        )
                    )
                values.append(cells)
        except OverflowError as exc:
            raise HTTPException(422, "The total is too large. Narrow the filters.") from exc

        original = [(k, v) for k, v in params.multi_items() if _list_param(k)]
        base = self._url(request, f"/models/{resource.slug}/")
        return await self._render(
            request,
            "quite_admin/aggregate.html",
            resource=resource,
            criteria=criteria,
            summary_url=base + "actions/aggregate",
            selection_params=original,
            back_url=base + ("?" + urlencode(original) if original else ""),
            aggregate_fields=[visible[name] for name in metrics],
            group_fields=[visible[name] for name in groups],
            selected_field=field,
            selected_group=group,
            metric_label=visible[field].label if field else self.gettext("Row count only"),
            group_label=visible[group].label if group else self.gettext("No grouping"),
            headings=headings,
            values=values,
            truncated=len(rows) > GROUP_LIMIT,
        )
