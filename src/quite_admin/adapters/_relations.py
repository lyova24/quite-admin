"""Shared validation and bounded reads for native relationship writes."""

from quite_admin.errors import Conflict


def validate_selections(adapter, relations, selections):
    available = {relation.name: relation for relation in relations}
    for name, keys in selections.items():
        if name in available:
            schema = adapter.describe(available[name].target)
            for key in keys:
                schema.validate_key(key)
    if set(selections) - available.keys():
        raise Conflict("Unknown relationship.")
    return available


def selection_batches(schema, keys, *, enabled):
    """Lock common scalar keys in a consistent order, below SQLite's bind limit.

    Readers still resolve unmatched keys individually. Database collations and
    codecs can identify a row whose stored key differs from the submitted value.
    """
    if not enabled or len(keys) < 2:
        return None, ()
    fields = schema.primary_keys
    if len(fields) != 1 or fields[0].kind not in {"integer", "uuid", "string"}:
        return None, ()
    field = fields[0]
    if not all(
        isinstance(key[field.name], field.python_type) and not isinstance(key[field.name], bool)
        for key in keys
    ):
        return None, ()
    values = sorted({key[field.name] for key in keys})
    return field.name, (values[i : i + 500] for i in range(0, len(values), 500))


def relation_changes(previous, selected, identity):
    """Only attach or detach changed records, using identities read from the database."""
    current = {identity(row) for row in previous}
    desired = {identity(row) for row in selected}
    removed = [row for row in previous if identity(row) not in desired]
    added = [row for row in selected if identity(row) not in current]
    return removed, added
