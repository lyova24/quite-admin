# Operations and extensions

`Field`, `ModelSchema`, `Query` and `Relation` describe data without HTML dependencies.
Configure controls with `FieldOptions`, add [pages and templates](custom-pages.md),
or wrap reads with a [service adapter](custom-adapters.md).

## Write lifecycle

1. Revalidate identity and authorize the table action.
2. Validate CSRF, writable fields, scalar types and relationship selections.
3. Call `OperationHooks.before_write` with a snapshot of the operation.
4. Execute one atomic adapter/service write; errors roll it back.
5. Call `OperationHooks.after_write` after commit, then log safe metadata and redirect.

```python
from quite_admin import OperationHooks, current_operation
from quite_admin.errors import ValidationError

async def validate(operation):
    if operation.values.get("stock", 0) < 0:
        raise ValidationError({"stock": "Stock cannot be negative."})

async def notify(operation, saved):
    await notifications.admin_change(operation.collection, operation.action)

admin = Admin(
    auth=auth_backend, secret_key=session_secret,
    hooks=OperationHooks(before_write=validate, after_write=notify),
)
```

Hooks may be sync or async. Sync hooks must not perform blocking I/O. They run for
create, edit (including relationships), delete and custom record actions. `Operation`
contains request, current identity, table, model, action, typed key, values,
relationship keys and the previous record. Mappings are copied snapshots with read-only
top levels; changing nested snapshot values cannot change the pending write.
Hooks do not mutate form values; use a field parser or service for transformations.

`current_operation()` returns this context inside services and native ORM hooks,
including synchronous adapter workers. It returns `None` outside admin writes and is
reset on failure. Do not retain the request or operation beyond its request lifetime.

The before hook runs **outside** the adapter transaction and sees a potentially stale
record. Critical invariants and row authorization must be enforced inside the service's
transaction. After hooks are notifications: failure emits `quite_admin.after_write_failed`
with safe metadata and does not turn a committed write into a failed response. For a
durable audit, write an audit row/outbox inside the adapter/service transaction. There is
no built-in durable audit store. Callback exception messages and record values are not logged.

## Per-model services and form schemas

Keep the native adapter and attach business creation to the model's normal options:

```python
async def create_link(operation, payload):
    user = await users.get(operation.identity.subject)
    return await links.create(payload, user=user)

admin.register(Link, options=ModelOptions(
    create_fields=("long_url", "organization_id"),
    create_schema=LinkCreate,
    create_handler=create_link,
    update_schema=LinkUpdate,
))
```

`create_handler(operation, payload)` replaces creation for this model only. Other
models and unconfigured operations keep native adapter behavior. The payload is an
ordinary dictionary unless `create_schema` is set; then it is the validated Pydantic
model. Handlers can return a scalar mapping or an ORM instance with loaded scalar
attributes. Only fields in the adapter schema reach redirects, history and after hooks.
Return the complete persisted record, including generated/default values and its key.

Install `quite-admin[pydantic]` to opt into Pydantic 2 `create_schema` / `update_schema`.
Existing FastAPI installations already include Pydantic. Schemas validate after CSRF,
permissions and scalar field allowlists, before lifecycle hooks and persistence. Field
errors appear in the form; model-level errors appear at the top. Inputs and error
context are not logged. Form fields are still discovered from the adapter and configured
with `create_fields`, `edit_fields` and [input_fields](configuration.md#form-only-input-fields).
Schemas do not add database columns or implicitly expose additional fields.

Without a custom handler, normalized submitted values go through the native atomic
save, including stale-edit checks. Unsubmitted schema defaults are not written. Use an
update schema whose fields are optional for partial/inline edits; validation sees only
submitted changes, not a merged previous record. A custom handler receives the full
validated payload, including its schema defaults, and owns the persistence policy.

For a service that owns editing, set `update_handler`:

```python
async def update_link(operation, payload, *, guard):
    return await links.update(
        operation.key, payload, actor=operation.identity.subject,
        selections=operation.relations, guard=guard,
    )
```

The service owns one transaction, rollback and error translation. It must apply a
non-null `guard` to freshly locked state **inside that transaction**, as described in
the [checked adapter contract](custom-adapters.md#concurrent-edits). `guard=None` means
the configured adapter has no checked-write capability. Do not check a stale snapshot
before a separate write. Relationship selections in `operation.relations` must also be
saved and checked atomically; a handler replaces the entire write, including relations.
Handlers run within `current_operation()`, between the normal before/after hooks.
Sync handlers must not perform blocking I/O. Raise the public `ValidationError`,
`Conflict` or `NotFound` errors for expected service failures.

## Record actions

```python
from quite_admin import ModelOptions, RecordAction

async def publish(operation):
    return await products.publish(operation.key, actor=operation.identity.subject)

admin.configure("products", options=ModelOptions(
    actions=(RecordAction("publish", "Publish", publish),),
))
```

Buttons appear on the unified record page. Execution requires POST, a valid session,
CSRF and `edit` permission by default. Set `required_permission="delete"` for a destructive
action and/or supply an additional `permission` callback. A handler accepts `Operation`,
owns its transaction and returns a scalar mapping or `None`; the response redirects to
the current record. Actions that remove a record should provide a separate confirmation
flow/custom page and redirect behavior in the application. GET never executes an action.
Handlers can raise the public adapter errors. Keep action labels in the configured UI language.

Adapter compatibility is governed by `ADAPTER_API_VERSION` and the documented
[adapter contract](custom-adapters.md#compatibility-contract). See [public API guarantees](api-stability.md) for template and extension boundaries.

## Bulk actions

Every table includes **Delete selected records** by default, subject to its usual
delete permission and `can_delete`. No registration is needed. Disable only bulk deletion
with `ModelOptions(bulk_delete=False)`; ordinary record deletion remains available.

When the current page has records and an allowed command, checkboxes appear beside the
rows and a compact **Bulk actions** icon appears on the right of the table toolbar, beside
export and creation. It uses the same size as the filter icon. Select rows individually or
use the header checkbox to select this page, then open the icon menu. Its badge shows the
selection count; **With selected** lets you choose a command. **Continue** opens a separate
confirmation with record labels. Confirm to execute, or cancel to return with the same
search, filters and pagination. Escape closes the menu and returns focus to the icon;
clicking outside also closes it. Individual selection and confirmation work without JavaScript.
The selection contains at most 100 distinct records and never expands to other pages.
Tables without allowed commands show neither the icon nor checkboxes.

To add a command only to one table's list, put a `RecordAction` in `bulk_actions`:

```python
from quite_admin import ModelOptions, RecordAction

# Use the Admin, Product model and adapter from your application's setup.
async def deactivate_product(operation):
    return await adapter.update(operation.model, operation.key, {"active": False})

admin.register(Product, adapter=adapter, options=ModelOptions(
    bulk_actions=(RecordAction("deactivate", "Deactivate products", deactivate_product),),
))
```

The action appears alongside built-in deletion for Products only. After confirmation,
each selected product has `active=False`; other products and tables are unchanged.
`bulk_actions` defaults to `()`. Its entries are always bulk-enabled, so `bulk=True` is
unnecessary, and they add no record-page buttons or single-record action endpoints.
With auto-discovery, use `admin.configure("products", options=...)` instead. Options
replace the table's whole configuration; retain any existing field or permission settings.

Try this action in the [local FastAPI/Litestar example](quickstart.md#run-the-sample-application):
open Products, select two active products, choose **Deactivate products**, continue and
confirm. Both Active values become false and the result reports two successes. The handler
lives in [examples/common.py](https://github.com/lyova24/quite-admin/blob/master/examples/common.py).
The [browser demo](browser-demo.md) simulates bulk actions locally without Python handlers.

To share a handler between a record-page button and the list, keep using `actions`
with `bulk=True`:

```python
from quite_admin import ModelOptions, RecordAction

async def reset_counter(operation):
    return await counter_service.reset(operation.key, user=operation.identity)

admin.configure("counters", options=ModelOptions(actions=(
    RecordAction("reset", "Reset counters", reset_counter, bulk=True),
)))
```

The existing `RecordAction(bulk=True)` API is unchanged; `bulk` still defaults to `False`
for entries in `actions`. Slugs must be unique across `actions` and `bulk_actions` within
one table; reuse them freely in other tables. For a shared button, register it
once in `actions` with `bulk=True` rather than repeating its slug in both options.

Both styles use `edit` permission by default. `required_permission` chooses the ordinary
table permission and `permission` adds a sync/async callback. Each
selected key is processed separately, with fresh list/action permissions and
`request.path_params["key"]`, the existing `Operation`, `current_operation()`,
`before_write` and `after_write` hooks. A rule that needs record data belongs in the
handler or `before_write`. No new adapter methods or bulk-specific service class is required.

Confirmation is signed, bound to the table, command, identity and session, and
expires after 15 minutes. CSRF is required for both steps. A fingerprint detects
record changes since confirmation before dispatching each command; this is not an
atomic compare-and-delete or a replacement for a handler's transaction/locking.
Handlers own the same transaction and idempotency responsibilities as single-record
actions. For checked rows, commands run sequentially within the request for up to
100 records.

The result reports success or failure for each record. Failed records do not stop
the remaining selection; committed successes remain saved. There is no transaction
covering the whole batch. Each operation has its own activity event according to
`history_level`; failures require `"audit"` or `"all"`. Unexpected errors expose a
generic message, while logs contain only the exception type and command metadata.

## Background jobs for all matching records {#background-jobs}

To process a filtered table across pages, enable `bulk_all=True` on that table.
The default is `False`. Use a window-capable adapter whose `list_window`,
`list` and `get` methods enforce the same access rules. The built-in adapters
support keyset reads even when the list uses numbered pages.

The [local example](quickstart.md#run-the-sample-application) enables this option
for Products. To allow just deactivation across pages in your own application,
reuse the handler above and disable bulk deletion.

```python
admin.register(Product, adapter=adapter, options=ModelOptions(
    bulk_all=True,
    bulk_delete=False,
    bulk_actions=(RecordAction("deactivate", "Deactivate products", deactivate_product),),
))
```

1. In Products, filter Active to True. Under **Bulk actions**, choose
   **Deactivate products** and **All matching records**. This uses the applied search,
   field and relationship filters across pages. Checkboxes, sort order and page size
   have no effect. Without filters, the action targets the entire table.
2. Check the criteria and the exact count, then choose **Start job**. Counting can
   take time even on lists with totals disabled. The signed, single-use confirmation
   expires after 15 minutes. Both steps require CSRF.
3. You can leave the page. Return through **Background jobs** on the same table
   to check your own progress, pause, resume or cancel. Controls take effect between
   batches. Cancellation keeps committed changes. Successfully processed products
   leave the Active filter.
4. For a completed job with failures, download a CSV with the row number in the
   prepared selection (starting at 1 in primary-key order) and the HTTP status code.
   **Retry failed records** retries only those rows with the original fingerprints.
   Review conflicting rows separately before starting a fresh job.

After confirmation the worker reads batches of 50 in primary-key order and stores
keys and revision fingerprints before applying the first command. A mismatch with
the confirmed count stops preparation without writes. The worker builds the selection after confirmation.
Concurrent substitutions with the same count can change
which keys are prepared. After preparation, new matches are excluded. A changed
record fails its fingerprint check before dispatch. Handlers are responsible for
transactional checks, including relationship rules that must still hold at write time.

### Running workers

Filtered bulk actions and [confirmed file imports](exports.md#import-jobs) use the
same worker. Imports already have a list of reviewed rows and need neither
`bulk_all` nor `WindowAdapter`.

By default the admin starts an asyncio task in the application process. For an
external queue, pass an async `job_executor` to `Admin`. It receives an opaque job ID.
The consumer calls `await admin.run_bulk_job(job_id)` using the same secret, storage
namespace, database, authentication, action and import configuration. For example, an
application with an async queue can use the following producer and consumer.

```python
from quite_admin import Admin

async def enqueue(job_id: str) -> None:
    await queue.put(job_id)

admin = Admin(auth=auth, secret_key=secret_key, adapters=[adapter],
              storage=store, job_executor=enqueue)

async def consume(job_id: str) -> None:
    await admin.run_bulk_job(job_id)
```

Register the table on both processes. For each batch the worker resolves the
owner again using a new POST request with a subject-only session. It has no browser
cookies, original headers or host middleware state. Ensure authentication and any
tenant isolation work in this context. List and action permissions, hooks and
activity rules apply per record. Logging out leaves an authorized job running.

Protect [admin storage](storage.md) like the business database. Filtered bulk job
documents contain the search and filters until preparation finishes. Temporary space for
keys and fingerprints grows with the selection. Successful rows are discarded as
work advances. Job summaries and failed rows for retries persist independently of
activity retention. A worker saves progress after each batch. If delivery fails or
the worker stops, review saved changes before resuming. After a crash, allow five
minutes for the worker lease to expire. An interrupted bulk action batch can run
again, so use idempotent handlers or enforce deduplication within your service.
