import test from 'node:test';
import assert from 'node:assert/strict';
import { CallAudio } from '../public/lib/audio.js';

function player() {
  const starts = [];
  const audio = Object.create(CallAudio.prototype);
  audio.sources = new Set();
  audio.nextTime = 0;
  audio.context = {
    currentTime: 1,
    createBuffer: (_, n, rate) => ({ duration: n / rate, getChannelData: () => new Float32Array(n) }),
    createBufferSource: () => ({ connect() {}, start(time) { starts.push(time); }, stop() {} }),
  };
  const play = () => audio.play(new ArrayBuffer(48000 * 2 * 0.56), 48000);
  return { audio, play, starts };
}

test('a chunk received 7 ms before the previous one ends keeps its scheduled start', () => {
  const { audio, play, starts } = player();
  play();
  assert.equal(starts[0], 1.06);
  const end = audio.nextTime;
  audio.context.currentTime = end - 0.007;
  play();
  assert.equal(starts[1], end);
});

test('a chunk arriving 5 ms late resumes immediately', () => {
  const { audio, play, starts } = player();
  play();
  audio.context.currentTime = audio.nextTime + 0.005;
  play();
  assert.equal(starts[1], audio.context.currentTime);
});

test('a drained or cancelled stream gets a fresh start', () => {
  const { audio, play, starts } = player();
  play();
  audio.context.currentTime = 2;
  play();
  assert.equal(starts[1], 2.06);
  audio.cancel();
  assert.equal(audio.playing, false);
  audio.context.currentTime = 2.05;
  play();
  assert.equal(starts[2], 2.05 + 0.06);
});
