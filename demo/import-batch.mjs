import {Store} from './store.mjs';
import {saveOrder} from './import-orders.mjs';

// Each save in the standalone demo clones and validates its working set. Limit that
// set to the current product or order and its customer, then publish the whole row.
export class ImportBatch extends Store {
  constructor(store, slug) {
    super({collections:{}}, {activity:[]});
    this.store = store;
    this.slug = slug;
    this.next = {};
    this.index = {};
    for (const name of slug === 'orders' ? ['orders','customers'] : ['products']) {
      const collection = store.collection(name);
      this.index[name] = new Map(collection.records.map((row,i) => [row.key,i]));
      this.next[name] = store.nextGeneratedId(collection, 'id');
    }
    if (slug === 'orders') {
      this.emails = new Set(store.collection('customers').records.map(row => row.values.email));
      this.created = new Map();
    }
  }

  nextGeneratedId(collection) {
    return this.next[collection.slug];
  }

  publish(name, record) {
    const {records} = this.store.collection(name);
    const index = this.index[name];
    if (index.has(record.key)) records[index.get(record.key)] = record;
    else {
      index.set(record.key, records.length);
      records.push(record);
      this.next[name]++;
    }
  }

  commit(row) {
    const slug = this.slug, collection = this.store.collection(slug);
    const current = collection.records[this.index[slug].get(row.key)];
    if (!row.creating && !current) throw new Error('Record missing or unavailable');
    this.state = {[slug]:{...collection, records:current ? [current] : []}};
    this.activity = this.store.activity.slice();
    if (slug === 'orders') {
      this.saveWithCustomer(row, current);
    } else {
      if (row.changes.some(change => !collection.importFields.includes(change.name)))
        throw new Error('This field is not writable.');
      const values = Object.fromEntries(row.changes.map(({name, after}) => [name, after]));
      this.save(slug, row.key, values, {}, row.revision);
    }
    const record = this.state[slug].records[0];
    this.publish(slug, record);
    this.store.activity = this.activity;
    return record;
  }

  saveWithCustomer(row, current) {
    const customers = this.store.collection('customers');
    const fingerprint = row.customer?.values && JSON.stringify(row.customer.values);
    const key = row.customer?.key || this.created.get(fingerprint) || current?.links.customer?.[0];
    const customer = customers.records[this.index.customers.get(key)];
    if (key && !customer) throw new Error('Record missing or unavailable');
    if (!key && this.emails.has(row.customer?.values.email))
      throw new Error('The operation conflicts with a database constraint.');
    // Exclude the potentially very long inverse list from the working set.
    const records = customer ? [{...customer, links:{...customer.links, orders:[]}}] : [];
    this.state.customers = {...customers, records};
    const orderKey = saveOrder(this, row, key);
    if (!row.creating) return;
    if (customer) (customer.links.orders ??= []).push(orderKey);
    else {
      const created = this.state.customers.records[0];
      this.publish('customers', created);
      this.emails.add(created.values.email);
      this.created.set(fingerprint, created.key);
    }
  }
}
