import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { conversationInput } from '../public/lib/store.js';
import { callReply, readSSE } from '../public/lib/stream.js';

const source = await readFile(new URL('../public/app.js', import.meta.url), 'utf8');
const tags = ['gentle', 'breathy sigh', 'cheerful'];
test('streaming text hides partial cues, repeated tags and unsupported scopes', () => {
  const cue = '[breathy sigh]';
  for (let i = 1; i <= cue.length; i++) assert.equal(callReply(cue.slice(0, i), tags, true).text, '');
  assert.deepEqual(callReply(cue + ' よかった。[gentle]<whisper>安心したよ。</Whisper>', tags),
    { text: 'よかった。安心したよ。', delivery: 'breathy sigh' });
  assert.deepEqual(callReply('はい。[cheerful]そうですね。', tags), { text: 'はい。そうですね。', delivery: '' });
  assert.deepEqual(callReply(' ［Cheerful］<stage-whisper>よかった！', tags), { text: 'よかった！', delivery: 'cheerful' });
});
test('literal units, arrays and inequalities survive the final transcript', () => {
  for (const text of ['配列の[1]です。', '[NASA]の略称です。', '重さ[kg]', '[a, b]', 'x<y']) {
    assert.deepEqual(callReply(text, tags), { text, delivery: '' });
  }
});

const sendMessage = source.slice(source.indexOf('async function sendMessage('), source.indexOf('\nasync function beginCall('));

for (const outcome of ['new', 'history', 'interrupted', 'failed', 'normal', 'tagged', 'taggedGreeting', 'tagOnly', 'text']) test(`generated opening: ${outcome}`, async () => {
  const opening = !['normal', 'tagged', 'text'].includes(outcome);
  const cue = ['tagged', 'text', 'taggedGreeting', 'tagOnly'].includes(outcome) ? '[cheerful]' : '';
  const messages = outcome === 'history' ? [{ role: 'user', content: '旅行の話をしたい' }, { role: 'assistant', content: 'どこへ行きたいですか？' }] : [];
  const previous = structuredClone(messages);
  const spoken = [], requests = [];
  const generated = outcome === 'tagOnly' ? '' : 'またお話しできてうれしいです。旅行の続きを聞かせてもらえますか？';
  const noop = () => {};
  const context = vm.createContext({
    configured: { openai: true, deliveryTags: tags }, current: { messages }, pending: null,
    call: outcome === 'text' ? null : { thinking: noop, speak: (text, delivery) => spoken.push({ text, delivery }) },
    AbortController, conversationInput, readSSE, callReply,
    notice: noop, save: noop, render: noop, scrollDown: noop,
    $: () => ({ querySelector: () => null }),
    addMessage(role, content) { const message = { role, content, id: String(messages.length) }; messages.push(message); return message; },
    stopResponse() { context.pending?.abort.abort(); context.pending = null; },
    async fetch(url, options) {
      requests.push({ url, body: JSON.parse(options.body) });
      if (outcome === 'interrupted') { context.stopResponse(); throw new DOMException('Aborted', 'AbortError'); }
      if (outcome === 'failed') return Response.json({ error: '生成失敗' }, { status: 502 });
      const events = [cue.slice(0, 3), cue.slice(3) + generated].map(delta =>
        'data: ' + JSON.stringify({ type: 'response.output_text.delta', delta }) + '\n\n');
      return new Response(events.join('') + 'data: {"type":"response.completed"}\n\n');
    },
  });
  vm.runInContext(sendMessage, context);
  const prepared = await context.sendMessage(opening ? '' : 'こんにちは', opening);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/chat');
  assert.deepEqual(requests[0].body.messages.slice(0, previous.length), previous);
  assert.equal(requests[0].body.call, outcome !== 'text');
  if (!opening) assert.equal(messages[0].content, 'こんにちは');
  else {
    assert.equal(messages.filter(m => m.role === 'user').length, previous.filter(m => m.role === 'user').length);
    assert.match(requests[0].body.messages.at(-1).content, /あなたから自然に話しかけて/);
  }
  if (['failed', 'interrupted', 'tagOnly'].includes(outcome)) {
    assert.equal(prepared, undefined);
    assert.deepEqual(spoken, []);
    assert.equal(messages.at(-1).content, '');
    if (outcome === 'tagOnly') assert.match(messages.at(-1).state, /本文/);
  } else {
    const reply = { text: generated, delivery: cue ? 'cheerful' : '' };
    assert.deepEqual(spoken, ['normal', 'tagged'].includes(outcome) ? [reply] : []);
    assert.deepEqual(prepared, opening ? reply : undefined);
    assert.equal(messages.at(-1).content, outcome === 'text' ? cue + generated : generated);
  }
});
