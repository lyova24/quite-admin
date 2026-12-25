import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {advanceJob, controlJob, errorReport, prepareJob, startJob} from '../demo/jobs.mjs';
import {Store} from '../demo/store.mjs';
import {bulkCommands, runBulk, runRecordAction} from '../demo/actions.mjs';
import {activityPage, filterActivity} from '../demo/activity.mjs';
import {escapeHTML} from '../demo/values.mjs';
const seed = JSON.parse(await readFile(new URL('../build/docs/demo/seed.json',import.meta.url)));

test('showcase actions persist allowed effects and reject stale or unknown commands', () => {
  const store = new Store(seed), row = store.collection('field_samples').records[0];
  const revision = store.revision('field_samples',row.key);
  runRecordAction(store,'field_samples',row.key,'archive',revision);
  assert.equal(store.record('field_samples',row.key).values.status,'archived');
  assert.equal(filterActivity(store.activity,new URLSearchParams())[0].action,'action:archive');
  assert.throws(() => runRecordAction(store,'field_samples',row.key,'publish',revision), /changed/);
  assert.throws(() => runRecordAction(store,'field_samples',row.key,'forged'), /Unknown action/);
  assert.deepEqual(bulkCommands(store.collection('reference_rates')),[]);
  assert.deepEqual(bulkCommands(store.collection('demo_accounts')),[]);
});

test('bulk commands process only selected keys and preserve successful results on partial failure', () => {
  const store = new Store(seed), rows = store.collection('products').records;
  const pending = {slug:'products',action:'action:deactivate',keys:[rows[0].key,rows[1].key],
    labels:Object.fromEntries(rows.map(row=>[row.key,row.values.name])),
    revisions:Object.fromEntries(rows.map(row=>[row.key,store.revision('products',row.key)]))};
  store.save('products',rows[1].key,{name:'Changed elsewhere'},{});
  const results = runBulk(store,pending);
  assert.deepEqual(results.map(result=>result.success),[true,false]);
  assert.equal(store.record('products',rows[0].key).values.active,'false');
  assert.equal(store.record('products',rows[1].key).values.active,'true');
  assert.equal(store.record('products',rows[2].key).values.active,'true');
  assert.throws(() => runBulk(store,{...pending,action:'action:forged'}),/Unknown action/);
  assert.throws(() => runBulk(store,{...pending,keys:[]}),/Select between/);
  const deletion = runBulk(store,{...pending,action:'delete'});
  assert.deepEqual(deletion.map(result=>result.success),[false,false]);
  assert.ok(store.record('products',rows[0].key));
});

test('history resolves identical command codes per table in both views', () => {
  const store = new Store(seed);
  store.collection('products').bulkActions = [{slug:'reset', label:'Reset price'}];
  store.collection('orders').actions = [{slug:'reset', label:'Reset order'}];
  store.log('products', 'action:reset');
  store.log('orders', 'action:reset');
  const render = params => activityPage({
    store, seed, language:'en', t:value=>value, e:escapeHTML, href:()=>'', query:new URLSearchParams(params),
  });
  for (const view of ['journal', 'table']) {
    const html = render({view, action:'action:reset'});
    const content = html.split('</form>').at(-1);
    assert.ok(content.includes('>Custom action: Reset price<'));
    assert.ok(content.includes('>Custom action: Reset order<'));
    const scoped = render({view, action:'action:reset', collection:'products'});
    assert.ok(scoped.includes('Custom action: Reset price'));
    assert.ok(!scoped.includes('Reset order'));
  }
});

test('all-matching jobs snapshot only filtered rows across pages, checkpoint and skip stale rows', () => {
  let store = new Store(seed);
  const query = new URLSearchParams('f.active.eq=true&page=2');
  const pending = prepareJob(store, 'products', 'action:deactivate', query);
  assert.ok(pending.total > 5);
  assert.equal(pending.total, store.filter('products', query).length);
  const [first, second] = pending.keys;
  const original = store.record('products', first).values.name;
  const job = startJob(store, pending);
  store.save('products', first, {name:'Changed after confirmation'}, {});
  advanceJob(store, job);
  assert.equal(job.succeeded, 1);
  assert.deepEqual(job.failed.map(item => item.key), [first]);
  assert.equal(store.record('products', first).values.active, 'true');
  assert.equal(store.record('products', second).values.active, 'false');
  controlJob(job, 'pause');
  store = new Store(seed, JSON.parse(JSON.stringify(store.snapshot())));
  const [restored] = store.jobs;
  advanceJob(store, restored);
  assert.equal(restored.succeeded, 1);
  controlJob(restored, 'resume');
  for (let i=0; i<pending.total && restored.status === 'running'; i++) advanceJob(store, restored);
  assert.equal(restored.succeeded, pending.total - 1);
  assert.equal(store.filter('products', query).length, 1);
  assert.equal(errorReport(restored), 'row,status\r\n1,409\r\n');
  controlJob(restored, 'retry');
  assert.deepEqual(restored.keys, [first]);
  advanceJob(store, restored);
  assert.equal(store.record('products', first).values.active, 'true');
  assert.equal(restored.succeeded, pending.total - 1);
  store.save('products', first, {name:original}, {});
  controlJob(restored, 'retry');
  advanceJob(store, restored);
  assert.equal(restored.status, 'completed');
  assert.equal(restored.succeeded, pending.total);
  assert.deepEqual(restored.failed, []);
  assert.equal(store.activity.filter(item => item.action === 'action:deactivate' && item.outcome === 'success').length, pending.total);
});

test('all-matching deletion cancels between batches and cannot bypass disabled actions', () => {
  const store = new Store(seed);
  const query = new URLSearchParams('q=e');
  const pending = prepareJob(store, 'products', 'delete', query);
  const job = startJob(store, pending);
  advanceJob(store, job);
  assert.equal(job.succeeded, 2);
  controlJob(job, 'cancel');
  controlJob(job, 'resume');
  advanceJob(store, job);
  assert.equal(job.status, 'cancelled');
  assert.equal(job.succeeded, 2);
  assert.throws(() => prepareJob(store, 'notes', 'delete', query), /Unknown action/);
  assert.throws(() => prepareJob(store, 'products', 'action:unknown', query), /Unknown action/);
  const second = startJob(store, prepareJob(store, 'products', 'delete', query));
  store.collection('products').bulkDelete = false;
  advanceJob(store, second);
  assert.equal(second.status, 'stopped');
  assert.equal(second.succeeded, 0);
  store.collection('products').bulkDelete = true;
  controlJob(second, 'resume');
  advanceJob(store, second);
  assert.equal(second.succeeded, 2);
  assert.doesNotMatch(errorReport({failed:[{row:'=danger()', status:'@message'}]}), /[=@]/);
});
