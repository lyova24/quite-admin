# Support another ORM

Implement `quite_admin.adapters.base.Adapter` for an ORM, a document database or an
application repository. No inheritance from a library class is required.

```python
class MyAdapter:
    def discover(self): ...                         # Iterable of existing models; may be async
    def describe(self, model): ...                  # ModelSchema containing Field metadata
    async def list(self, model, query): ...          # RecordPage
    async def get(self, model, key): ...             # dict | None
    async def create(self, model, values): ...       # dict
    async def update(self, model, key, values): ...  # dict
    async def delete(self, model, key): ...          # None
```

## Return scalar data

`describe()` returns a `ModelSchema` and `Field` metadata, not a duplicate ORM or DTO model.
CRUD operations return scalar mappings instead of objects with lazy relationships.
`key` is a dictionary, which supports composite primary keys.

`Query` contains pagination, sorting, text search, typed AND filters and optional
scalar-column projection. Call `query.validate(schema)` before data access.
`RecordPage` contains records and the total matching count.
Discovery may be asynchronous if it performs I/O; synchronous discovery should only inspect metadata.

## Own the persistence rules

An adapter owns transactions, rollback, model-level validation, tenant scopes and session lifecycle.
Run a complete synchronous unit of work in one worker thread.
Never share an ORM session between requests.

Translate expected failures into `Conflict`, `NotFound` or `ValidationError` from
`quite_admin.errors`. The core handles authentication, CSRF, operation permissions,
field allowlists, scalar conversion and rendering.

For soft-delete rules, tenant isolation or service-layer invariants, an adapter that calls
your application service is the appropriate integration point.

## Register the adapter

```python
admin.add_adapter(my_adapter)
# Or disable discovery and register selected existing models:
# admin.add_adapter(my_adapter, discover=False)
# admin.register(User, adapter=my_adapter)
```

The source checkout contains a dependency-free adapter example in `tests/test_integration.py`.
See [architecture](architecture.md) for the request and transaction boundaries.

## Filters and columns

```python
from decimal import Decimal
from quite_admin import Filter, Query

query = Query(
    filters=(Filter("active", "eq", True), Filter("price", "gte", Decimal("10.00"))),
    order_by="price", columns=("id", "name", "price"), limit=25,
)
result = await adapter.list(Product, query)
```

Values use the field's Python type, including UUID, date and enum objects. Operators:
`eq`, `lt`, `lte`, `gt`, `gte`, `in`, `is_null`. Up to 50 filters combine with AND;
`in` accepts up to 1,000 values, and an empty sequence matches nothing. For NULL use
`Filter("note", "is_null", True)`. JSON/binary/unknown fields support only `is_null`.
No raw SQL or arbitrary lookup operators are accepted.

`total` counts matches before pagination. Sorting appends primary-key tie breakers.
Projection returns exactly the requested scalar keys; include PK fields when records
must remain addressable. Built-in adapters also restrict the database SELECT; custom adapters must honor the returned projection.
Relationship queries follow the same contract. The HTML list does not expose a
filter-expression or projection query language.

The original API-1 operators above remain the default for custom adapters. To expose
extended conditions, advertise `supported_filter_operators` as a set of implemented
operators. Built-ins use `quite_admin.schema.FILTER_OPERATORS`, which also includes
`ne`, `icontains`, `not_icontains`, `istartswith`, `iendswith`. Partial text matches
ignore case and escape `%`, `_`, `!` literally; negative comparisons exclude NULL.
Only advertise operators your `list()` actually implements. HTML-only **Between**,
**On date** and empty-text controls translate into these ordinary typed predicates.

Optionally set `supports_key_search = True` after implementing `Query.search_key`:
when present, combine `(visible text search OR exact complete primary-key match)`
inside the normal AND filters, before counting and pagination. Validate the complete
key and its Python types. This lets relationship lookup find numeric/UUID IDs even
when `search_fields` contains only names. Without the flag, lookup keeps text search
only. `DelegatingAdapter` forwards both capability declarations to its reader.
Neither capability changes the required API-1 protocol.

## Selection summaries {#aggregate-adapter}

To support [selection summaries](filters.md#selection-summary), implement the optional
`AggregateAdapter` protocol. The required `Adapter` methods stay unchanged.

```python
from quite_admin import AggregateAdapter, AggregateRow
from quite_admin.aggregates import GROUP_LIMIT

async def aggregate(self, model, query, *, field=None, group_by=None) -> list[AggregateRow]:
    ...
```

Validate the query and column names against the schema. Apply the same row access
rules, search, scalar and relationship filters as `list()`. Ignore its pagination,
projection and sorting. A wrapper that restricts `list()` must explicitly implement
`aggregate()` with the same restrictions.

Return `AggregateRow(count, non_null=None, sum=None, avg=None, min=None, max=None, group=None)`
for each group. Use `COUNT(*)` for `count`. When `field` is set, also compute
`COUNT(field)` and the four numeric aggregates, ignoring NULL. With no non-null
values, return `non_null=0` and leave the numeric aggregates at `None`.

Without grouping return a single row, even for zero matches. When grouping, return
the group value in `group` and order by `COUNT(*) DESC`, then by the group column
ascending. Return up to `GROUP_LIMIT + 1` rows, or an empty list for zero matches.
The extra row tells the UI there are more than `GROUP_LIMIT` (50) groups.

## Application services

`DelegatingAdapter` reuses discovery, metadata and reads. Override every write that
needs business rules:

```python
from quite_admin import DelegatingAdapter

class ProductAdminAdapter(DelegatingAdapter):
    def __init__(self, reader, service):
        super().__init__(reader)
        self.service = service

    async def create(self, model, values):
        return await self.service.create_product(values)

    async def update(self, model, key, values):
        return await self.service.update_product(key, values)

    async def delete(self, model, key):
        await self.service.delete_product(key)

adapter = ProductAdminAdapter(native_adapter, product_service)
admin.add_adapter(adapter, discover=False)
admin.register(Product, adapter=adapter)
```

The service owns validation, transactions and rollback, returns scalar mappings and can
raise public adapter errors. Unoverridden writes still use the delegate. Register the
wrapper instead of discovering the same models again through the native adapter.
Optional `RelationAdapter` methods are **not** forwarded automatically: that could bypass
the overridden `update()`. Implement all three explicitly when the service can save
fields and relationships atomically.

Count-free `list_window` reads are forwarded when the delegate supports `WindowAdapter`
and the subclass inherits the normal `list()` method. A reader without cursor support
stays outside that optional protocol. If a subclass overrides `list()` (for example,
tenant filtering), it must implement `list_window()` explicitly with the same read
policy; automatic forwarding would bypass it. Relationship and checked writes still
require explicit implementations and are never forwarded by this convenience.

For [numbered pages without a total](configuration.md#large-collections-and-query-deadlines),
implement the optional async method `list_slice(model, query)` on your concrete adapter.
Apply the same access policy, filters, projection, stable ordering and offset as `list`.
Read up to `query.limit + 1` rows and return
`RecordWindow(rows[:query.limit], len(rows) > query.limit, query.offset > 0)` from
`quite_admin.pagination`. Cursor keys stay empty. `DelegatingAdapter` forwards this
capability when its reader supports it and its own `list` is unchanged. If you override
`list`, implement `list_slice` explicitly. Without this method, `show_total=False` on
offset pages returns HTTP 400. The default `list` contract still requires an exact total.

## Compatibility contract

`ADAPTER_API_VERSION` is `1`. Structural adapters need no version attribute or base class.
Required protocol methods stay separate from optional relationship support. Changing
required methods/signatures requires a protocol version change and a documented breaking
package release. Before 1.0, breaking changes increase the package MINOR version.

The common suite is `tests/test_adapters.py`, `tests/test_adapter_safety.py` and
`tests/test_relations.py`. It runs across six adapter modes and the dedicated server
matrix. See [actual verification and limits](data-safety.md).

## Concurrent edits

`CheckedAdapter` is an optional structural protocol; the required `Adapter` API stays
at version 1. All built-in adapters implement it. Add this method to a custom adapter
when its service can enforce edit preconditions in the same transaction as the write:

```python
async def save_checked(self, model, key, values, selections, *, guard):
    # One transaction: lock the record and relevant relation membership first.
    # Return mappings with the same scalar types as get().
    async with self.service.edit_transaction(model, key) as edit:
        guard.check_record(await edit.read_locked())
        for name in selections:
            rows = await edit.read_relation_locked(name)
            schema = self.describe(self.relation_target(model, name))
            guard.check_relation(name, [schema.record_key(row) for row in rows])
        return await edit.save(values, selections)
```

The application supplies `edit_transaction` and its methods. The adapter's
`relation_target(model, name)` helper looks up the target model for a relationship.
`guard` is a public `WriteGuard`. A failed check raises
`quite_admin.concurrency.StaleRecord` (a `Conflict`); rollback the whole operation.
Reading and checking before a separate update is insufficient: another writer could
change the record between them. A row lock, serialized transaction or equivalent
atomic compare-and-swap is required. Native adapters lock the parent and current
related rows; SQLite uses a write transaction before reading.

`DelegatingAdapter` does not forward `save_checked` automatically, since doing so could
bypass a service's write policy. Implement it explicitly with service transactions.
Adapters without this optional method continue to work, with their existing
concurrency policy. Direct calls to `update()` / `save_relations()` are unconditional;
only `save_checked()` enforces the supplied guard. Deletes and actions have their
own application policy. No persistent version history is maintained: changes that
return exactly to the original values cannot be distinguished from an unchanged row.

## Relationship filters

`Query.related` contains `RelatedFilter(relation, key)` objects, combined with AND.
All built-in adapters advertise `supports_related_filters = True` and implement
these filters in `list()` before total counting, ordering, offset and projection.
Relationship filters do not apply to `related()` queries. Custom adapters opt in
explicitly by setting this capability and implementing the same semantics. Without
it, the HTML list offers scalar filters only. `DelegatingAdapter` does not advertise
this capability by default.

Validate with `query.validate(schema, related_schemas={name: target_schema, ...})`.
It requires known relationship names and complete, typed non-null target keys,
at most ten unique relationships. The default `query.validate(schema)` rejects
nonempty `related`, preventing accidental silently ignored conditions. Use EXISTS
or equivalent storage logic to avoid duplicate rows and inflated totals.
