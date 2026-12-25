import {Store} from './store.mjs';
import {saveOrder} from './import-orders.mjs';

// Restore fills in empty links. Treat them the same before and after a reload.
export function withDefaultLinks(collection, record) {
  const links = {...record.links};
  for (const relation of collection.relations) links[relation.name] ??= [];
  return {...record, links};
}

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
    if (slug === 'orders')
      this.emails = new Set(store.collection('customers').records.map(row => row.values.email));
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

  commit(row, customer) {
    const slug = this.slug, collection = this.store.collection(slug);
    const current = collection.records[this.index[slug].get(row.key)];
    if (!row.creating && !current) throw new Error('Record missing or unavailable');
    this.state = {[slug]:{...collection, records:current ? [withDefaultLinks(collection, current)] : []}};
    this.activity = this.store.activity.slice();
    if (slug === 'orders') {
      this.saveWithCustomer(row, current, customer);
    } else {
      if (Object.keys(row.values).some(name => !collection.importFields.includes(name)))
        throw new Error('This field is not writable.');
      this.save(slug, row.key, row.values, {}, row.revision);
    }
    const record = this.state[slug].records[0];
    this.publish(slug, record);
    this.store.activity = this.activity;
    return record;
  }

  saveWithCustomer(row, current, plan) {
    const customers = this.store.collection('customers');
    const key = plan?.key || current?.links.customer?.[0];
    const customer = customers.records[this.index.customers.get(key)];
    if (key && !customer) throw new Error('Record missing or unavailable');
    if (!key && this.emails.has(plan.values.email))
      throw new Error('The operation conflicts with a database constraint.');
    // Exclude the potentially very long inverse list from the working set.
    const records = customer ? [{...customer, links:{...customer.links, orders:[]}}] : [];
    this.state.customers = {...customers, records};
    const orderKey = saveOrder(this, row, plan);
    if (!row.creating) return;
    if (customer) (customer.links.orders ??= []).push(orderKey);
    else {
      const created = this.state.customers.records[0];
      this.publish('customers', created);
      this.emails.add(created.values.email);
      // Subsequent orders use the same guarded reference as an existing customer.
      plan.key = created.key;
      plan.revision = JSON.stringify(created.values);
      delete plan.values;
    }
  }
}
