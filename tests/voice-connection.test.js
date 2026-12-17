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

test('speak sends unmodified model output with no separate delivery metadata', t => {
  const { call } = setup(t);
  const sent = [];
  call.ready = true;
  call.voice = { readyState: WebSocket.OPEN, send: frame => sent.push(JSON.parse(frame)) };
  for (const text of ['  [Amazed, softly]また<Stage-Whisper>お話し</Stage-Whisper>\n ',
    '[ささやき]🎉<free form>内緒。', '[laugh]', '[gentle] ね。', '3 < 5 [補足] x>y']) {
    call.speak(text);
    const frame = sent.shift();
    assert.deepEqual(frame, { type: 'speak', id: frame.id, text });
  }
});

test('audio in flight when speech is cancelled never reaches the next reply', async t => {
  const { sockets, call } = setup(t);
  const connecting = call.connect();
  const [voice, transcription] = sockets;
  voice.ready();
  transcription.ready();
  await connecting;
  call.ready = true;
  const sent = [], played = [];
  voice.send = message => sent.push(JSON.parse(message));
  call.callbacks.state = () => {};
  call.audio = { play: data => played.push(data.byteLength), cancel: () => played.push('stop') };
  const receive = data => voice.onmessage({ data });
  const start = id => receive(JSON.stringify({ type: 'audio.start', id, sample_rate: 48000 }));
  call.speak('こんにちは。');
  start(sent[0].id);
  receive(new ArrayBuffer(23040));
  call.cancelSpeech();
  assert.equal(sent[1].type, 'cancel');
  call.speak('もう一度。');
  // Two packets from the old reply arrive before the cancellation acknowledgement.
  receive(new ArrayBuffer(42488));
  receive(new ArrayBuffer(34312));
  receive('{"type":"audio.cancelled"}');
  start(sent[2].id);
  receive(new ArrayBuffer(30720));
  assert.deepEqual(played, [23040, 'stop', 30720]);
  call.abort.abort();
});

test('an unavailable synthesizer cannot report a connected call', async t => {
  const { sockets, call } = setup(t);
  const connecting = call.connect();
  sockets[0].onmessage({ data: JSON.stringify({ type: 'error', message: '音声を準備できません。' }) });
  await assert.rejects(connecting, /音声を準備できません/);
  assert.equal(call.sockets.size, 0);
  assert.equal(call.ready, false);
});
