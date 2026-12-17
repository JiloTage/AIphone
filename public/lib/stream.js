// Display only. Never use this transcript as speech input.
export function callTranscript(raw, streaming = false) {
  let text = raw.replace(/[<＜]\/?([^\s<>＜＞][^<>＜＞\n]*)[>＞]/gu,
    (token, name) => / (and|or) /i.test(name) ? token : '');
  text = text.replace(/[\[［]([^\[\]［］\n]+)[\]］]/gu, (token, label) => {
    // Preserve literal indices, arrays, acronyms and units in the conversation.
    if (/^(?:\d+|[A-Z]+|[a-z]{1,2}|[a-z](?:,\s*[a-z])+)$/.test(label)) return token;
    return '';
  });
  if (streaming) text = text.replace(/(?:[\[［][^\]］\n]*|[<＜](?!\s)[^>＞\n]*)$/u, '');
  return text.trim();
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
