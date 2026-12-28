# Export table data

To create or update records from a file, see [Import data from CSV or XLSX](#import-data).

Open a table list, apply search and [filters](filters.md), choose the
sort order, then expand **Export data**. Select columns, choose **CSV** or **XLSX** and
press **Download**. All matching records are exported, including other pages; pagination
settings do not limit the file. The selected columns affect only the download.

The initial selection matches the list columns. You can include other visible fields and
one-hop fields from related tables. A single related record contributes a scalar cell;
a missing relation leaves it empty. For 1:N and M:N, each cell contains one related value
per line. Related columns in the same relationship use the same record order. The export
keeps one row per source record; it does not multiply rows across tables.

This is an adapter-level join through discovered relationships, not an arbitrary SQL JOIN.
It supports all built-in relationship adapters, including composite keys. It respects
configured relationships, source/target field visibility and target list/view permissions.
Nested joins, arbitrary join conditions and filtering on related non-key columns are not
supported. Related-key filters from the listing apply to source records; they do not trim
the exported related table. Large analytical exports should use application services.

**No ORM required:** `SQLAdapter` exports reflected SQL tables with the same column
selection, filters and formats. Foreign keys enable related columns automatically.
Custom adapters need only the normal `list` contract for scalar exports; related columns
require the optional `RelationAdapter` and `BatchRelationAdapter` contracts.

## Formats and safety

To limit memory use, the CSV writer encodes each row directly into the output buffer.
The XLSX writer encodes and compresses worksheet rows in small batches.
The server checks the entire file before starting the download. If the file
exceeds a limit, narrow the list with a filter and try again.

- CSV: UTF-8 with BOM, comma-separated and quoted with embedded newlines. Spreadsheet
  formula prefixes are escaped with an apostrophe. Import with UTF-8 and comma separator
  if the spreadsheet's locale expects a different delimiter.
- XLSX: a real Excel workbook with literal text cells, wrapped values and no formulas.
  Text preserves UUIDs, leading zeroes, Decimal precision and large integer values.
  Dates use ISO strings; NULL is empty. Numeric calculations require converting columns
  to numbers in your spreadsheet. JSON/JSONB field values remain formatted field text.

Both formats use field formatters. Export requires **list and view** permissions on the
source table; related data also requires list/view access to its target. Hidden fields
cannot be exported by changing URL parameters. Downloads are marked `Cache-Control: no-store`.
CSV escaping changes formula-like strings intentionally; XLSX preserves them as literal text.

Exports are bounded: 10,000 source records, reduced to 1,000 when related columns are
selected; at most 1,000 records per related table, 10,000 related records overall,
100 selected columns and 32 MiB of formatted UTF-8 data/output. XLSX cells have a 32,767
UTF-16-unit text limit. A limit violation returns HTTP 413 rather than a partial file.
Narrow filters or use CSV for very long cell values. Invalid filters return 422.

Reads can observe concurrent changes. Export leaves business data unchanged and
uses the same authentication and read permissions as record browsing.

Open **Export data** in the list toolbar. On phones the actions appear below search.
Scroll inside the panel to reach **Download** when many columns are available.
Escape or a click outside closes the panel. Without JavaScript, use the download
icon again to close it.

### CSV and XLSX acceleration {#xlsx-acceleration}

When you run `python -m pip install quite-admin`, pip selects a compatible wheel with
the C extension if available. Otherwise it installs the universal Python wheel.
Both builds share a package name and version. Neither requires a C compiler on the server.

The extension writes CSV rows and encodes XLSX cell text as XML for exports and
blank import templates. If the extension cannot be imported, quite-admin uses the
Python writers automatically. Both builds preserve the same cell contents, CSV
formula protection, permissions and size limits. Reading uploaded files and preparing
previews use Python in both builds. No changes to `Admin` are needed.

To install without the C extension in a fresh environment, build quite-admin from
source with the default settings. Other dependencies can still use wheels.

```bash
python -m pip install --no-binary=quite-admin quite-admin
```

For an existing installation, run these commands in the application's environment
using a POSIX shell. They keep the installed version and leave dependencies unchanged.

```bash
version=$(python -c 'from importlib.metadata import version; print(version("quite-admin"))')
python -m pip install --force-reinstall --no-deps --no-cache-dir --no-binary=quite-admin "quite-admin==$version"
```

Restart the application workers. Keep `--no-binary=quite-admin` on future upgrades
if you want to continue using the Python encoder.

## Related columns in custom adapters

Built-in adapters load related records in bounded batches with one joined query per
relationship. To support related exports in a custom adapter, implement
`BatchRelationAdapter` from `quite_admin.relations` with the method
`async def related_batch(self, model, name, keys, *, limit=10001, columns=None)`.

Export passes both keyword arguments. Apply `limit` to the whole batch and return only
the target fields in `columns` when supplied. Return a `RelatedBatch` mapping each
source record's `schema.record_key(key)` to its list of related records. Set
`truncated=True` if the limit may have hidden records. The export then returns 413.
Adapters without batch support can export only the source table's scalar fields.

## Import data from CSV or XLSX {#import-data}

All four options start **unchecked**. Keys match records across the **whole table**,
including rows outside the current list filters.

### Download a template and review changes

1. Open **Products → Import data** in the [browser demo](browser-demo.md) or
   [local application](quickstart.md#run-the-sample-application). Choose **CSV template**
   or **XLSX template**. The file contains just the header row with visible key columns
   and allowed fields.
2. **Every header must start with the table slug and a dot.** Keep all primary key
   columns of the main table and at least one other column. For a price update, keep
   only `products.id` and `products.price`. Use a decimal point for prices and
   `true` or `false` for `products.active`. Save the file in the same format.
3. Select the **CSV or XLSX file**, check the options you need and choose **Preview changes**.
   Review the proposed changes, skipped rows and errors. Use **Choose another file**
   to preview a correction.
4. Choose **Apply changes** to start a **Data import** job. **Confirmation applies to every
   ready row on every page, including rows hidden by search or filters.**

| Option | Effect |
| --- | --- |
| **Allow creating new records** (`create=true`) | Leave the generated key blank. Without this option, those rows are skipped. Empty cells are always omitted on creation. |
| **Allow updating existing records** (`overwrite=true`) | Supply the existing key. Without this option, matching rows are skipped. Omitted columns and empty cells preserve existing values by default. |
| **Allow empty cells to clear fields** (`clear_empty=true`) | Requires `overwrite=true`. Empty cells in included columns go through normal validation and can clear nullable fields to `NULL`. |
| **Allow creating related records** (`create_related=true`) | Requires `create=true` and a configured relationship. Creates related records for new rows only. |

For new products, leave `products.id` blank and fill in `products.name`,
`products.category` and `products.price`. The defaults are `0` for `products.stock`
and `true` for `products.active`.

List each column once, in any order. Duplicate nonempty main keys are skipped. An unknown
nonempty generated key yields **Record missing or unavailable**. To create a record
with a new key of your own, the key must be writable on creation, non-generated and
not a foreign key.

### Review a large import {#import-preview}

Preview and results show 25 rows per page. With JavaScript, search the preview by
row number, key, field or value. The final report shows only row numbers and results.
In both views you can filter by result, jump to errors or enter a page number.
Without JavaScript, the server renders later pages as expandable sections.
To apply only part of a file, prepare a smaller file and preview it again.

The server can read up to 250 existing records at a time for a preview with a
built-in adapter and a single integer or UUID key. Wide tables use smaller batches.
Tables with deferred, multiline, binary or JSON fields keep a batch size of 25.
This only affects database reads. Preview pages still show 25 rows.

### Track an import {#import-jobs}

The server prepares the file and preview during the request. After confirmation,
the worker saves rows in batches of 50. You can close the page and return through
**Background jobs → Data import** on the same table. Pause, resume or cancel the job
as needed. Cancellation keeps changes already saved.

When the job finishes, open **Import results**. **Download errors (CSV)** lists the
original file row numbers and HTTP statuses for failed writes. **Retry failed records**
retries those writes. Rows rejected during preview need a corrected file. A version
conflict requires a fresh preview.

If a write is interrupted and its outcome is unknown, the report flags the row
for manual review. **Retry failed records** skips these rows. Check the database
before submitting them again.

### Import orders with customers {#import-related}

In **Orders → Import data**, select a CSV file with the following content. Check
**Allow creating new records** and **Allow creating related records**, then preview
and confirm.

```csv
orders.id,orders.status,orders.total,orders.customer_id,customers.id,customers.name,customers.email
,pending,42.00,1,,,
,pending,19.50,,,Jo Avery,jo.avery@example.com
,pending,28.00,,,Jo Avery,jo.avery@example.com
```

The preview summary counts distinct new related records separately. With the initial
demo data, expect three orders and one new customer. The first order uses customer
`1`. The other two share a new customer because their customer details match within
the file. Each new order requires a customer.

- **Existing customer.** Enter the ID in `orders.customer_id` or `customers.id`.
  If you fill both, they must match. Leave the name and email blank.
- **New customer.** Leave both customer IDs blank and supply `customers.name` and
  `customers.email`.
- **Existing order.** With `overwrite`, only `orders.status` and `orders.total` can
  change. Attempts to reassign an order or edit an existing customer are rejected.

The customer and order have separate validation, hooks and history entries. If the
order fails after the customer is saved, the new customer remains.

### File requirements

- **CSV** must use UTF-8 with or without a BOM. Separate columns with commas or
  semicolons. Enclose values containing the separator or a line break in double
  quotes and double any embedded quotes. Each CSV cell may contain up to 128 KiB
  of UTF-8 text. Quite Admin leaves Python's global `csv.field_size_limit` unchanged.
- **XLSX** uses the first worksheet. Supply values without formulas. Keep identifiers
  with leading zeroes and long numeric keys as text to preserve them in the spreadsheet.
  The combined size of the unpacked workbook files must not exceed 8 MiB.
  The server reads rows and shared strings incrementally to limit memory use.
  It validates the whole first sheet before showing the preview. A cell formula
  (`<f>`) anywhere on that sheet rejects the file, even after the last data row.
- Each file can contain 1–10,000 data rows, up to 100 columns including keys and up to
  384 KiB of UTF-8 text across all cells. The file size limit is 768 KiB.

If the file, generated preview or confirmation is too large, the server returns
HTTP 413. Split the file into smaller parts, keeping the header in each.

### Enable imports

Set `ModelOptions.import_fields` in the [table configuration](configuration.md).
Use plain field names here. To enable the order example, configure the `customer`
relationship on `Order` itself.

```python
from quite_admin import ModelOptions

admin.register(
    Order,
    options=ModelOptions(
        import_fields=("status", "total"),
        import_relations={"customer": ("name", "email")},
    ),
)
```

The default `()` disables imports. All key columns must be visible. Allow only writable
scalar model fields. Foreign-key updates, JSON, binary data, hidden or sensitive fields,
passwords, custom controls and form-only inputs are excluded. The button requires list,
view and edit permissions and an adapter supporting atomic checked writes
(`CheckedAdapter`). All built-in adapters support them. Creation also requires `create`.

`import_relations` supports one level of unambiguous direct foreign keys pointing to
single-column primary keys. The relationship must be writable on the create form.
Normal form permissions apply, including list and view access to the target, create
permission for new related records and access to the configured fields.

If many orders reference the same customer, the preview can read distinct customers
in batches and reuse their versions for that file. This applies to built-in reads
with integer or UUID keys. Custom readers and permission callbacks keep per-row
checks. The worker reads the customer again before saving each order.

With the default mount, `GET /admin/models/{slug}/actions/import` opens the form.
Append `?template=csv` or `?template=xlsx` to download a template. The form sends
the file and then the confirmation in separate CSRF-protected `POST` requests to
the same path. A successful confirmation redirects to the job with HTTP 303.

For a standard `ModelOptions.fields` dictionary, each preview and each worker batch
reuses the writable fields separately for creates and updates until that dictionary
changes. Custom mappings are read for each row. Field parsers and any configured
`create_schema` or `update_schema` still validate individual rows.
Each signed confirmation covers the reviewed options and rows, is valid for up to
15 minutes in the same session and works once. Reusing it returns HTTP 400.

Imports use the [background worker](extensions.md#running-workers) with the default
asyncio task or an external `job_executor`. Neither `bulk_all` nor `WindowAdapter` is
required. Protect [temporary import data](storage.md#import-job-storage) in the shared
`AdminStore`.

The worker rechecks permissions, validation and record versions before saving each
row separately with the usual hooks, services and activity settings. A failure leaves
other successful changes in place. Custom [update handlers](extensions.md)
must support partial edits and enforce the supplied write guard inside their transaction.
