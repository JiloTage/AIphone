// Offsets count Unicode code points, like Python's string slices on the voice server.
export function callReply(raw, tags = [], streaming = false) {
  const cues = [];
  const stack = [];
  let text = '', cursor = 0, offset = 0;
  function append(part) {
    if (!text) part = part.trimStart();
    text += part;
    if (!streaming) offset += Array.from(part).length;
  }
  for (const match of raw.matchAll(/[\[［]([^\[［\]］<>＜＞\n]*)[\]］]|[<＜](\/?)([a-z][a-z -]*)[>＞]/gi)) {
    const [, point, close, scope] = match;
    const name = (point ?? scope).trim().toLowerCase();
    if (point !== undefined && !tags.includes(name)) continue;
    if (scope && / (and|or) /i.test(scope)) continue; // a<b and c>d
    append(raw.slice(cursor, match.index));
    cursor = match.index + match[0].length;
    if (streaming) continue;
    if (point !== undefined) {
      cues.push([offset, '[' + name + ']']);
    } else if (tags.includes(name) || name === 'whisper' || name === 'soft') {
      if (!close) {
        stack.push({ name, index: cues.length, start: text.length });
        cues.push([offset, null]);
      } else if (stack.at(-1)?.name === name) {
        const { index, start } = stack.pop();
        if (/\S/.test(text.slice(start))) {
          cues[index][1] = '<' + name + '>';
          cues.push([offset, '</' + name + '>']);
        }
      }
    }
  }
  append(raw.slice(cursor));
  if (streaming) text = text.replace(/(?:[\[［][a-z ]*|[<＜]\/?[a-z -]*)$/i, '');
  // speech_payload trims the request, including spaces just inside a closing tag.
  if (!streaming && text !== text.trimEnd()) {
    text = text.trimEnd();
    offset = Array.from(text).length;
    for (const cue of cues) cue[0] = Math.min(cue[0], offset);
  }
  const valid = cues.filter(([at, tag]) => tag && (at < offset || tag.startsWith('</')));
  // Preserve the original protocol and style caption for one leading cue.
  let delivery = valid.length ? valid : '';
  if (valid.length === 1 && valid[0][0] === 0 && valid[0][1].startsWith('[')) {
    delivery = valid[0][1].slice(1, -1);
  }
  return { text, delivery };
}

export async function* readSSE(body) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      let match;
      while ((match = /\r?\n\r?\n/.exec(buffer))) {
        const block = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        const data = block.split(/\r?\n/).filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n');
        if (data && data !== '[DONE]') yield JSON.parse(data);
      }
      if (done) break;
      if (buffer.length > 2_000_000) throw new Error('応答が大きすぎます。');
    }
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
}
