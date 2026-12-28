import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {Store} from '../demo/store.mjs';
import {filterActivity, activityPage} from '../demo/activity.mjs';
import {aggregatePage, aggregateRows, canAggregate} from '../demo/aggregates.mjs';
import {csv, matchingRows, listWindow, exportColumns, listCell} from '../demo/listing.mjs';
import {recordKey} from '../demo/store.mjs';
import {
  advanceImportJob, canImport, importPage, importRow, prepareImportJob, previewImport,
} from '../demo/imports.mjs';
import {advanceJob, controlJob, errorReport, startImportJob} from '../demo/jobs.mjs';
import {valueModel, renderValue, escapeHTML} from '../demo/values.mjs';
const seed = JSON.parse(await readFile(new URL('../build/docs/demo/seed.json',import.meta.url)));

test('history dates include both complete UTC endpoints and preserve other conditions',()=>{
  const store = new Store(seed);
  const events = ['2026-01-01T23:59:59.999999Z','2026-01-02T00:00:00.000000Z','2026-01-03T23:59:59.999999Z','2026-01-04T00:00:00.000000Z'].map((occurred_at,id)=>({id,occurred_at,subject:'admin',collection:'products',action:'edit',outcome:'success'}));
  const query = new URLSearchParams({date_mode:'range',date_from:'2026-01-02',date_to:'2026-01-03',subject:'admin',collection:'products'});
  assert.deepEqual(filterActivity(events,query).map(event=>event.id),[2,1]);
  query.set('date_mode','day');query.set('date','2026-01-02');
  assert.deepEqual(filterActivity(events,query).map(event=>event.id),[1]);
  query.set('date_mode','all');
  assert.equal(filterActivity(events,query).length,4);
  assert.ok(filterActivity(store.activity,new URLSearchParams()).every(event=>['edit','inline_edit','create','delete'].includes(event.action)));
  assert.ok(filterActivity(store.activity,new URLSearchParams({action:'',collection:'__auth__'})).every(event=>event.collection===''));
});

test('CSV exports all filtered sorted matches and protects formula-like cells',()=>{
  const store = new Store(seed), c = store.collection('products');
  c.records[0].values.name = '=HYPERLINK("example")\nsecond line';
  const rows=matchingRows(store,'products',new URLSearchParams({sort:'price',direction:'desc'}));
  assert.equal(rows.length,8);
  const result=csv(c,rows,['name','price']);
  assert.ok(result.startsWith('\uFEFF"Name","Price"\r\n'));
  assert.ok(result.includes('"\'=HYPERLINK(""example"")\nsecond line"'));
  assert.ok(result.indexOf('42.00') < result.indexOf('12.00'));
  assert.equal(matchingRows(store,'products',new URLSearchParams({'f.active.eq':'false'})).length,1);
});

test('cursor windows traverse both ways and are independent of offset page input',()=>{
  const store = new Store(seed), all=matchingRows(store,'orders',new URLSearchParams());
  const first=listWindow(all,new URLSearchParams({page:'500'}),true);
  assert.equal(first.rows.length,5);assert.equal(first.hasPrevious,false);assert.equal(first.hasNext,true);
  const second=listWindow(all,new URLSearchParams({after:first.rows.at(-1).key}),true);
  assert.equal(second.rows.length,3);assert.equal(second.hasPrevious,true);assert.equal(second.hasNext,false);
  assert.deepEqual(listWindow(all,new URLSearchParams({before:second.rows[0].key}),true).rows,first.rows);
  const filtered=matchingRows(store,'orders',new URLSearchParams({'f.status.eq':'pending'}));
  assert.equal(listWindow(filtered,new URLSearchParams(),true).hasNext,false);
});

test('selection summaries include every filtered page and ignore sorting and cursor boundaries', () => {
  const store = new Store(seed);
  assert.deepEqual(Object.values(seed.collections).filter(canAggregate).map(item => item.slug).sort(), ['orders','products']);
  const query = new URLSearchParams({'f.active.eq':'true',page:'2',limit:'5',sort:'price',direction:'desc'});
  const summary = aggregateRows(store,'products',query);
  assert.equal(summary.field.name,'price');
  assert.deepEqual(summary.rows,[{group:null,count:7,nonNull:7,sum:186.5,avg:186.5 / 7,min:16.5,max:42}]);
  const html = aggregatePage({store,slug:'products',query,back:'#',criteria:[],t:text=>text,e:escapeHTML});
  assert.match(html, /<dt>Average<\/dt><dd>26\.642857<\/dd>/);
  query.set('q','Stationery');
  query.set('field','stock');
  assert.deepEqual(aggregateRows(store,'products',query).rows,
    [{group:null,count:2,nonNull:2,sum:219,avg:109.5,min:95,max:124}]);
  const first = store.collection('orders').records[0];
  const orders = new URLSearchParams({after:first.key,'r.customer':first.links.customer[0],group_by:'status'});
  assert.deepEqual(aggregateRows(store,'orders',orders).rows,
    [{group:'pending',count:2,nonNull:2,sum:84,avg:42,min:42,max:42}]);
  assert.throws(() => aggregateRows(store,'customers',new URLSearchParams()));
  for (const bad of ['field=name','group_by=name','field=price&field=stock','field=id','filter=hidden'])
    assert.throws(() => aggregateRows(store,'products',new URLSearchParams(bad)));
});

test('summaries report invalid stored amounts without losing the selection or silently rounding', () => {
  const store = new Store(seed), query = new URLSearchParams();
  store.collection('orders').records[0].values.total = '1.005';
  const page = () => aggregatePage({store,slug:'orders',query,back:'#',criteria:[],t:text=>text,e:escapeHTML});
  assert.match(page(), /role="alert".*2 decimal places/);
  assert.doesNotMatch(page(), /aggregate-stats/);
  query.set('field','');
  assert.match(page(), /<dt>Rows<\/dt><dd>8<\/dd>/);
});

test('selection summaries distinguish zero, missing measurements and groups with no records', () => {
  const store = new Store(seed), products = store.collection('products');
  products.records = ['0.10','0.20',null,'0.00'].map((price,i) => ({values:{price,category:['A','A',null,''][i]}}));
  const query = new URLSearchParams({group_by:'category'});
  const page = () => aggregatePage({store,slug:'products',query,back:'#',criteria:[],t:text=>text,e:escapeHTML});
  const {rows} = aggregateRows(store,'products',query);
  assert.deepEqual(rows[0],{group:'A',count:2,nonNull:2,sum:0.3,avg:0.15,min:0.1,max:0.2});
  assert.deepEqual(rows[1],{group:null,count:1,nonNull:0,sum:null,avg:null,min:null,max:null});
  assert.equal(rows[2].sum,0);
  assert.match(page(), />NULL<\/th>/);
  assert.match(page(), />Empty string<\/th>/);
  query.set('q','missing');
  assert.match(page(), /No matching records/);
  query.delete('group_by');
  assert.equal(page().match(/<dd>—<\/dd>/g).length,4);
  query.delete('q');
  assert.equal(aggregateRows(store,'products',query).rows[0].nonNull,3);
});

test('row counts use the largest 50 groups with stable tie breaking and escape labels', () => {
  const store = new Store(seed), products = store.collection('products');
  products.records = Array.from({length:50}, (_,i) => ({values:{category:String(50-i).padStart(2,'0')}}));
  const query = new URLSearchParams({field:'',group_by:'category'});
  assert.equal(aggregateRows(store,'products',query).truncated,false);
  products.records.push({values:{category:'<script>'}},{values:{category:'<script>'}});
  const {rows,truncated} = aggregateRows(store,'products',query);
  assert.equal(truncated,true);
  assert.equal(rows.length,50);
  assert.deepEqual(rows[0],{group:'<script>',count:2});
  assert.equal(rows[1].group,'01');
  assert.equal(rows.at(-1).group,'49');
  const html = aggregatePage({store,slug:'products',query,back:'#',criteria:['<script>'],t:text=>seed.translations[text]||text,e:escapeHTML});
  assert.match(html, /Итоги по выборке/);
  assert.match(html, /Показаны первые 50 групп/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>|Сумма/);
});

test('history renders both languages/views, escapes values, and retains filters in links',()=>{
  const store=new Store(seed),row=store.collection('products').records[0];
  store.save('products',row.key,{name:'<img src=x onerror=alert(1)>'},{},store.revision('products',row.key));
  const e=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  for(const language of ['en','ru'])for(const view of ['journal','table']){
    const t=(text,values={})=>Object.entries(values).reduce((text,[name,value])=>text.replaceAll('{'+name+'}',value),language==='ru'?seed.translations[text]||text:text);
    const html=activityPage({store,seed,language,t,e,href:(slug,key)=>'#/models/'+slug+'/'+key,query:new URLSearchParams({view,subject:'admin',date_mode:'range',date_from:'2026-01-01'})});
    assert.ok(html.includes('subject=admin'));
    assert.ok(html.includes('date_from=2026-01-01'));
    assert.ok(!html.includes('<img src=x'));
    assert.ok(html.includes('&lt;img src=x'));
    assert.ok(html.includes('data-history-period'));
    assert.ok(html.includes('data-history-changes'));
    assert.ok(html.includes(view==='table'?'class="history-table"':'class="activity-journal"'));
  }
});


test('cursor collections sort non-key columns before paginating',()=>{
  const store=new Store(seed);
  const query=new URLSearchParams({sort:'total',direction:'desc'});
  const rows=matchingRows(store,'orders',query);
  const values=rows.map(row=>Number(row.values.total));
  assert.deepEqual(values,[...values].sort((a,b)=>b-a));
  const first=listWindow(rows,query,true);
  query.set('after',first.rows.at(-1).key);
  const second=listWindow(rows,query,true);
  assert.deepEqual([...first.rows,...second.rows],rows);
});

test('showcase metadata exports permitted policies, rich displays and allowlisted actions without secrets',()=>{
  const samples=seed.collections.field_samples, accounts=seed.collections.demo_accounts;
  assert.equal(samples.recordLabel,'title');
  assert.equal(samples.fields.find(field=>field.name==='website').display,'url');
  assert.equal(samples.fields.find(field=>field.name==='ticket').urlTemplate,'https://example.com/issues/{value}');
  assert.equal(samples.fields.find(field=>field.name==='quantity').minimum,0);
  assert.deepEqual(samples.actions.map(action=>action.effect),[{status:'archived'},{status:'published'}]);
  assert.deepEqual(seed.collections.products.bulkActions.map(action=>action.effect),[{active:'false'}]);
  for(const collection of Object.values(seed.collections)) {
    assert.ok(!collection.fields.some(field=>['api_key','password_hash'].includes(field.name)));
    assert.ok(collection.records.every(row=>!('api_key' in row.values)&&!('password_hash' in row.values)));
    assert.ok(!collection.actions.some(action=>'handler' in action));
  }
  assert.equal(accounts.serverOnlyWrites,true);
  assert.equal(accounts.canCreate,false);
  assert.equal(accounts.canEdit,false);
  assert.deepEqual(accounts.inline,[]);
  assert.deepEqual(seed.collections.reference_rates.inline,[]);
  const password=accounts.inputFields.find(field=>field.kind==='password');
  assert.ok(password);
  assert.equal(password.default,null);
  assert.ok(!('value' in password));
});

test('manual composite identities are computed after inputs, preserve UTF-8 and reject duplicates atomically',()=>{
  const store=new Store(seed), collection=store.collection('regional_prices');
  const values={region:'Ев🌍',sku:'SKU/42',price:'12.50',currency:'EUR'};
  const key=store.save('regional_prices',null,values,{});
  const encoded=key.replaceAll('-','+').replaceAll('_','/');
  const decoded=new TextDecoder().decode(Uint8Array.from(atob(encoded),char=>char.charCodeAt(0)));
  assert.deepEqual(JSON.parse(decoded),['Ев🌍','SKU/42']);
  assert.equal(key,recordKey(collection,values));
  assert.equal(store.label('regional_prices',store.record('regional_prices',key)),'Ев🌍 · SKU/42');
  store.collection('regional_prices').recordLabel='sku';
  assert.equal(store.label('regional_prices',store.record('regional_prices',key)),'SKU/42');
  const before=structuredClone(store.snapshot());
  assert.throws(()=>store.save('regional_prices',null,values,{}),/constraint/);
  assert.deepEqual(store.snapshot(),before);
  assert.throws(()=>store.save('regional_prices',null,{sku:'missing region',price:'1',currency:'USD'},{}),/primary key/);
  assert.deepEqual(store.snapshot(),before);
});

test('UUID defaults and enum defaults stay canonical, with validation rollback for UUIDs and hook bounds',()=>{
  const store=new Store(seed);
  const key=store.save('field_samples',null,{title:'New sample'},{});
  const row=store.record('field_samples',key);
  assert.match(row.values.public_id,/^[a-f0-9-]{36}$/);
  assert.equal(row.values.status,'draft');
  assert.equal(row.values.quantity,'1');
  assert.equal(row.values.ratio,'1.0');
  store.save('field_samples',key,{public_id:'AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA'},{});
  assert.equal(store.record('field_samples',key).values.public_id,'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa');
  const before=structuredClone(store.snapshot());
  for(const values of [{public_id:'invalid'},{quantity:'-1'},{ratio:'-0.1'},{status:'other'}]) {
    assert.throws(()=>store.save('field_samples',key,values,{}));
    assert.deepEqual(store.snapshot(),before);
  }
});

test('read-only model and relationship policies protect direct local writes',()=>{
  const store=new Store(seed), rate=store.collection('reference_rates').records[0];
  const folder=store.collection('folders').records.find(row=>row.links.samples?.length);
  const before=structuredClone(store.snapshot());
  assert.throws(()=>store.save('reference_rates',rate.key,{value:'999'},{}),/not permitted/);
  assert.throws(()=>store.delete('reference_rates',rate.key),/not permitted/);
  assert.throws(()=>store.save('reference_rates',null,{code:'OTHER',value:'1'},{}),/not permitted/);
  assert.throws(()=>store.save('folders',folder.key,{name:'unsaved'},{samples:[]}),/read-only/);
  assert.deepEqual(store.snapshot(),before);
});

test('required composite relationships replace both foreign keys and roll back invalid changes',()=>{
  const store=new Store(seed), row=store.collection('price_alerts').records[0];
  const relation=store.collection('price_alerts').relations.find(relation=>relation.name==='regional_price');
  assert.deepEqual(relation.sourceReferences,{region:'region',sku:'sku'});
  relation.sourceFields.reverse(); // Mapping follows column names, not incidental metadata order.
  const target=store.collection('regional_prices').records.find(candidate=>!row.links.regional_price.includes(candidate.key));
  store.save('price_alerts',row.key,{threshold:'16.00'},{regional_price:[target.key]});
  const saved=store.record('price_alerts',row.key);
  assert.equal(saved.values.region,target.values.region);
  assert.equal(saved.values.sku,target.values.sku);
  const before=structuredClone(store.snapshot());
  assert.throws(()=>store.save('price_alerts',row.key,{threshold:'20.00'},{regional_price:[]}),/required/);
  assert.throws(()=>store.save('price_alerts',row.key,{threshold:'-1'},{}));
  assert.deepEqual(store.snapshot(),before);
});

test('rich displays escape markup, restrict URL schemes and preserve large JSON integers',()=>{
  assert.equal(valueModel({display:'url'},'javascript:alert(1)').href,null);
  assert.equal(valueModel({display:'url'},'https:example.com').href,null);
  assert.equal(valueModel({display:'url'},'https:////example.com').href,null);
  assert.equal(valueModel({display:'url'},'https://example.com/\\evil').href,null);
  assert.equal(valueModel({display:'url'},' https://example.com/').href,null);
  const url=valueModel({urlTemplate:'https://example.com/issues/{value}'},"abc/42!'");
  assert.equal(url.href,'https://example.com/issues/abc%2F42%21%27');
  const json=valueModel({display:'json'},'{"n":9007199254740993,"text":"</pre><script>bad</script>"}');
  assert.ok(json.text.includes('9007199254740993'));
  assert.ok(!json.text.includes('9007199254740992'));
  const html=renderValue({label:'Data',display:'json'},json.text,{compact:true});
  assert.ok(html.includes('&lt;script&gt;'));
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('value-details'));
  assert.ok(html.includes('data-copy-value'));
  const cell=listCell({slug:'test',row:{key:'1',values:{url:'https://example.com/'}},
    field:{name:'url',label:'URL',display:'url'},editable:true,t:text=>text,e:escapeHTML});
  assert.ok(cell.includes('rel="noopener noreferrer"'));
  assert.ok(!cell.includes('data-inline-endpoint'));
});

test('related CSV uses stable aligned one-hop values and preserves one row per source',()=>{
  const store=new Store(seed), collection=store.collection('products');
  const row=collection.records.find(row=>row.links.tags.length>1);
  const expected=[...row.links.tags].sort().map(key=>store.record('tags',key).values.name).join('\n');
  assert.ok(exportColumns(collection,store).some(column=>column.name==='tags.name'));
  const result=csv(collection,[row],['name','tags.name','tags.id'],store);
  assert.ok(result.startsWith('\uFEFF"Name","Tags · Name","Tags · Id"\r\n'));
  assert.ok(result.includes('"'+expected+'"'));
  assert.throws(()=>csv(collection,[row],['api_key'],store),/valid export columns/);
  assert.throws(()=>csv(collection,[row],['tags.api_key'],store),/valid export columns/);
});

const sheet = ([header, ...data]) =>
  [header.map(name => 'products.' + name), ...data].map((cells, index) => ({number:index + 1, cells}));

function finishImport(store, slug, rows) {
  const job = prepareImportJob(store, slug, rows);
  while (job.status === 'running') advanceImportJob(store, job);
  assert.equal(job.status, 'completed');
  return job.results;
}

test('spreadsheet edits compare values by key and save only validated, still-current rows', () => {
  const store = new Store(seed);
  const original = structuredClone(store.snapshot());
  const rows = previewImport(store, 'products', sheet([
    ['stock', 'id', 'price', 'active'],
    ['150', '1', '19.50', 'FALSE'],
    ['38', '2', '42', '1'],
    ['89', '3', '15.99', '0'],
    ['-1', '4', '1.234', 'true'],
    ['1', '5', 'invalid\n"multi-line"', '0'],
    ['1', '6', '12', 'true'],
    ['1', '06', '12', 'true'],
    ['1', '7', ''],
    ['1', '999', '42', '0'],
  ]), {overwrite:true});
  assert.deepEqual(store.snapshot(), original);
  assert.deepEqual(rows.slice(0, 3).map(row => row.status), ['ready','unchanged','ready']);
  assert.deepEqual(rows[0].changes.map(item => [item.before,item.after]),
    [['124','150'],['18.00','19.50'],['true','false']]);
  assert.equal(rows[3].fields, 'products.stock, products.price');
  assert.deepEqual(rows.slice(4).map(row => row.message), [
    'Invalid values in {fields}', 'Duplicate key', 'Duplicate key',
    'Wrong number of columns', 'Record missing or unavailable',
  ]);
  store.save('products', rows[2].key, {stock:'1'}, {});
  const results = finishImport(store, 'products', rows);
  assert.deepEqual(results.map(item => item.status), ['saved', 'conflict']);
  assert.equal(store.record('products', rows[2].key).values.stock, '1');
  assert.equal(store.record('products', rows[0].key).values.price, '19.50');
  assert.deepEqual(store.activity.slice(0, 2).map(event => event.status_code), [409,200]);
  assert.deepEqual(store.activity[1].changes.map(change => change.name), ['price', 'stock', 'active']);
});

test('spreadsheet imports reject malformed, oversized and restricted sheets before writing', () => {
  const store = new Store(seed);
  assert.deepEqual(Object.values(store.state).filter(canImport).map(c => c.slug).sort(), ['orders','products']);
  const parse = (header, count = 1) => previewImport(store, 'products',
    sheet([header, ...Array(count).fill(['1','2'])]));
  for (const header of [['id'], ['stock'], ['id','attributes'], ['id','price','price'], ['id','__proto__'], ['id','tags']])
    assert.throws(() => parse(header), /header/);
  assert.throws(() => previewImport(store, 'products',
    [{number:1,cells:['id','stock']}, {number:2,cells:['1','2']}]), /header/);
  assert.throws(() => parse(['id','stock'], 0), /10,000/);
  assert.throws(() => parse(['id','stock'], 10001), /10,000/);
  assert.equal(parse(['id','stock'], 10000).length, 10000);
  assert.throws(() => previewImport(store, 'demo_accounts', []), /not permitted/);
  const rows = previewImport(store, 'products', sheet([['id','stock'], ['1','2']]), {overwrite:true});
  store.collection('products').canEdit = false;
  assert.throws(() => finishImport(store, 'products', rows), /not permitted/);
  assert.equal(store.record('products', rows[0].key).values.stock, '124');
});

test('import flags independently protect new and existing records and cannot be replayed', () => {
  const store = new Store(seed);
  const records = sheet([
    ['id','name','category','price','stock','active'],
    ['1','New name','','21.95','',''],
    ['','Travel mug','Kitchen','15.50','',''],
    ['','Beach bag','Accessories','9.99','42','false'],
    ['999','Unknown','Other','50','30','false'],
    ['','','','','','false'],
  ]);
  const preview = options => previewImport(store, 'products', records, options);
  const unapproved = preview();
  assert.deepEqual(unapproved.map(row => row.status), ['skipped','skipped','skipped','invalid','skipped']);
  assert.deepEqual(finishImport(store, 'products', unapproved), []);
  const rows = preview({create:true});
  assert.deepEqual(rows.map(row => row.status), ['skipped','ready','ready','invalid','invalid']);
  assert.equal(rows[3].message, 'Record missing or unavailable');
  assert.equal(rows[4].fields, 'products.name, products.category, products.price');
  const results = finishImport(store, 'products', rows);
  assert.throws(() => finishImport(store, 'products', rows), /expired or invalid/);
  assert.throws(() => finishImport(store, 'products', structuredClone(rows)), /expired or invalid/);
  const products = store.collection('products').records;
  assert.equal(products.length, 10);
  assert.equal(products[0].values.name, 'Everyday notebook');
  const [mug,bag] = results.map(row => store.record('products', recordKey(store.collection('products'), row)).values);
  assert.deepEqual([mug.name,mug.stock,mug.active], ['Travel mug','0','true']);
  assert.deepEqual([bag.name,bag.stock,bag.active], ['Beach bag','42','false']);
  assert.notEqual(mug.id, bag.id);
  assert.equal(store.activity[0].action, 'create');
  const updates = preview({overwrite:true});
  assert.deepEqual(updates.map(row => row.status), ['ready','skipped','skipped','invalid','skipped']);
  finishImport(store, 'products', updates);
  const first = store.collection('products').records[0].values;
  assert.deepEqual([first.name,first.category,first.price,first.stock,first.active],
    ['New name','Stationery','21.95','124','true']);
});

test('blank cells clear writable text only with explicit permission and still require valid numbers', () => {
  const store = new Store(seed);
  const records = sheet([['id','category','stock'], ['1','','124'], ['2','Other','']]);
  const preview = options => previewImport(store, 'products', records, options);
  assert.throws(() => preview({clear_empty:true}), /Allow updates/);
  assert.deepEqual(preview({overwrite:true}).map(row => row.status), ['unchanged','ready']);
  const rows = preview({overwrite:true, clear_empty:true});
  assert.deepEqual(rows.map(row => row.status), ['ready','invalid']);
  assert.equal(rows[1].fields, 'products.stock');
  finishImport(store, 'products', rows);
  const [first,second] = store.collection('products').records;
  assert.equal(first.values.category, '');
  assert.equal(second.values.category, 'Kitchen');
  assert.equal(second.values.stock, '38');
  store.collection('products').canCreate = false;
  assert.throws(() => preview({create:true}), /not permitted/);
});

test('both demo templates contain just the qualified columns permitted in each import', async () => {
  const columns = {
    products:'products.id,products.name,products.category,products.price,products.stock,products.active',
    orders:'orders.id,orders.status,orders.total,orders.customer_id,customers.id,customers.name,customers.email',
  };
  for (const [slug, header] of Object.entries(columns)) {
    const file = new URL('../build/docs/demo/' + slug + '-template.csv', import.meta.url);
    assert.equal(await readFile(file, 'utf8'), '\uFEFF' + header + '\r\n');
    for (const language of ['en','ru']) {
      const form = seed.importForms[language][slug];
      assert.ok(form.includes('href="' + slug + '-template.csv"'));
      assert.ok(form.includes('href="' + slug + '-template.xlsx"'));
      assert.equal(form.includes('name="create_related"'), slug === 'orders');
    }
  }
});

test('the 10,000-row demo preview renders one page but commits every ready record once', () => {
  const store = new Store(seed);
  const records = sheet([
    ['id','name','category','price'],
    ...Array.from({length:10000}, (_,i) => ['', 'Item ' + i, 'Accessories', '2.75']),
  ]);
  const rows = previewImport(store, 'products', records, {create:true});
  const t = text => text, view = {t, e:escapeHTML, back:'#', heading:'Import'};
  const html = importPage(store.collection('products'), {rows}, view);
  assert.match(html, /data-import-browser data-applied="false"/);
  assert.match(html, /Confirmation applies to all ready rows/);
  assert.equal(html.match(/<td class="record-id"/g).length, 25);
  assert.doesNotMatch(html, /Item 9999/);
  const [, , status, message, diff] = importRow(rows.at(-1), 'products', t, false);
  assert.equal(status, 'create');
  assert.equal(message, 'Ready to create');
  assert.deepEqual(diff[0], ['products.name', '—', 'Item 9999']);
  const job = prepareImportJob(store, 'products', rows);
  assert.equal(job.total, 10000);
  assert.equal(store.collection('products').records.length, 8);
  assert.doesNotMatch(JSON.stringify(job), /"changes"|"before"|"after"/);
  for (let i = 1; i <= 200; i++) {
    advanceImportJob(store, job);
    assert.equal(job.succeeded, i * 50);
    assert.equal(job.status, i === 200 ? 'completed' : 'running');
  }
  advanceImportJob(store, job);
  const {results} = job;
  assert.equal(new Set(results.map(row => row.id)).size, 10000);
  assert.doesNotMatch(JSON.stringify(job), /Item |Accessories|"values"|"revision"/);
  assert.equal(store.collection('products').records.at(-1).values.name, 'Item 9999');
  assert.equal(store.activity.length, 200);
  const report = importPage(store.collection('products'), {rows:results, applied:true}, view);
  assert.match(report, /data-import-browser data-applied="true"/);
  assert.equal(report.match(/<td class="record-id"/g).length, 25);
  assert.doesNotMatch(report, /Confirmation applies to all ready rows/);
  assert.deepEqual(importRow(results.at(-1), 'products', t, true).slice(2), ['saved','Created',[]]);
});

test('bulk order writes preserve all inverse links, check unique email and isolate failed rows', () => {
  const store = new Store(seed);
  const header = ['orders.id','orders.total','orders.customer_id','customers.name','customers.email'];
  const records = [
    {number:1, cells:header},
    ...Array.from({length:100}, (_,i) => ({number:i+2, cells:['','2.75','','New customer','new@example.com']})),
    {number:102, cells:['','3.50','','Other name','new@example.com']},
    {number:103, cells:['','4.50','1','','']},
  ];
  const options = {create:true, create_related:true};
  const rows = previewImport(store, 'orders', records, options);
  const customers = store.collection('customers');
  const existingLinks = [...customers.records[0].links.orders];
  const count = customers.records.length;
  const job = prepareImportJob(store, 'orders', rows);
  while (job.status === 'running') advanceImportJob(store, job);
  const {results} = job;
  assert.equal(job.related, 1);
  assert.equal(customers.records.length, count + 1);
  const orderKey = row => recordKey(store.collection('orders'), row);
  assert.deepEqual(customers.records.at(-1).links.orders, results.slice(0,100).map(orderKey));
  assert.deepEqual(customers.records[0].links.orders, [...existingLinks, orderKey(results[101])]);
  assert.equal(results[100].message, 'The operation conflicts with a database constraint.');
  assert.equal(results[101].status, 'saved');
  const blocked = previewImport(store, 'orders', [records[0],
    {number:2, cells:['','1','','Uncommitted','uncommitted@example.com']}], options);
  store.collection('orders').canCreate = false;
  assert.equal(finishImport(store, 'orders', blocked)[0].status, 'invalid');
  assert.equal(customers.records.length, count + 1);
  assert.equal(store.activity[0].outcome, 'failure');
  assert.equal(store.activity[1].collection, 'orders');
});

test('queued imports preserve permissions and revisions across pause, reload and retry', () => {
  let store = new Store(seed);
  const rows = previewImport(store, 'products', sheet([
    ['id','name','category','price'],
    ...Array.from({length:50}, (_,i) => ['', 'Item ' + i, 'Accessories', '2.75']),
    ['', 'Invalid', '', ''],
    ['1', 'Rename', '', ''],
    ['', 'Try again', 'Accessories', '1.50'],
  ]), {create:true, overwrite:true});
  // Mutating the displayed preview cannot expand or alter the approved writes.
  rows[0].changes[0].after = 'Unapproved';
  rows[50].status = 'ready';
  let job = startImportJob(store, 'products', rows, new URLSearchParams());
  assert.equal(job.total, 52);
  assert.throws(() => startImportJob(store, 'products', rows, new URLSearchParams()), /expired/);
  advanceJob(store, job);
  assert.equal(job.succeeded, 50);
  assert.equal(store.collection('products').records[8].values.name, 'Item 0');
  controlJob(job, 'pause');
  store = new Store(seed, JSON.parse(JSON.stringify(store.snapshot())));
  job = store.jobs[0];
  const products = store.collection('products');
  advanceJob(store, job);
  assert.equal(job.status, 'paused');
  assert.equal(job.succeeded, 50);
  controlJob(job, 'resume');
  products.canEdit = false;
  advanceJob(store, job);
  assert.equal(job.status, 'stopped');
  assert.equal(job.succeeded, 50);
  products.canEdit = true;
  store.save('products', rows[51].key, {name:'Intervening edit'}, {});
  store.collection('products').canCreate = false;
  controlJob(job, 'resume');
  advanceJob(store, job);
  assert.equal(job.status, 'completed');
  assert.equal(errorReport(job), 'row,status\r\n53,409\r\n54,403\r\n');
  store.collection('products').canCreate = true;
  controlJob(job, 'retry');
  advanceJob(store, job);
  assert.equal(job.succeeded, 51);
  assert.equal(errorReport(job), 'row,status\r\n53,409\r\n');
  assert.equal(job.results.length, 52);
  assert.deepEqual(job.results.slice(-2).map(row => row.status), ['conflict', 'saved']);
  const {records} = store.collection('products');
  assert.equal(records[0].values.name, 'Intervening edit');
  assert.equal(records.at(-1).values.name, 'Try again');
  assert.equal(records.length, 59);
});

test('cancelling an import releases unprocessed and failed writes but keeps successes', () => {
  const store = new Store(seed);
  const rows = previewImport(store, 'products', sheet([
    ['id','name','category','price'],
    ['', 'First', 'Accessories', '2.75'],
    ['1', 'Blocked', '', ''],
    ['', 'Unprocessed', 'Decor', '3.50'],
  ]), {create:true, overwrite:true});
  const job = startImportJob(store, 'products', rows, new URLSearchParams());
  store.collection('products').writable.edit = [];
  advanceImportJob(store, job, 2);
  assert.equal(job.succeeded, 1);
  assert.equal(job.failed.length, 1);
  controlJob(job, 'cancel');
  controlJob(job, 'retry');
  advanceJob(store, job);
  assert.equal(job.status, 'cancelled');
  assert.equal(store.collection('products').records.at(-1).values.name, 'First');
  assert.doesNotMatch(JSON.stringify(job), /First|Blocked|Unprocessed|revision/);
});

test('orders share one guarded customer through restart, failures and retries', () => {
  let store = new Store(seed);
  const records = [
    {number:1, cells:['orders.id','orders.total','customers.name','customers.email']},
    ...Array.from({length:3}, (_,i) => ({number:i+2, cells:['','2.75','Shared','shared@example.com']})),
  ];
  const rows = previewImport(store, 'orders', records, {create:true, create_related:true});
  let job = startImportJob(store, 'orders', rows, new URLSearchParams());
  const count = store.collection('customers').records.length;
  store.collection('orders').canCreate = false;
  advanceImportJob(store, job, 1);
  assert.equal(store.collection('customers').records.length, count);
  assert.equal(job.related, 0);
  store.collection('orders').canCreate = true;
  advanceImportJob(store, job, 1);
  assert.equal(job.related, 1);
  store = new Store(seed, JSON.parse(JSON.stringify(store.snapshot())));
  job = store.jobs[0];
  advanceJob(store, job);
  assert.equal(job.succeeded, 2);
  assert.deepEqual(job.failed, [{row:2, status:403}]);
  const customer = store.collection('customers').records.at(-1);
  store.save('customers', customer.key, {name:'Changed'}, {});
  controlJob(job, 'retry');
  advanceJob(store, job);
  assert.deepEqual(job.failed, [{row:2, status:409}]);
  store.save('customers', customer.key, {name:'Shared'}, {});
  controlJob(job, 'retry');
  advanceJob(store, job);
  assert.equal(job.succeeded, 3);
  assert.equal(job.related, 1);
  assert.doesNotMatch(JSON.stringify(job), /shared@example.com|Shared|revision/);
  const customers = store.collection('customers').records;
  assert.equal(customers.length, count + 1);
  assert.equal(new Set(customers.at(-1).links.orders).size, 3);
  const report = importPage(store.collection('orders'), {rows:job.results, applied:true, related:job.related},
    {t:(text, opts) => text.replace('{count}', opts?.count), e:escapeHTML, back:'#', heading:'Import'});
  assert.match(report, /Related records created: 1/);
});

test('restoring empty links on a new product preserves its approved revision', () => {
  const store = new Store(seed);
  const key = store.save('products', null, {name:'New product', category:'Other', price:'1.50'}, {});
  const {id} = store.record('products', key).values;
  const rows = previewImport(store, 'products', sheet([['id','stock'], [id,'9']]), {overwrite:true});
  startImportJob(store, 'products', rows, new URLSearchParams());
  const restored = new Store(seed, JSON.parse(JSON.stringify(store.snapshot())));
  advanceJob(restored, restored.jobs[0]);
  assert.equal(restored.jobs[0].succeeded, 1);
  assert.equal(restored.record('products', key).values.stock, '9');
});
