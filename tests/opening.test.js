import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { conversationInput } from '../public/lib/store.js';
import { callTranscript, readSSE } from '../public/lib/stream.js';

const source = await readFile(new URL('../public/app.js', import.meta.url), 'utf8');
test('free-form tags are hidden only in the streamed transcript', () => {
  const raw = '[Quiet, hesitant]🎉ね。\n＜Stage-Whisper＞秘密。＜/Stage-Whisper＞[smiling]またね。';
  const text = '🎉ね。\n秘密。またね。';
  for (let i = 1; i <= raw.length; i++) assert.ok(text.startsWith(callTranscript(raw.slice(0, i), true)));
  assert.equal(callTranscript(raw), text);
  assert.equal(callTranscript('<soft><excited>わあ！</excited></soft>'), 'わあ！');
  assert.equal(callTranscript('[breathy sigh] <tiny voice>もしもし。'), 'もしもし。');
  assert.equal(callTranscript('[笑い声]こんにちは。'), 'こんにちは。');
  assert.equal(callTranscript('あのね。[unfinished'), 'あのね。[unfinished');
});
test('literal units, arrays and inequalities survive the final transcript', () => {
  assert.equal(callTranscript('3 < 5 です。', true), '3 < 5 です。');
  for (const text of ['配列の[1]です。', '[NASA]の略称です。', '重さ[kg]', '[a, b]', 'x<y', 'a<b and c>d', '3 < 5', '<3']) {
    assert.equal(callTranscript(text), text);
  }
});

const sendMessage = source.slice(source.indexOf('async function sendMessage('), source.indexOf('\nasync function beginCall('));

for (const outcome of ['new', 'history', 'interrupted', 'failed', 'normal', 'mixed', 'tagged', 'taggedGreeting', 'tagOnly', 'text']) test(`generated opening: ${outcome}`, async () => {
  const opening = !['normal', 'mixed', 'tagged', 'text'].includes(outcome);
  const cue = ['tagged', 'text', 'taggedGreeting', 'tagOnly'].includes(outcome) ? '[cheerful]' : '';
  const messages = outcome === 'history' ? [{ role: 'user', content: '旅行の話をしたい' }, { role: 'assistant', content: 'どこへ行きたいですか？' }] : [];
  const previous = structuredClone(messages);
  const spoken = [], requests = [];
  const generated = outcome === 'tagOnly' ? '' : 'またお話しできてうれしいです。旅行の続きを聞かせてもらえますか？';
  const noop = () => {};
  const context = vm.createContext({
    configured: { openai: true }, current: { messages }, pending: null,
    call: outcome === 'text' ? null : { thinking: noop, speak: text => spoken.push(text) },
    AbortController, conversationInput, readSSE, callTranscript,
    notice: noop, save: noop, render: noop, scrollDown: noop,
    $: () => ({ querySelector: () => null }),
    addMessage(role, content) { const message = { role, content, id: String(messages.length) }; messages.push(message); return message; },
    stopResponse() { context.pending?.abort.abort(); context.pending = null; },
    async fetch(url, options) {
      requests.push({ url, body: JSON.parse(options.body) });
      if (outcome === 'interrupted') { context.stopResponse(); throw new DOMException('Aborted', 'AbortError'); }
      if (outcome === 'failed') return Response.json({ error: '生成失敗' }, { status: 502 });
      const deltas = outcome === 'mixed' ? ['  [Amazed, softly]また<Stage-', 'Whisper>お話し</Stage-Whisper>', generated.slice(5) + '\n '] : [cue.slice(0, 3), cue.slice(3) + generated];
      const events = deltas.map(delta =>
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
  if (['failed', 'interrupted'].includes(outcome)) {
    assert.equal(prepared, undefined);
    assert.deepEqual(spoken, []);
    assert.equal(messages.at(-1).content, '');
  } else {
    const reply = outcome === 'mixed' ? '  [Amazed, softly]また<Stage-Whisper>お話し</Stage-Whisper>' + generated.slice(5) + '\n ' : cue + generated;
    assert.deepEqual(spoken, ['normal', 'mixed', 'tagged'].includes(outcome) ? [reply] : []);
    assert.deepEqual(prepared, opening ? reply : undefined);
    if (outcome === 'tagOnly') assert.deepEqual(messages, previous);
    else assert.equal(messages.at(-1).content, outcome === 'text' ? cue + generated : generated);
  }
});
