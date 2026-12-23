const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {tmpdir} = require('node:os');
const {receive, filename} = require('../windows/receiver.cjs');

test('an editor port stays with its original pairing after reconnect and re-pair', async t => {
  const {claimOrigin} = require('../windows/receiver.cjs');
  const dir = await fs.mkdtemp(join(tmpdir(), 'wici-origin-'));
  t.after(() => fs.rm(dir,{recursive:true,force:true}));
  const a = 'a'.repeat(64), b = 'b'.repeat(64), pairing = '1'.repeat(32);
  assert.equal(await claimOrigin(dir,8189,a,pairing),true);
  assert.equal(await claimOrigin(dir,8189,a,pairing),true);
  assert.equal(await claimOrigin(dir,8189,b,pairing),false);
  assert.equal(await claimOrigin(dir,8189,a,'2'.repeat(32)),false);
  const claims = await Promise.all([a,b].map(id => claimOrigin(dir,51341,id,pairing)));
  assert.equal(claims.filter(Boolean).length,1);
});

const data = Buffer.from('complete original');
const entry = {id: 'a'.repeat(64), name: 'panda.png', size: data.length,
  sha256: createHash('sha256').update(data).digest('hex')};
async function setup(t) {
  const dir = await fs.mkdtemp(join(tmpdir(), 'wici-recv-'));
  t.after(() => fs.rm(dir, {recursive: true, force: true}));
  return dir;
}
const response = (body = data) => new Response(body, {headers: {'content-length': body.length}});

test('rejects path components, device names and executable files', () => {
  for (const name of ['../../a.png', 'a:b.png', 'NUL.png', 'f\\g.mp4', 'x.exe'])
    assert.throws(() => filename({...entry, name}));
});
test('resumes partial data, then acknowledges', async t => {
  const dir = await setup(t);
  await fs.writeFile(join(dir, '.wici-' + entry.id + '.part'), data.subarray(0, 4));
  let ack = false;
  await receive(entry, dir, async (url, options) => {
    if (url.startsWith('/ack/')) {
      assert.deepEqual(await fs.readFile(join(dir, entry.name)), data);
      ack = true;
      return;
    }
    assert.equal(options.headers.Range, 'bytes=4-');
    return new Response(data.subarray(4), {status: 206, headers: {
      'content-length': data.length - 4, 'content-range': 'bytes 4-16/17'}});
  });
  assert(ack);
  assert.deepEqual(await fs.readdir(dir), [entry.name]);
});
test('a lost ACK never duplicates files or overwrites another image', async t => {
  const dir = await setup(t);
  await fs.writeFile(join(dir, entry.name), 'older');
  await assert.rejects(receive(entry, dir, async url => {
    if (url.startsWith('/ack/')) throw Error('lost');
    return response();
  }), /lost/);
  await receive(entry, dir, async url => {assert(url.startsWith('/ack/'));});
  assert.equal((await fs.readdir(dir)).length, 2);
  assert.equal(await fs.readFile(join(dir, entry.name), 'utf8'), 'older');
});
test('corrupt file is never published or acknowledged', async t => {
  const dir = await setup(t);
  await assert.rejects(receive(entry, dir, async url => {
    assert(url.startsWith('/file/'));
    return response(Buffer.alloc(data.length));
  }), /SHA-256/);
  assert.deepEqual(await fs.readdir(dir), []);
});
