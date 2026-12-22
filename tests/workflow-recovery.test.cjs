const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {tmpdir} = require('node:os');
const {spawnSync} = require('node:child_process');
const {library} = require('../windows/workflows.cjs');

const graph = {nodes: [{id:1, type:'LoadImage'}], links:[]};
const encode = value => Buffer.from(JSON.stringify(value));
const save = (path, value = graph) => ({method:'POST', path, body:encode(value), query:new URLSearchParams()});
const open = path => ({method:'GET', path});
const list = {listing:true, path:'', query:new URLSearchParams('recurse=true')};
const pending = '.wici-' + 'd'.repeat(32) + '.tmp';
async function fixture(t) {
  const root = await fs.mkdtemp(join(tmpdir(), 'wici-workflow-recovery-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  return root;
}
async function recovered(root, name) {
  const run = library(root);
  assert.ok((await run(list)).includes(name));
  assert.deepEqual(await run(open(name)), graph);
  assert.equal((await fs.lstat(join(root, name))).nlink, 1);
  const next = {...graph, revision:2};
  await run(save(name, next));
  assert.deepEqual(await library(root)(open(name)), next);
}

for (const move of [false, true]) {
  test((move ? 'move' : 'create') + ' reports cleanup failure and recovers after restart', async t => {
    const root = await fixture(t);
    const run = library(root);
    await run(save(move ? 'source.json' : 'other.json'));
    const unlink = fs.unlink;
    const fault = t.mock.method(fs, 'unlink', async file => {
      if (file.endsWith('.tmp')) throw Object.assign(new Error('temporary file busy'), {code:'EBUSY'});
      return unlink(file);
    });
    const op = move ? {...save('source.json'), to:'dir/target.json'} : save('dir/target.json');
    await assert.rejects(run(op), {code:'EBUSY'});
    const blocked = library(root);
    await assert.rejects(blocked(open('dir/target.json')), {status:503});
    assert.deepEqual(await blocked(list), [move ? 'source.json' : 'other.json']);
    if (move) assert.deepEqual(await blocked(open('source.json')), graph);
    fault.mock.restore();
    await recovered(root, 'dir/target.json');
    if (move) assert.deepEqual(await library(root)(open('source.json')), graph);
    assert.deepEqual(await fs.readdir(join(root, 'dir')), ['target.json']);
  });
}

test('a process exiting after link cannot strand a move or discard its source', async t => {
  const root = await fixture(t);
  await library(root)(save('source.json'));
  const child = spawnSync(process.execPath, ['-e', [
    "const fs = require('node:fs/promises');",
    "const link = fs.link;",
    "fs.link = async (...args) => {await link(...args); process.exit(42);};",
    "require(process.argv[1]).library(process.argv[2])({method:'POST',path:'source.json',to:'copy.json',query:new URLSearchParams()});",
  ].join('\n'), require.resolve('../windows/workflows.cjs'), root], {timeout:10000});
  assert.equal(child.status, 42, child.stderr?.toString());
  assert.equal((await fs.lstat(join(root,'copy.json'))).nlink, 2);
  assert.deepEqual(await library(root)(open('copy.json')), graph);
  await recovered(root, 'copy.json');
  assert.deepEqual(await library(root)(open('source.json')), graph);
});

test('unknown and additional links stay blocked, even next to a lookalike temporary file', async t => {
  const root = await fixture(t);
  const run = library(root);
  await run(save('a.json'));
  const a = join(root, 'a.json'), other = join(root, 'other.json'), tmp = join(root, pending);
  await fs.link(a, other);
  await fs.writeFile(tmp, encode(graph));
  await fs.writeFile(join(root,'.wici-partial.tmp'), encode(graph));
  const unsafe = {status:403};
  await assert.rejects(run(open('a.json')), unsafe);
  await assert.rejects(run(save('a.json')), unsafe);
  assert.deepEqual(await run(list), []);
  assert.deepEqual(await fs.readFile(tmp), encode(graph));
  await fs.unlink(tmp);
  await fs.link(a, tmp);
  await assert.rejects(run(open('a.json')), unsafe);
  assert.equal((await fs.lstat(tmp)).nlink, 3);
  await fs.unlink(other);
  await recovered(root, 'a.json');
});

test('a valid but changed destination must not cause source deletion', async t => {
  const root = await fixture(t);
  const run = library(root);
  await run(save('source.json'));
  const target = join(root, 'dest.json');
  const unlink = fs.unlink;
  t.mock.method(fs, 'unlink', async file => {
    await unlink(file);
    if (file.endsWith('.tmp')) await fs.writeFile(target, encode({...graph, concurrent:true}));
  });
  await assert.rejects(run({...save('source.json'), to:'dest.json'}), {status:409});
  assert.deepEqual(await run(open('source.json')), graph);
  assert.equal((await run(open('dest.json'))).concurrent, true);
});

test('a failed history publish keeps both originals intact on overwrite', async t => {
  const root = await fixture(t);
  const run = library(root);
  const original = {...graph, version:1};
  await run(save('source.json'));
  await run(save('target.json', original));
  const unlink = fs.unlink;
  t.mock.method(fs, 'unlink', async file => {
    if (file.endsWith('.tmp')) throw new Error('history locked');
    await unlink(file);
  });
  await assert.rejects(run({...save('source.json'), to:'target.json'}), /history locked/);
  assert.deepEqual(await run(open('source.json')), graph);
  assert.deepEqual(await run(open('target.json')), original);
});

test('losing a Save As race preserves the winner and removes the unpublished temp', async t => {
  const root = await fixture(t);
  const run = library(root);
  const link = fs.link;
  t.mock.method(fs, 'link', async (tmp, dest) => {
    await fs.writeFile(dest, encode(graph));
    return link(tmp, dest);
  });
  await assert.rejects(run(save('new.json', {...graph, other:1})), {code:'EEXIST'});
  assert.deepEqual(await run(open('new.json')), graph);
  assert.deepEqual(await fs.readdir(root), ['new.json']);
});

test('recovery rejects unexpected links added before or during cleanup', async t => {
  const root = await fixture(t);
  const run = library(root);
  await run(save('test.json'));
  const path = join(root,'test.json'), extra = join(root,'extra.json');
  const tmp = join(root, pending);
  await fs.link(path, tmp);
  const stat = fs.lstat;
  const fault = t.mock.method(fs, 'lstat', async (file, options) => {
    const result = await stat(file, options);
    if (file === tmp) await fs.link(path, extra);
    return result;
  });
  await assert.rejects(run(open('test.json')), {status:403});
  fault.mock.restore();
  assert.equal((await stat(tmp)).nlink, 3);
  await fs.unlink(extra);
  const unlink = fs.unlink;
  t.mock.method(fs, 'unlink', async file => {
    await fs.link(path, extra);
    await unlink(file);
  });
  await assert.rejects(run(open('test.json')), {status:403});
  assert.equal((await stat(extra)).nlink, 2);
});

test('NTFS case-only rename still leaves a readable workflow', {skip:process.platform !== 'win32'}, async t => {
  const root = await fixture(t);
  const run = library(root);
  await run(save('example.json'));
  await run({...save('example.json'), to:'Example.json'});
  assert.deepEqual(await run(list), ['Example.json']);
  assert.deepEqual(await run(open('Example.json')), graph);
});
