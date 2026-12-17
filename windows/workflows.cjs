'use strict';
// Store the native ComfyUI workflows namespace on the paired Windows account.
const fs = require('node:fs/promises');
const {join} = require('node:path');
const {randomBytes} = require('node:crypto');

const LIMIT = 16 * 1024 * 1024;
const INDEX = '.index.json';
function fail(status, message) {
  throw Object.assign(new Error(message), {status});
}
function component(name) {
  if (!name || name.length > 180 || name !== name.trim() || /[\x00-\x1f<>:"/\\|?*]|^\.|\.$/.test(name) ||
      /^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)/i.test(name)) fail(400, 'Invalid workflow name');
  return name;
}
function parts(path, directory = false) {
  const names = path.split('/');
  if (names.length > 24 || path.length > 1024) fail(400, 'Invalid workflow path');
  if (!directory) {
    const leaf = names.pop();
    if (path !== INDEX) {
      if (!/\.json$/i.test(leaf) || /-api\.json$/i.test(leaf)) fail(400, 'Expected workflow JSON');
      component(leaf.slice(0, -5));
    }
  }
  return names.map(component);
}
async function folder(root, names, create) {
  let dir = root;
  for (const name of ['', ...names]) {
    dir = join(dir, name);
    if (create) await fs.mkdir(dir).catch(e => { if (e.code !== 'EEXIST') throw e; });
    const meta = await fs.lstat(dir);
    if (!meta.isDirectory() || meta.isSymbolicLink()) fail(403, 'Unsafe directory');
  }
  return dir;
}
function parse(bytes, path) {
  if (bytes.length > LIMIT) fail(413, 'Workflow too large');
  const data = JSON.parse(bytes.toString('utf8').replace(/^\uFEFF/, ''));
  if (!data || typeof data !== 'object' || (path !== INDEX &&
      (!Array.isArray(data.nodes) || !Array.isArray(data.links) ||
       !data.nodes.every(n => n && typeof n.type === 'string' && n.id != null)))) fail(400, 'Invalid workflow');
  return data;
}
async function read(root, path) {
  await folder(root, parts(path), false);
  const file = join(root, path);
  const meta = await fs.lstat(file);
  if (!meta.isFile() || meta.isSymbolicLink() || meta.nlink !== 1 || meta.size > LIMIT) fail(403, 'Unsafe file');
  const bytes = await fs.readFile(file);
  const data = parse(bytes, path);
  return {data, bytes, info: {path, size: meta.size, modified: Math.floor(meta.mtimeMs), created: Math.floor(meta.birthtimeMs)}};
}
async function publish(dir, name, contents, replace) {
  const target = join(dir, name);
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

async function list(root, path, query, v2) {
  const results = [];
  const base = path ? parts(path, true) : [];
  const recurse = v2 || query.get('recurse') === 'true';
  async function visit(names) {
    const dir = await folder(root, names, false);
    for (const entry of await fs.readdir(dir, {withFileTypes: true})) {
      const name = entry.name;
      if (name.startsWith('.') || entry.isSymbolicLink()) continue;
      const child = [...names, name];
      const relative = child.join('/');
      try {
        if (entry.isDirectory() && recurse) {
          parts(relative, true);
          if (v2) results.push({type: 'directory', name, path: 'workflows/' + relative});
          await visit(child);
        } else if (entry.isFile() && /\.json$/i.test(name) && !/-api\.json$/i.test(name)) {
          const {info} = await read(root, relative);
          const short = child.slice(base.length).join('/');
          if (v2) results.push({type: 'file', name, path: 'workflows/' + relative, size: info.size, modified: info.modified / 1000});
          else if (query.get('full_info') === 'true') results.push({...info, path: short});
          else results.push(query.get('split') === 'true' ? [short, ...short.split('/')] : short);
        }
      } catch (e) {
        if (!(e instanceof SyntaxError || e.status || e.code === 'ENOENT')) throw e;
      }
    }
  }
  await visit(base);
  return results;
}

function library(root) {
  async function backup(file) {
    if (file.info.path === INDEX) return;
    const dir = await folder(root, ['.history', ...parts(file.info.path)], true);
    const name = file.info.path.split('/').pop().slice(0, -5).slice(0, 116);
    const stamp = new Date().toISOString().replace(/[:.]/g, '-') + '-' + randomBytes(3).toString('hex');
    await publish(dir, name + ' · ' + stamp + '.json', file.bytes, false);
  }
  async function unchanged(file) {
    if (!(await read(root, file.info.path)).bytes.equals(file.bytes)) fail(409, 'Workflow changed');
  }
  async function action({method, path, to, query, v2, listing, body}) {
    await folder(root, [], true);
    if (listing) return list(root, path, query, v2);
    if (method === 'GET') return (await read(root, path)).data;
    if (method === 'DELETE') {
      const file = await read(root, path);
      await backup(file);
      await unchanged(file);
      await fs.unlink(join(root, path));
      return;
    }
    const source = to ? await read(root, path) : null;
    const target = to || path;
    const bytes = source ? source.bytes : body;
    const names = parts(target);
    parse(bytes, target);
    const dir = await folder(root, names, true);
    const previous = await read(root, target).catch(e => {
      if (e.code !== 'ENOENT') throw e;
    });
    // A case-only rename on NTFS refers to the very same file.
    if (source && previous && process.platform === 'win32' && path.toLowerCase() === to.toLowerCase()) {
      await fs.rename(join(root, path), join(root, to));
    } else {
      if (previous && query.get('overwrite') === 'false') fail(409, 'File already exists');
      if (!previous?.bytes.equals(bytes)) {
        if (previous) {
          await backup(previous);
          await unchanged(previous);
        }
        await publish(dir, target.split('/').pop(), bytes, !!previous);
      }
      if (source && path !== to) {
        await unchanged(source);
        await fs.unlink(join(root, path));
      }
    }
    const saved = 'workflows/' + target;
    return query.get('full_info') === 'true' ? {...(await read(root, target)).info, path: saved} : saved;
  }
  let tail = Promise.resolve();
  return input => {
    const result = tail.then(() => action(input));
    tail = result.catch(() => {});
    return result;
  };
}

// ComfyUI encodes the entire file name (including slashes) as one segment.
function route(url, method) {
  const [raw, search] = url.split('?', 2);
  const match = /^\/(?:api\/)?(v2\/)?userdata(?:\/(.*))?$/.exec(raw);
  if (!match) return;
  const query = new URLSearchParams(search);
  const listing = !match[2], v2 = !!match[1];
  const files = listing ? [query.get(v2 ? 'path' : 'dir') || ''] : match[2].split('/move/').map(decodeURIComponent);
  const local = p => /^workflows(?:\/|$)/.test(p);
  if (!files.some(local)) {
    if (files.some(p => /(^|[\\/])\.\.([\\/]|$)|^workflows[\\%]/i.test(p))) fail(400, 'Invalid path');
    return;
  }
  if (!files.every(local) || files.length > 2 || (v2 && !listing)) fail(400, 'Invalid workflow route');
  if (listing ? method !== 'GET' : files.length === 2 ? method !== 'POST' :
    !['GET','POST','DELETE'].includes(method)) fail(405, 'Invalid method');
  const [path, to] = files.map(p => p.slice('workflows/'.length));
  if (!listing && (!path || (files.length === 2 && (!to || path === INDEX || to === INDEX)))) fail(400, 'Invalid workflow path');
  return {method, listing, v2, query, path, to};
}
module.exports = {library, route, LIMIT};
