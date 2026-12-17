const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {tmpdir} = require('node:os');
const {createHmac} = require('node:crypto');
const {once} = require('node:events');
const {createServer} = require('node:http');
const {editor} = require('../windows/proxy.cjs');
const sample = {nodes: [{type: 'WiCiLoadImage', id: 1}], links: [], version: 0.4};
const file = name => '/api/userdata/' + encodeURIComponent('workflows/' + name + '.json');
const list = '/api/userdata?dir=workflows&recurse=true&full_info=true';
const post = data => ({method:'POST', body:JSON.stringify(data)});

async function setup(t, key = 'test') {
  const root = await fs.mkdtemp(join(tmpdir(), 'wici-test-workflows-'));
  const forwarded = [];
  async function listen(server) {
    server.listen(0,'127.0.0.1');
    await once(server, 'listening');
    t.after(() => {server.close(); server.closeAllConnections();});
    return server.address().port;
  }
  const box = await listen(createServer(async (req, res) => {
    if (req.url === '/wici/transfer/workflow-proof') {
      let challenge = '';
      for await (const chunk of req) challenge += chunk;
      const [nonce, signature] = challenge.split(':');
      const mac = prefix => createHmac('sha256', 'test').update(prefix + nonce).digest('hex');
      if (signature !== mac('wici-local:')) return res.writeHead(403).end();
      return res.end(JSON.stringify({proof:mac('wici-workflows:')}));
    }
    forwarded.push(req.url);
    req.pipe(res);
  }));
  const origin = 'http://127.0.0.1:' + await listen(editor(root, key, box));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const request = (path, opts = {}) => fetch(origin + path, {...opts, headers:{
    Origin:origin, 'Sec-Fetch-Site':'same-origin', ...opts.headers,
  }});
  return {root, request, forwarded};
}

test('native list, read, Save As and Save use Windows with history and metadata', async t => {
  const {root, request, forwarded} = await setup(t);
  await fs.writeFile(join(root, '示例.json'), '\uFEFF' + JSON.stringify(sample));
  await fs.writeFile(join(root, '示例-api.json'), JSON.stringify(sample));
  await fs.writeFile(join(root, 'other.json'), '{}');
  await fs.writeFile(join(root, 'bad.json'), 'not json');
  assert.deepEqual((await (await request(list)).json()).map(i => i.path), ['示例.json']);
  assert.deepEqual(await (await request(file('示例'))).json(), sample);
  const path = file('演示/草稿');
  const saved = await (await request(path + '?overwrite=false&full_info=true', post(sample))).json();
  assert.equal(saved.path, 'workflows/演示/草稿.json');
  assert.ok(saved.size && saved.modified && saved.created);
  assert.equal((await request(path + '?overwrite=false', post(sample))).status, 409);
  assert.equal((await request(path, post({...sample, nodes:[]}))).status, 200);
  const history = join(root, '.history', '演示');
  const [backup] = await fs.readdir(history);
  assert.deepEqual(JSON.parse(await fs.readFile(join(history, backup))), sample);
  assert.deepEqual((await (await request(list)).json()).map(i => i.path).sort(), ['演示/草稿.json','示例.json']);
  assert.deepEqual(forwarded, []);
});

test('native move and delete preserve earlier revisions and never replace a conflicting file', async t => {
  const {root, request} = await setup(t);
  const src = file('v1'), dest = file('v2');
  const move = src + '/move/' + dest.split('/').pop();
  await request(src, post(sample));
  await request(dest, post({...sample, nodes:[]}));
  assert.equal((await request(move + '?overwrite=false', post(null))).status, 409);
  assert.equal((await request(move, post(null))).status, 200);
  assert.equal((await request(src)).status, 404);
  assert.deepEqual(await (await request(dest)).json(), sample);
  assert.equal((await request(dest,{method:'DELETE'})).status, 204);
  assert.equal((await fs.readdir(join(root,'.history'))).length, 2);
  assert.deepEqual(await (await request(list)).json(), []);
});

test('native index is local, hidden from workflow list and distinct from graphs', async t => {
  const {request, forwarded} = await setup(t);
  const index = file('.index');
  assert.equal((await request(index)).status, 404);
  const data = {favorites:['draft']};
  await request(index, post(data));
  assert.deepEqual(await (await request(index)).json(), data);
  assert.deepEqual(await (await request(list)).json(), []);
  assert.deepEqual(forwarded, []);
});

test('unsafe filenames, invalid graphs, cross-store moves and links fail locally', async t => {
  const {root, request, forwarded} = await setup(t);
  for (const name of ['../a', 'a\\b', 'a:b', 'NUL', 'x-api', '..', '.history/a', 'example.', 'dir/./bad'])
    assert.equal((await request(file(name), post(sample))).status, 400, name);
  assert.equal((await request(file('valid'), post({}))).status, 400);
  assert.equal((await request(file('a') + '/move/config.json', post(null))).status, 400);
  await fs.symlink(root, join(root,'link'), 'junction');
  assert.equal((await request(file('link/escape'), post(sample))).status, 403);
  assert.deepEqual(forwarded, []);
});

test('multiple Save As requests cannot overwrite a competing save', async t => {
  const {request} = await setup(t);
  const results = await Promise.all([1,2].map(value => request(file('draft') + '?overwrite=false',post({...sample, value}))));
  assert.deepEqual(results.map(r => r.status).sort(), [200,409]);
});
test('unpaired, cross-origin and navigation requests cannot read or modify local graphs', async t => {
  const {request, forwarded} = await setup(t, 'wrong');
  assert.equal((await request(list)).status, 503);
  assert.equal((await request(file('draft'), post(sample))).status, 503);
  assert.equal((await request(list,{headers:{Origin:'https://example.org'}})).status, 403);
  assert.equal((await request(list,{headers:{'Sec-Fetch-Site':'none'}})).status, 403);
  assert.deepEqual(forwarded, []);
});
test('normal ComfyUI requests and unrelated userdata pass through', async t => {
  const {request, forwarded} = await setup(t);
  const urls = ['/api/userdata?dir=subgraphs','/api/userdata/user.css','/api/prompt','/system_stats'];
  for (const url of urls) assert.equal(await (await request(url,post(sample))).text(), JSON.stringify(sample));
  assert.deepEqual(forwarded, urls);
});
