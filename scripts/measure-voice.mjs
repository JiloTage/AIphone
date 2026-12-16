// Measure delivery through a running AIphone Worker. No microphone, ASR or chat requests.
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const greeting = 'こんにちは。一言だけご挨拶をお願いします。';
const long = '今日は少し早く仕事が終わったので、駅の近くのお店で夕食を食べて帰ります。';
const sentences = [greeting, greeting, 'はい。今日はどんなことをお話ししたいですか？', '明日の東京は晴れです。', long, 'はい。' + long];

// Margin immediately before each new chunk, assuming playback starts on the first sample.
// Negative values give the additional startup buffer the observed delivery would need.
export function summarize(sent, chunks, done, rate) {
  if (!chunks.length || ![24000, 48000].includes(rate) || done <= sent) throw Error('Invalid stream');
  const first = chunks[0].at;
  let samples = 0, margin = Infinity;
  for (const { at, bytes } of chunks) {
    if (!bytes || bytes % 2) throw Error('Invalid PCM16 frame');
    if (samples) margin = Math.min(margin, first + samples * 1000 / rate - at);
    samples += bytes / 2;
  }
  const seconds = samples / rate;
  return {
    firstMs: Math.round(first - sent), totalMs: Math.round(done - sent), seconds,
    rtfx: +(seconds * 1000 / (done - sent)).toFixed(3),
    minMarginMs: Number.isFinite(margin) ? Math.round(margin) : null,
  };
}

export function speechRequests(saved) {
  const overrides = saved ? {} : {
    reference_id: '',
    options: { steps: 2, seed: 42, speed: 1, instructions: readFileSync(new URL('../prompts/voice.txt', import.meta.url), 'utf8').trim() },
  };
  return sentences.map((text, index) => ({ type: 'speak', id: String(index + 1), text, ...overrides }));
}

// Keep transport setup and first-use registration out of the in-call distribution.
export function inCallLatency(firstTimes) {
  const warm = firstTimes.slice(1).sort((a, b) => a - b);
  if (!warm.length) throw Error('No in-call measurements');
  const mid = Math.floor(warm.length / 2);
  return {
    replies: warm.length,
    under1000ms: warm.filter(ms => ms < 1000).length,
    within500ms: warm.filter(ms => ms <= 500).length,
    medianMs: Math.round((warm[mid] + warm.at(-mid - 1)) / 2),
    maxMs: Math.round(warm.at(-1)),
  };
}

export async function measureVoice(origin, report = console.log, saved = false) {
  const url = new URL('/api/voice', origin);
  if (url.protocol === 'https:') url.protocol = 'wss:';
  else if (url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) url.protocol = 'ws:';
  else throw Error('Use an HTTPS Worker URL or a local development server');
  const requests = speechRequests(saved).map(request => JSON.stringify(request));
  const started = performance.now();
  const socket = new WebSocket(url);
  const firstTimes = [];
  socket.binaryType = 'arraybuffer';
  let timer, ping, request, index = 0;
  try {
    return await new Promise((resolve, reject) => {
      function deadline() {
        clearTimeout(timer);
        timer = setTimeout(() => reject(Error('Voice server timed out')), 180_000);
      }
      function speak() {
        deadline();
        const id = String(index + 1);
        request = { id, sent: performance.now(), chunks: [], hash: createHash('sha256') };
        socket.send(requests[index]);
      }
      deadline();
      socket.onerror = () => reject(Error('Voice connection failed'));
      socket.onclose = () => reject(Error('Voice connection closed early'));
      socket.onmessage = ({ data }) => {
        const at = performance.now();
        try {
          if (data instanceof ArrayBuffer) {
            if (!request?.rate) throw Error('Unexpected PCM');
            request.chunks.push({ at, bytes: data.byteLength });
            request.hash.update(new Uint8Array(data));
            return;
          }
          const event = JSON.parse(data);
          if (event.type === 'pong') return;
          if (event.type === 'ready' && !request) {
            report({ readyMs: Math.round(at - started) });
            ping = setInterval(() => socket.send('{"type":"ping"}'), 20_000);
            return speak();
          }
          if (!request || event.id !== request.id) throw Error('Unexpected voice response');
          if (event.type === 'audio.start') request.rate = event.sample_rate;
          else if (event.type === 'audio.done') {
            const stats = summarize(request.sent, request.chunks, at, request.rate);
            firstTimes.push(request.chunks[0].at - request.sent);
            if (!index) stats.connectToFirstMs = Math.round(request.chunks[0].at - started);
            report({ id: request.id, ...stats, sha256: request.hash.digest('hex') });
            if (++index === sentences.length) resolve(inCallLatency(firstTimes));
            else speak();
          } else throw Error('Voice request failed');
        } catch (error) { reject(error); }
      };
    });
  } finally {
    clearTimeout(timer);
    clearInterval(ping);
    socket.close();
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  if (!process.argv[2] || process.argv.length > 4 || (process.argv[3] && process.argv[3] !== '--saved')) {
    throw Error('Usage: node scripts/measure-voice.mjs <AIphone URL> [--saved]');
  }
  const inCall = await measureVoice(process.argv[2], row => console.log(JSON.stringify(row)), process.argv[3] === '--saved');
  console.log(JSON.stringify({ inCall }));
}
