// One Windows user, one authenticated tunnel, one dedicated ComfyUI instance.
'use strict';
const fs = require('node:fs');
const {stat, lstat, link, unlink, open, mkdir, readFile} = fs.promises;
const path = require('node:path');
const {createHash} = require('node:crypto');
const {pipeline} = require('node:stream/promises');
const {setTimeout: delay} = require('node:timers/promises');
const net = require('node:net');

const hex = /^[a-f0-9]{64}$/;
function filename(entry) {
  const {name, id, sha256, size} = entry;
  if (!hex.test(id) || !hex.test(sha256) || !Number.isSafeInteger(size) || size <= 0 ||
      typeof name !== 'string' || name.length > 170 || /[\x00-\x1f<>:"/\\|?*]/.test(name) ||
      /^(?:\.|(?:con|prn|aux|nul|com[0-9]|lpt[0-9]) *\.)/i.test(name) ||
      !/\.(?:png|jpe?g|webp|gif|avif|mp4|mkv|webm|mov|wav|flac|mp3|ogg|m4a|opus)$/i.test(name)) {
    throw Error('Invalid output metadata');
  }
  return name;
}

async function info(file) {
  try { return await lstat(file); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
}

async function matches(file, entry) {
  const meta = await info(file);
  if (!meta?.isFile() || meta.size !== entry.size) return false;
  const hash = createHash('sha256');
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
  return hash.digest('hex') === entry.sha256;
}

async function receive(entry, folder, request) {
  const name = filename(entry);
  const part = path.join(folder, '.wici-' + entry.id + '.part');
  const parsed = path.parse(name);
  let target = path.join(folder, name);
  // A previous attempt can have committed the complete file before losing the ACK.
  if (await info(target) && !await matches(target, entry)) {
    target = path.join(folder, parsed.name + '-' + entry.id.slice(0, 12) + parsed.ext);
  }
  if (!await matches(target, entry)) {
    if (await info(target)) throw Error('Destination conflict');
    const prior = await info(part);
    if (prior && (!prior.isFile() || prior.nlink !== 1)) throw Error('Invalid staging file');
    let offset = prior?.size ?? 0;
    if (offset > entry.size) { await unlink(part); offset = 0; }
    if (offset < entry.size) {
      const response = await request('/file/' + entry.id, {
        headers: offset ? {Range: 'bytes=' + offset + '-'} : {},
        signal: AbortSignal.timeout(30 * 60 * 1000),
      });
      if (response.status === 200) offset = 0;
      else if (response.status !== 206 ||
               response.headers.get('content-range') !== 'bytes ' + offset + '-' + (entry.size - 1) + '/' + entry.size)
        throw Error('Unexpected download range');
      if (Number(response.headers.get('content-length')) !== entry.size - offset)
        throw Error('Unexpected output size');
      await pipeline(response.body, fs.createWriteStream(part, {flags: offset ? 'a' : 'w', flush: true}));
    }
    if (!await matches(part, entry)) {
      await unlink(part);
      throw Error('SHA-256 mismatch');
    }
    // NTFS hard link publishes a complete file and fails if the destination already exists.
    await link(part, target);
  }
  if (await info(part)) await unlink(part);
  await request('/ack/' + entry.id + '/' + entry.sha256, {method: 'POST'});
  return target;
}

async function main() {
  // Task Scheduler can stop the hidden shell without terminating its children.
  // Release the lock even during a stalled download. The partial file is resumable.
  if (process.platform === 'win32') {
    const parent = process.ppid;
    setInterval(() => {
      try { process.kill(parent, 0); }
      catch (error) { if (error.code === 'ESRCH') process.exit(0); }
    }, 1000).unref();
    const lock = net.createServer(socket => socket.destroy());
    const pipe = '\\\\.\\pipe\\wici-comfy-' + createHash('sha256').update(__dirname.toLowerCase()).digest('hex');
    for (let i = 0; ; i++) {
      try {
        await new Promise((resolve, reject) => {
          lock.once('error', reject);
          lock.listen(pipe, () => { lock.off('error', reject); resolve(); });
        });
        break;
      } catch (error) {
        if (error.code !== 'EADDRINUSE' || i >= 4) throw error;
        await delay(500);
      }
    }
  }
  const folder = path.resolve(__dirname, '..', 'output');
  await mkdir(folder, {recursive: true});
  const keyPath = path.join(process.env.LOCALAPPDATA, 'WiCi Infer', 'ComfyTransfer', 'receiver.key');
  const key = (await readFile(keyPath, 'ascii')).trim();
  if (!hex.test(key)) throw Error('Receiver key missing');
  const {editor, PORT, TUNNEL} = require('./proxy.cjs');
  const files = editor(path.resolve(__dirname, '..', 'workflows'), key);
  files.on('error', error => { console.error('Editor unavailable', error.code); process.exit(1); });
  files.listen(PORT, '127.0.0.1');
  async function request(route, options = {}) {
    const response = await fetch('http://127.0.0.1:' + TUNNEL + '/wici/transfer' + route, {
      signal: AbortSignal.timeout(10000), ...options, redirect: 'error',
      headers: {...options.headers, Authorization: 'Bearer ' + key, 'Accept-Encoding': 'identity'},
    });
    if (!response.ok) {
      await response.body?.cancel();
      throw Error('Transfer HTTP ' + response.status);
    }
    return response;
  }
  let after = 0, backoff = 3000;
  for (;;) {
    try {
      const items = await (await request('/pending?after=' + after)).json();
      if (!Array.isArray(items)) throw Error('Invalid response');
      let failed = false;
      for (const entry of items) {
        try {
          await receive(entry, folder, request);
          console.log(new Date().toISOString(), 'saved', entry.id.slice(0, 12), entry.size);
        } catch (error) {
          failed = true;
          console.error(new Date().toISOString(), 'retry', error.code || error.message);
        }
      }
      after = items.length === 32 ? items.at(-1).cursor : 0;
      if (failed) throw Error('Waiting to retry incomplete transfers');
      backoff = 3000;
      await delay(after ? 50 : 3000);
    } catch (error) {
      console.error(new Date().toISOString(), error.code || error.message);
      await delay(backoff);
      backoff = Math.min(30000, backoff * 2);
    }
  }
}
module.exports = {receive, filename};
if (require.main === module) main().catch(error => {console.error(error.message); process.exitCode = 1;});
