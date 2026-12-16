// Only one leading cue can control a turn. Keep literal brackets (e.g. units)
// and don't show part of a cue while it is still arriving over SSE.
export function callReply(raw, tags = [], streaming = false) {
  let delivery = '';
  let text = raw.trimStart().replace(/[\[［]([^\]］\n]*)[\]］]/g, (match, name, index) => {
    const tag = name.trim().toLowerCase();
    if (!tags.includes(tag)) return match;
    if (index === 0) delivery = tag;
    return '';
  }).replace(/[<＜]\/?[a-z][a-z -]*[>＞]/gi, '');
  if (streaming) text = text.replace(/(?:[\[［][a-z ]*|[<＜]\/?[a-z -]*)$/i, '');
  return { text: text.trimStart(), delivery };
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
