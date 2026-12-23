// Preload only in the receiver test child. Use real profile I/O and loopback
// sockets, but never launch SSH, access a user's library or contact a Box.
const {mock} = require('node:test');
const path = require('node:path');
const {EventEmitter} = require('node:events');
const root = process.cwd();
const windows = path.dirname(process.argv[1]);
const resolve = path.resolve;
mock.method(require('node:os'), 'homedir', () => root);
mock.method(path, 'resolve', (...args) =>
  args.length === 2 && args[0] === windows && args[1] === '..' ? root : resolve(...args));
mock.method(require('node:child_process'), 'spawn', () =>
  Object.assign(new EventEmitter(), {kill() {}}));
if (process.env.TEST_RESERVED_PORT) {
  mock.method(require('node:crypto'), 'randomInt', () => Number(process.env.TEST_RESERVED_PORT));
}
// The first pairing probe runs after binding and publishing the editor port.
mock.method(require('../../windows/proxy.cjs'), 'paired', () => process.exit(0));
