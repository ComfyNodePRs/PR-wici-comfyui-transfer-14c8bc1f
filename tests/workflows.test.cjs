const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {tmpdir} = require('node:os');
const {createHmac} = require('node:crypto');
const {once} = require('node:events');
const {library, workflowServer} = require('../windows/workflows.cjs');
const sample = {nodes: [{type: 'WiCiLoadImage', id: 1}], links: [], version: 0.4};

async function setup(t) {
  const root = await fs.mkdtemp(join(tmpdir(), 'wici-test-workflows-'));
  t.after(() => fs.rm(root, {recursive: true, force: true}));
  return {root, run: library(root)};
}
test('visual workflows only, including UTF-8 BOM and Chinese names', async t => {
  const {run, root} = await setup(t);
  await fs.writeFile(join(root, '示例.json'), '\uFEFF' + JSON.stringify(sample));
  await fs.writeFile(join(root, '示例-api.json'), JSON.stringify(sample));
  await fs.writeFile(join(root, 'other.json'), '{}');
  await fs.writeFile(join(root, 'bad.json'), 'not json');
  const list = await run({op: 'list'});
  assert.deepEqual(list.map(i => i.name), ['示例']);
  assert.deepEqual((await run({op: 'open', name: '示例'})).workflow, sample);
});
test('preserves revisions across edit, rename, archive and restore', async t => {
  const {run} = await setup(t);
  const a = await run({op: 'save', name: 'v1', workflow: sample});
  await assert.rejects(run({op: 'save', name: 'v1', workflow: sample}), {code: 'EEXIST'});
  const b = await run({op: 'save', ...a, workflow: {...sample, nodes: []}});
  const moved = await run({op: 'rename', ...b, to: 'v2'});
  await run({op: 'archive', ...moved});
  assert.equal((await run({op: 'list'})).length, 0);
  const history = await run({op: 'list', archived: true});
  assert.equal(history.length, 2);
  const prior = history.find(h => h.revision === a.revision);
  const restored = await run({op: 'open', archived: true, name: prior.name});
  assert.deepEqual(restored.workflow, sample);
  await run({op: 'save', name: 'restored', workflow: restored.workflow});
  assert.equal((await run({op: 'list'}))[0].name, 'restored');
});
test('stale tabs and external edits cannot overwrite a later save', async t => {
  const {run, root} = await setup(t);
  const entry = await run({op: 'save', name: 'draft', workflow: sample});
  const changes = [1,2].map(value => run({op: 'save', ...entry, workflow: {...sample, value}}));
  const results = await Promise.allSettled(changes);
  assert.equal(results[0].status, 'fulfilled');
  assert.equal(results[1].reason.status, 409);
  await fs.writeFile(join(root,'draft.json'), JSON.stringify({...sample, value: 3}));
  await assert.rejects(run({op: 'archive', ...results[0].value}), {status: 409});
  assert.equal((await run({op: 'open', name: 'draft'})).workflow.value, 3);
});
test('disallows unsafe paths, reserved names and non-workflow data', async t => {
  const {run} = await setup(t);
  for (const name of ['../a', 'a\\b', 'a:b', 'NUL', 'x-api', '..', 'foo.json', '.history', 'example.'])
    await assert.rejects(run({op: 'save', name, workflow: sample}), {status: 400});
  await assert.rejects(run({op: 'save', name: 'valid', workflow: {}}), {status: 400});
});
test('local listener rejects unpaired or cross-origin requests', async t => {
  const {root} = await setup(t);
  const key = 'dummy';
  const s = workflowServer(root, key, 0);
  s.listen(0, '127.0.0.1');
  await once(s, 'listening');
  t.after(()=>s.close());
  const url = 'http://127.0.0.1:' + s.address().port + '/workflows';
  const headers = {Origin: 'http://127.0.0.1:8189', 'Content-Type': 'application/json'};
  const {nonce} = await (await fetch(url, {headers})).json();
  const opts = {method: 'POST', headers, body: JSON.stringify({op:'list'})};
  assert.equal((await fetch(url, opts)).status, 403);
  headers['X-WiCi-Proof'] = createHmac('sha256', key).update('wici-workflows:' + nonce).digest('hex');
  assert.deepEqual(await (await fetch(url, opts)).json(), []);
  headers.Origin = 'https://example.org';
  assert.equal((await fetch(url, opts)).status, 403);
});
