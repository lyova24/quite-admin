// The only multi-table example in the browser demo is Orders → Customers.
import {recordKey, recordRevision} from './store.mjs';

const orderFields = ['status', 'total'];
const customerColumns = ['orders.customer_id', 'customers.id', 'customers.name', 'customers.email'];

function parseId(raw) {
  if (raw === '') return '';
  const text = raw?.trim();
  if (!text || text.length > 4300 || !/^[+-]?\d+$/.test(text)) return null;
  const id = BigInt(text);
  return id < -(2n ** 63n) || id >= 2n ** 63n ? null : String(id);
}

function orderValue(orders, field, raw) {
  if (field === 'status') {
    const status = orders.fields.find(item => item.name === field);
    return raw.length <= status.maxLength ? raw : null;
  }
  const value = raw.trim();
  if (!/^[+-]?(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(value) || Math.abs(Number(value)) > 99999999.99)
    return null;
  return Number(value).toFixed(2);
}

function customerPlan(customers, index, values, allowCreation, changes) {
  const [foreign, primary] = customerColumns.slice(0, 2).map(name => parseId(values[name] ?? ''));
  const name = values['customers.name'] || '', email = values['customers.email'] || '';
  if (foreign === null || primary === null || (foreign && primary && foreign !== primary))
    return {message:'Invalid related record.'};
  const id = foreign || primary;
  if (id) {
    if (name || email) return {message:'Invalid related record.'};
    const key = recordKey(customers, {id});
    const customer = index.customers.get(key);
    if (!customer) return {message:'Invalid related record.'};
    changes.push({name:'orders.customer_id', after:id});
    // A previous row can add an order without changing the customer's scalar values.
    return {key, revision:JSON.stringify(customer.values)};
  }
  if (!name && !email) return {message:'A related record is required.'};
  if (!allowCreation) return {message:'Allow creating related records first.'};
  if (!customers.canCreate || customers.serverOnlyWrites) return {message:'This operation is not permitted.'};
  const fields = ['name', 'email'].filter(field => {
    const raw = values['customers.' + field];
    return !raw || raw.length > customers.fields.find(item => item.name === field).maxLength;
  });
  if (fields.length) return {message:'Invalid values in {fields}', fields:fields.map(field => 'customers.' + field).join(', ')};
  if (index.emails.has(email))
    return {message:'The operation conflicts with a database constraint.'};
  changes.push({name:'customers.name', after:name}, {name:'customers.email', after:email});
  return {values:{name, email}};
}

export function previewOrders(store, records, options = {}) {
  const create = options.create === true, overwrite = options.overwrite === true;
  const createRelated = options.create_related === true, clearEmpty = options.clear_empty === true;
  if (createRelated && !create) throw new Error('Allow creating new records first.');
  const orders = store.collection('orders'), customers = store.collection('customers');
  const columns = ['orders.id', ...customerColumns,
    ...orderFields.filter(name => orders.importFields.includes(name)).map(name => 'orders.' + name)];
  const index = {
    orders:new Map(orders.records.map(row => [row.key,row])),
    customers:new Map(customers.records.map(row => [row.key,row])),
    emails:new Set(customers.records.map(row => row.values.email)),
  };
  const [first, ...data] = records;
  const header = first.cells;
  if (header.length < 2 || !header.includes('orders.id') || new Set(header).size !== header.length ||
      header.some(name => !columns.includes(name)))
    throw new Error('Check the header. Include each column only once.');
  const seen = new Set(), duplicates = new Set();
  const ids = data.map(({cells}) => {
    const id = parseId(cells[header.indexOf('orders.id')]);
    if (id && seen.has(id)) duplicates.add(id);
    seen.add(id);
    return id;
  });
  return data.map(({number, cells}, offset) => {
    const id = ids[offset], creating = id === '';
    const row = {number, id, creating};
    const invalid = (message, fields) => ({...row, status:'invalid', message, fields});
    if (id === null) return invalid('Invalid key');
    if (duplicates.has(id)) return invalid('Duplicate key');
    if (cells.length !== header.length) return invalid('Wrong number of columns');
    const key = creating ? null : recordKey(orders, {id});
    const record = creating ? null : index.orders.get(key);
    if (!creating && !record) return invalid('Record missing or unavailable');
    if (creating ? !create : !overwrite) return {...row, status:'skipped'};
    const values = Object.fromEntries(header.map((name, i) => [name, cells[i]]));
    if (!creating && customerColumns.some(name => values[name]))
      return invalid('Cannot change links to existing records.');
    const changes = [], errors = [], fields = {};
    for (const field of orderFields) {
      const name = 'orders.' + field;
      const raw = values[name];
      if (!creating && (raw === undefined || (raw === '' && !clearEmpty))) continue;
      if (creating && !raw && orders.fields.find(item => item.name === field).hasDefault) continue;
      const before = record?.values[field];
      const after = creating && !raw ? null : orderValue(orders, field, raw);
      if (after === null) errors.push(name);
      else if (before !== after && (creating || field !== 'total' || Number(before) !== Number(after))) {
        changes.push({name, before, after});
        fields[field] = after;
      }
    }
    if (errors.length) return invalid('Invalid values in {fields}', errors.join(', '));
    const customer = creating ? customerPlan(customers, index, values, createRelated, changes) : null;
    if (customer?.message) return invalid(customer.message, customer.fields);
    return {...row, key, values:fields, customer, changes, revision:creating ? null : recordRevision(record),
      status:changes.length ? 'ready' : 'unchanged'};
  });
}

export function saveOrder(store, row, customerKey) {
  if (Object.keys(row.values).some(field => !store.collection('orders').importFields.includes(field)))
    throw new Error('This field is not writable.');
  const selections = {};
  if (row.creating) {
    if (row.customer.key && JSON.stringify(store.record('customers', customerKey).values) !== row.customer.revision)
      throw new Error('Record changed since preview');
    selections.customer = [customerKey || store.save('customers', null, row.customer.values, {})];
  }
  return store.save('orders', row.key, row.values, selections, row.revision);
}
