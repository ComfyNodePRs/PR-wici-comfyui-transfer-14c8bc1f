'use strict';
// Private Windows loopback API. Only visual ComfyUI graphs in the workflow directory.
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {createHash, createHmac, randomBytes, timingSafeEqual} = require('node:crypto');
const {createServer} = require('node:http');

const EDITOR = 'http://127.0.0.1:8189';
const PORT = 18189;
const LIMIT = 16 * 1024 * 1024;
function fail(status, message) {
  throw Object.assign(new Error(message), {status});
}
function nameOf(name) {
  if (typeof name !== 'string' || !name || name.length > 155 || name !== name.trim() ||
      /[\x00-\x1f<>:"/\\|?*]/.test(name) || /^(?:\.|(?:con|prn|aux|nul|com[0-9]|lpt[0-9]) *(?:\.|$))/i.test(name)
      || /(?:[. ]|-api|\.json)$/i.test(name)) fail(400, 'name');
  return name;
}
function graph(data) {
  if (!data || !Array.isArray(data.nodes) || !Array.isArray(data.links) ||
      !data.nodes.every(n => n && typeof n.type === 'string' && n.id != null)) fail(400, 'graph');
  return data;
}
async function folder(dir) {
  await fs.mkdir(dir, {recursive: true});
  const meta = await fs.lstat(dir);
  if (!meta.isDirectory() || meta.isSymbolicLink()) fail(403, 'directory');
  return dir;
}
function revision(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}
async function read(dir, name) {
  const file = join(dir, nameOf(name) + '.json');
  const meta = await fs.lstat(file);
  if (!meta.isFile() || meta.isSymbolicLink() || meta.nlink !== 1 || meta.size > LIMIT) fail(403, 'file');
  const bytes = await fs.readFile(file);
  const workflow = graph(JSON.parse(bytes.toString('utf8').replace(/^\uFEFF/, '')));
  return {name, revision: revision(bytes), modified: meta.mtimeMs, workflow, bytes};
}
async function publish(dir, name, contents, replace = false) {
  const target = join(dir, nameOf(name) + '.json');
  const tmp = join(dir, '.wici-' + randomBytes(16).toString('hex') + '.tmp');
  const file = await fs.open(tmp, 'wx');
  try {
    try {
      await file.writeFile(contents);
      await file.sync();
    } finally {
      await file.close();
    }
    if (replace) await fs.rename(tmp, target);
    else await fs.link(tmp, target);
  } finally {
    await fs.unlink(tmp).catch(() => {});
  }
}

function library(root) {
  const history = join(root, '.history');
  async function action(input) {
    const {op, name, archived = false} = input;
    await folder(root);
    const dir = archived ? await folder(history) : root;
    if (op === 'list') {
      const items = [];
      for (const f of await fs.readdir(dir, {withFileTypes: true})) {
        if (!f.isFile() || !f.name.endsWith('.json') || /-api\.json$/i.test(f.name)) continue;
        try {
          const {name, revision, modified} = await read(dir, f.name.slice(0, -5));
          items.push({name, revision, modified});
        } catch (e) {
          if (!(e instanceof SyntaxError || e.status || e.code === 'ENOENT')) throw e;
        }
      }
      return items.sort((a, b) => b.modified - a.modified);
    }
    if (op === 'open') {
      const {workflow, revision} = await read(dir, name);
      return {workflow, revision};
    }
    if (archived || !['save', 'archive', 'rename'].includes(op)) fail(400, 'action');
    let prior;
    if (input.revision || op !== 'save') {
      prior = await read(root, name);
      if (prior.revision !== input.revision) fail(409, 'changed');
    }
    if (op === 'rename') {
      await publish(root, input.to, prior.bytes);
      if ((await read(root, name)).revision !== prior.revision) fail(409, 'changed');
      await fs.unlink(join(root, name + '.json'));
      return {name: input.to, revision: prior.revision};
    }
    const bytes = op === 'save' ? Buffer.from(JSON.stringify(graph(input.workflow), null, 2)) : null;
    if (bytes?.length > LIMIT) fail(413, 'size');
    if (prior && (!bytes || !prior.bytes.equals(bytes))) {
      const backup = name.slice(0, 116) + ' · ' + new Date().toISOString().replace(/[:.]/g, '-') +
        '-' + randomBytes(3).toString('hex');
      await publish(await folder(history), backup, prior.bytes);
      // External editors can change a file while its backup is being written.
      if ((await read(root, name)).revision !== prior.revision) fail(409, 'changed');
    }
    if (op === 'archive') {
      await fs.unlink(join(root, name + '.json'));
      return {name};
    }
    if (!prior?.bytes.equals(bytes)) await publish(root, name, bytes, !!prior);
    return {name, revision: revision(bytes)};
  }
  // Serialize operations from different tabs, including compare-and-write.
  let tail = Promise.resolve();
  return input => {
    const result = tail.then(() => action(input));
    tail = result.catch(() => {});
    return result;
  };
}

function workflowServer(root, secret, port = PORT) {
  const run = library(root);
  const nonce = randomBytes(32).toString('hex');
  const signature = createHmac('sha256', secret).update('wici-local:' + nonce).digest('hex');
  const proof = createHmac('sha256', secret).update('wici-workflows:' + nonce).digest('hex');
  return createServer({requestTimeout: 15000}, async (req, res) => {
    const send = (code, data) => {
      res.writeHead(code, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'});
      res.end(JSON.stringify(data));
    };
    if (req.headers.host !== '127.0.0.1:' + (port || req.socket.localPort) ||
        req.headers.origin !== EDITOR || req.url !== '/workflows') return send(403, {});
    res.setHeader('Access-Control-Allow-Origin', EDITOR);
    res.setHeader('Vary', 'Origin');
    if (req.method === 'OPTIONS') {
      res.setHeader('Access-Control-Allow-Methods', 'GET, POST');
      res.setHeader('Access-Control-Allow-Headers', 'Content-Type, X-WiCi-Proof');
      return send(204);
    }
    if (req.method === 'GET') return send(200, {nonce, signature});
    const token = req.headers['x-wici-proof'] || '';
    if (req.method !== 'POST' || !/^[0-9a-f]{64}$/.test(token) ||
        !timingSafeEqual(Buffer.from(token), Buffer.from(proof))) return send(403, {});
    if (req.headers['content-type'] !== 'application/json') return send(415, {});
    if (Number(req.headers['content-length']) > LIMIT) return send(413, {error: 'size'});
    try {
      const chunks = [];
      let total = 0;
      for await (const chunk of req) {
        total += chunk.length;
        if (total > LIMIT) return send(413, {error: 'size'});
        chunks.push(chunk);
      }
      const input = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (!input || typeof input !== 'object') fail(400, 'action');
      send(200, await run(input));
    } catch (e) {
      if (e.code === 'EEXIST') send(409, {error: 'exists'});
      else if (e.code === 'ENOENT') send(404, {error: 'missing'});
      else if (e instanceof SyntaxError) send(400, {error: 'graph'});
      else send(e.status || 500, {error: e.status ? e.message : 'io'});
    }
  });
}
module.exports = {library, workflowServer, PORT};
