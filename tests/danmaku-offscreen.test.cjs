// #85: the bundled Danmaku engine draws no frames while asleep (stage off screen) and wakes in step
// with the media, driven frame by frame with a stub DOM.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL} = require('node:url');

const frames = new Map();
let frameId = 0;
function element(width = 0, height = 0) {
  return {style: {}, children: [], offsetWidth: width, offsetHeight: height,
    appendChild(child) { this.children.push(...(child.fragment ? child.children.splice(0) : [child])); return child; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); return child; },
    get lastChild() { return this.children.at(-1) || null; }};
}
globalThis.window = {performance: {now: () => 0},
  requestAnimationFrame: callback => { frames.set(++frameId, callback); return frameId; },
  cancelAnimationFrame: id => frames.delete(id)};
globalThis.document = {createElement: () => element(),
  createDocumentFragment: () => Object.assign(element(), {fragment: true})};
const engine = import(pathToFileURL(path.join(__dirname, '../web/assets/danmaku-2.0.10.dom.js')).href);

// A 1000x400 stage at speed 100 (10 s across) playing 200px wide, 25px high scrolling comments at
// `times`; `fire(type)` sends a media event, `step(t)` draws the pending frame at media time t.
async function stage(times) {
  const {default: Danmaku} = await engine;
  frames.clear();
  const listeners = {};
  const media = {currentTime: 0, paused: false, addEventListener(type, listener) { listeners[type] = listener; },
    removeEventListener() {}};
  const danmaku = new Danmaku({container: element(1000, 400), media, speed: 100,
    comments: times.map(time => ({text: 'x' + time, time, width: 200, height: 25}))});
  return {danmaku, media,
    fire(type) { media.paused = type === 'pause'; listeners[type](); },
    step(time) {
      media.currentTime = time;
      const [[id, frame]] = frames;
      frames.delete(id);
      frame(time * 1000);
    }};
}
const drawn = danmaku => danmaku._.runningList.map(cmt => [cmt.text, cmt.x]);

test('asleep, the engine requests no frames, also when the media plays again', async () => {
  const {danmaku, fire, step} = await stage([1]);
  step(1.5);
  danmaku.sleep();
  assert.equal(frames.size, 0);
  fire('pause');
  fire('play');
  fire('playing');
  assert.equal(frames.size, 0);
});

test('on waking, every comment is where an engine that never slept draws it, and none that left meanwhile', async () => {
  const times = [1, 2, 4, 9, 11, 12];
  const awake = await stage(times);
  for (const t of [1.5, 3, 5, 8, 10, 12.5]) awake.step(t);
  const expected = drawn(awake.danmaku).sort();
  const sleeper = await stage(times);
  for (const t of [1.5, 3]) sleeper.step(t);
  sleeper.danmaku.sleep();
  sleeper.danmaku.wake();
  assert.equal(frames.size, 1);
  sleeper.step(12.5);
  assert.deepEqual(drawn(sleeper.danmaku).sort(), expected);
  assert.deepEqual(expected.map(([text]) => text), ['x11', 'x12', 'x4', 'x9']);
  assert.equal(frames.size, 1);
});

test('waking leaves a paused film\'s engine stopped until it plays', async () => {
  const {danmaku, fire, step} = await stage([1]);
  step(1.5);
  danmaku.sleep();
  fire('pause');
  danmaku.wake();
  assert.equal(frames.size, 0);
  fire('play');
  assert.equal(frames.size, 1);
  step(2);
  assert.deepEqual(drawn(danmaku), [['x1', 1000 - 1200 * 1 / 10]]);
});

test('a hidden engine stays hidden through sleep and wake', async () => {
  const {danmaku} = await stage([1]);
  danmaku.hide();
  danmaku.sleep();
  danmaku.wake();
  assert.equal(frames.size, 0);
  danmaku.show();
  assert.equal(frames.size, 1);
});
