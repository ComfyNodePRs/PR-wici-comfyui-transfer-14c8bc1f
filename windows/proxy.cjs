'use strict';
const http = require('node:http');
const {createHmac, randomBytes, timingSafeEqual} = require('node:crypto');
const {library, route, LIMIT} = require('./workflows.cjs');

const HOST = '127.0.0.1';
const PORT = 8189;
const TUNNEL = 28189;

function allowed(req) {
  const host = HOST + ':' + req.socket.localPort;
  return req.headers.host === host && /^\/(?!\/)/.test(req.url) &&
    (!req.headers.origin || req.headers.origin === 'http://' + host);
}

// Verify the dedicated Box before granting its editor access to local files.
// No bearer credential or proof is sent to the page.
async function paired(port, secret) {
  const nonce = randomBytes(32).toString('hex');
  const mac = prefix => createHmac('sha256', secret).update(prefix + nonce).digest('hex');
  const origin = 'http://' + HOST + ':' + port;
  const response = await fetch(origin + '/wici/transfer/workflow-proof', {
    method: 'POST', redirect: 'error', signal: AbortSignal.timeout(5000),
    headers: {'X-WiCi-Upload': '1', Origin: origin, 'Sec-Fetch-Site': 'same-origin'},
    body: nonce + ':' + mac('wici-local:'),
  });
  if (!response.ok) { await response.body?.cancel(); return false; }
  const {proof} = await response.json();
  return typeof proof === 'string' && /^[0-9a-f]{64}$/.test(proof) &&
    timingSafeEqual(Buffer.from(proof), Buffer.from(mac('wici-workflows:')));
}

function forward(req, res, port) {
  const upstream = http.request({host: HOST, port, path: req.url, method: req.method, headers: req.headers}, reply => {
    res.writeHead(reply.statusCode, reply.headers);
    reply.on('error', () => res.destroy());
    reply.pipe(res);
  });
  upstream.on('error', () => {
    if (res.headersSent) res.destroy();
    else res.writeHead(502).end('ComfyUI unavailable');
  });
  res.on('close', () => upstream.destroy());
  req.on('error', () => upstream.destroy());
  req.pipe(upstream);
}

function upgrade(req, client, head, port) {
  if (!allowed(req) || !req.headers.origin || !/^\/(?:api\/)?ws(?:\?|$)/.test(req.url) ||
      req.headers.upgrade?.toLowerCase() !== 'websocket') return client.destroy();
  const upstream = http.request({host: HOST, port, path: req.url, headers: req.headers, agent: false});
  client.on('error', () => upstream.destroy());
  client.on('close', () => upstream.destroy());
  upstream.on('error', () => client.destroy());
  upstream.on('response', reply => {reply.resume(); client.destroy();});
  upstream.on('upgrade', (reply, socket, extra) => {
    socket.on('error', () => client.destroy());
    socket.on('close', () => client.destroy());
    client.on('close', () => socket.destroy());
    const headers = Object.entries(reply.headers).map(([k,v]) => k + ': ' + v);
    client.write(['HTTP/1.1 101 Switching Protocols', ...headers, '', ''].join('\r\n'));
    if (extra.length) client.write(extra);
    if (head.length) socket.write(head);
    socket.pipe(client).pipe(socket);
  });
  upstream.end();
}

function editor(root, secret, port = TUNNEL) {
  const run = library(root);
  const server = http.createServer(async (req, res) => {
    const send = (status, value) => {
      res.writeHead(status, {'Content-Type':'application/json', 'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'});
      res.end(JSON.stringify(value));
    };
    if (!allowed(req)) return send(403);
    try {
      const op = route(req.url, req.method);
      if (!op) return forward(req, res, port);
      if (req.headers['sec-fetch-site'] !== 'same-origin' ||
          (req.method !== 'GET' && !req.headers.origin)) return send(403);
      if (req.headers['content-encoding'] || Number(req.headers['content-length']) > LIMIT) return send(413);
      if (!await paired(port, secret).catch(() => false)) return send(503, {error:'Box pairing unavailable'});
      if (req.method === 'POST' && !op.to) {
        const chunks = [];
        let total = 0;
        for await (const chunk of req) {
          total += chunk.length;
          if (total > LIMIT) return send(413);
          chunks.push(chunk);
        }
        op.body = Buffer.concat(chunks);
      }
      const result = await run(op);
      send(result === undefined ? 204 : 200, result);
    } catch (e) {
      const status = e.status || (e.code === 'ENOENT' ? 404 : e.code === 'EEXIST' ? 409 :
        e instanceof SyntaxError || e instanceof URIError ? 400 : 500);
      send(status, {error:e.status ? e.message : 'Workflow request failed'});
    }
  });
  server.on('upgrade', (req, socket, head) => upgrade(req, socket, head, port));
  return server;
}
module.exports = {editor, PORT, TUNNEL};
