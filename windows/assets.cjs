'use strict';
const fs = require('node:fs');
const fsp = fs.promises;
const path = require('node:path');
const {createHash, randomUUID} = require('node:crypto');
const {pipeline} = require('node:stream/promises');

const CHUNK = 1024 * 1024;
const sha = data => createHash('sha256').update(data).digest('hex');
const id = meta => sha(JSON.stringify([meta.name, meta.size, meta.hashes]));
const valid = name => typeof name === 'string' && name.length <= 200 &&
  !/^[. ]|[\x00-\x1f<>:"/\\|?*]|^(con|prn|aux|nul|com[0-9]|lpt[0-9])\./i.test(name) &&
  /\.(png|jpe?g|webp|bmp)$/i.test(name);
const label = /^(.+) \[([0-9a-f]{64})\]$/;
const native = /^wici\/([0-9a-f]{64})\/([^/]+)$/;

async function describe(file, name) {
  const stat = await fsp.lstat(file);
  if (!valid(name) || !stat.isFile() || !stat.size || stat.size > 512 * CHUNK) throw Error('Invalid input');
  const hashes = [];
  for await (const bytes of fs.createReadStream(file, {highWaterMark: CHUNK})) hashes.push(sha(bytes));
  return {name, size: stat.size, hashes};
}

async function publish(root, name, writer, expected) {
  if (!valid(name)) throw Error('Unsupported input name');
  const tmp = path.join(root, '.' + randomUUID() + '.part');
  try {
    await writer(tmp);
    const meta = await describe(tmp, name);
    const key = id(meta);
    if (expected && key !== expected) throw Error('Image identity mismatch');
    const dir = path.join(root, key);
    await fsp.mkdir(dir, {recursive:true});
    if (!(await fsp.lstat(dir)).isDirectory()) throw Error('Invalid asset folder');
    const target = path.join(dir, name);
    await fsp.link(tmp, target).catch(async e => {
      if (e.code !== 'EEXIST' || id(await describe(target, name)) !== key) throw e;
    });
    return {key, name, file: target, meta};
  } finally { await fsp.unlink(tmp).catch(() => {}); }
}

async function send(asset, request) {
  const {key, file, meta} = asset;
  const endpoint = '/uploads';
  let state = await (await request(endpoint, {method:'POST',body:JSON.stringify(meta)})).json();
  if (state.key !== key || !Number.isInteger(state.offset) || state.offset < 0 ||
      state.offset > meta.size || (!state.image && state.offset % CHUNK)) throw Error('Unexpected resume offset');
  if (!state.image) {
    for await (const bytes of fs.createReadStream(file,{start:state.offset, highWaterMark:CHUNK})) {
      const offset = state.offset;
      state = await (await request(endpoint + '/' + key + '/' + offset, {method:'PUT',body:bytes})).json();
      if (state.key !== key || state.offset !== offset + bytes.length) throw Error('Unexpected chunk');
    }
  }
  if (state.image !== meta.name + ' [' + key + ']') throw Error('Input unavailable');
  await request('/retained/' + key, {method:'POST'});
}

async function restore(root, graph, request) {
  for (const node of Object.values(graph)) {
    const value = node?.inputs?.image;
    if (typeof value !== 'string') continue;
    const ref = node.class_type === 'WiCiLoadImage' ? label.exec(value) :
      node.class_type === 'LoadImage' ? native.exec(value) : null;
    if (!ref) continue;
    const [, name, key] = node.class_type === 'WiCiLoadImage' ? ref : [null,ref[2],ref[1]];
    if (!valid(name)) throw Error('Unsafe asset');
    const dir = path.join(root, key);
    const file = path.join(dir, name);
    // Pre-existing Box-only assets can still be used until explicitly imported.
    if (!fs.existsSync(file)) continue;
    if (!(await fsp.lstat(dir)).isDirectory()) throw Error('Invalid asset folder');
    const meta = await describe(file, name);
    if (id(meta) !== key) throw Error('Asset changed');
    await send({file, key, meta}, request);
  }
}

// WiCi's resumable browser uploader can finish on another page or after a retry.
// Confirm an independently verified local copy before reporting completion.
async function mirror(root, state, view) {
  const match = label.exec(state.image);
  if (!match || match[2] !== state.key || !valid(match[1])) throw Error('Invalid image response');
  const [,name,key] = match;
  const file = path.join(root,key,name);
  if (fs.existsSync(file) && id(await describe(file,name)) === key) return;
  const response = await view(new URLSearchParams({filename:name,subfolder:'wici/'+key,type:'input'}));
  if (!response.ok || Number(response.headers.get('content-length')) !== state.offset) throw Error('Missing input');
  await publish(root,name,tmp => pipeline(response.body, fs.createWriteStream(tmp,{flags:'wx',flush:true})),key);
}

module.exports = {publish, restore, mirror, send, valid, describe, id};
