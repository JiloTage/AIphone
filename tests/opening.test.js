import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { conversationInput } from '../public/lib/store.js';
import { callReply, readSSE } from '../public/lib/stream.js';

const source = await readFile(new URL('../public/app.js', import.meta.url), 'utf8');
const tags = ['gentle', 'breathy sigh', 'cheerful'];
test('streaming text hides partial cues, repeated tags and scopes', () => {
  const cue = '[breathy sigh]';
  for (let i = 1; i <= cue.length; i++) assert.equal(callReply(cue.slice(0, i), tags, true).text, '');
  assert.deepEqual(callReply(cue + ' よかった。[gentle]<whisper>安心したよ。</Whisper>', tags),
    { text: 'よかった。安心したよ。', delivery: [[0, '[breathy sigh]'], [5, '[gentle]'], [5, '<whisper>'], [11, '</whisper>']] });
  assert.deepEqual(callReply('はい。[cheerful]そうですね。', tags), { text: 'はい。そうですね。', delivery: [[3, '[cheerful]']] });
  assert.deepEqual(callReply(' ［Cheerful］<stage-whisper>よかった！', tags), { text: 'よかった！', delivery: 'cheerful' });
});
test('mixed cues count Unicode characters and stay out of streamed history', () => {
  assert.deepEqual(callReply('[cheerful]こんにちは<whisper>  </whisper>', tags), { text: 'こんにちは', delivery: 'cheerful' });
  assert.deepEqual(callReply('[a<foo>b][gentle]ね', tags), { text: '[ab]ね', delivery: [[4, '[gentle]']] });
  assert.equal(callReply('a<b and c>d', tags).text, 'a<b and c>d');
  const raw = '[cheerful]🎉ね。\n＜Whisper＞秘密。＜/whisper＞[gentle]またね。';
  const text = '🎉ね。\n秘密。またね。';
  for (let i = 1; i <= raw.length; i++) assert.ok(text.startsWith(callReply(raw.slice(0, i), tags, true).text));
  assert.deepEqual(callReply(raw, tags), {
    text, delivery: [[0, '[cheerful]'], [4, '<whisper>'], [7, '</whisper>'], [7, '[gentle]']],
  });
  assert.deepEqual(callReply('<gentle>おはよう</gentle><soft>ね。</soft>', tags).delivery,
    [[0, '<gentle>'], [4, '</gentle>'], [4, '<soft>'], [6, '</soft>']]);
  assert.deepEqual(callReply('<soft>はい。</gentle><whisper></whisper>', tags), { text: 'はい。', delivery: '' });
});
test('literal units, arrays and inequalities survive the final transcript', () => {
  for (const text of ['配列の[1]です。', '[NASA]の略称です。', '重さ[kg]', '[a, b]', 'x<y']) {
    assert.deepEqual(callReply(text, tags), { text, delivery: '' });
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
      const deltas = outcome === 'mixed' ? ['[cheerful]また<whis', 'per>お話し</whisper>', generated.slice(5)] : [cue.slice(0, 3), cue.slice(3) + generated];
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
  if (['failed', 'interrupted', 'tagOnly'].includes(outcome)) {
    assert.equal(prepared, undefined);
    assert.deepEqual(spoken, []);
    assert.equal(messages.at(-1).content, '');
    if (outcome === 'tagOnly') assert.match(messages.at(-1).state, /本文/);
  } else {
    const reply = { text: generated, delivery: outcome === 'mixed' ? [[0, '[cheerful]'], [2, '<whisper>'], [5, '</whisper>']] : cue ? 'cheerful' : '' };
    assert.deepEqual(spoken, ['normal', 'mixed', 'tagged'].includes(outcome) ? [reply] : []);
    assert.deepEqual(prepared, opening ? reply : undefined);
    assert.equal(messages.at(-1).content, outcome === 'text' ? cue + generated : generated);
  }
});
