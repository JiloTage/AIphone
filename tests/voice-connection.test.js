import test from 'node:test';
import assert from 'node:assert/strict';
import { VoiceCall } from '../public/lib/call.js';

function setup(t) {
  const sockets = [];
  class Socket {
    static OPEN = 1;
    readyState = Socket.OPEN;
    constructor(url) { this.path = url.pathname; sockets.push(this); }
    close() { this.readyState = 3; this.onclose(); }
    ready() { this.onmessage({ data: '{"type":"ready"}' }); }
  }
  for (const [key, value] of [['WebSocket', Socket], ['location', { href: 'https://example.test/' }]]) {
    const before = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    t.after(() => before ? Object.defineProperty(globalThis, key, before) : delete globalThis[key]);
  }
  const call = new VoiceCall({});
  call.active = true;
  call.abort = new AbortController();
  t.mock.method(globalThis, 'fetch', () => { throw new Error('Unexpected preliminary request'); });
  return { sockets, call };
}

test('connect opens both sockets immediately and waits for the cold voice server', async t => {
  const { sockets, call } = setup(t);
  const timeouts = [];
  t.mock.method(globalThis, 'setTimeout', (_, ms) => timeouts.push(ms));
  t.mock.method(globalThis, 'clearTimeout', () => {});
  const connecting = call.connect();
  assert.deepEqual(sockets.map(s => s.path), ['/api/voice', '/api/transcription']);
  assert.deepEqual(timeouts, [180000, 30000]);
  sockets[1].ready();
  await Promise.resolve();
  assert.equal(call.connecting, true);
  sockets[0].ready();
  await connecting;
  assert.equal(call.voice, sockets[0]);
  assert.equal(call.transcription, sockets[1]);
  assert.equal(fetch.mock.callCount(), 0);
  call.abort.abort();
  assert.equal(call.sockets.size, 0);
});

test('hangup while CPU container is starting closes both sockets', async t => {
  const { sockets, call } = setup(t);
  const connecting = call.connect();
  sockets[1].ready();
  call.active = false;
  call.abort.abort();
  await assert.rejects(connecting, { name: 'AbortError' });
  assert.equal(call.sockets.size, 0);
  assert.equal(fetch.mock.callCount(), 0);
});

test('an unavailable synthesizer cannot report a connected call', async t => {
  const { sockets, call } = setup(t);
  const connecting = call.connect();
  sockets[0].onmessage({ data: JSON.stringify({ type: 'error', message: '音声を準備できません。' }) });
  await assert.rejects(connecting, /音声を準備できません/);
  assert.equal(call.sockets.size, 0);
  assert.equal(call.ready, false);
});
