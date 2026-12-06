// Row allocation of the bundled Danmaku 2.0.10 engine, driven frame by frame with a stub DOM.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL} = require('node:url');

const frames = [];
function element(width = 0, height = 0) {
  return {style: {}, children: [], offsetWidth: width, offsetHeight: height,
    appendChild(child) { this.children.push(...(child.fragment ? child.children.splice(0) : [child])); return child; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); return child; },
    get lastChild() { return this.children.at(-1) || null; }};
}
globalThis.window = {performance: {now: () => 0}, requestAnimationFrame: callback => frames.push(callback)};
globalThis.document = {createElement: () => element(),
  createDocumentFragment: () => Object.assign(element(), {fragment: true})};
const engine = import(pathToFileURL(path.join(__dirname, '../web/assets/danmaku-2.0.10.dom.js')).href);

// A 1000x400 stage playing `comments` (25px high scrolling comments, `extra` adds e.g. `pinned` or
// `mode`); `options` reach the engine (e.g. `speed`, or `height` of the stage).
// `step(t)` draws the frame at media time t.
async function stage(comments, {height = 400, ...options} = {}) {
  const {default: Danmaku} = await engine;
  frames.length = 0;
  const media = {currentTime: 0, paused: false, addEventListener() {}};
  const danmaku = new Danmaku({container: element(1000, height), media, speed: 144, ...options,
    comments: comments.map(([time, width = 200, height = 25, extra = {}]) => ({text: 'x', time, width, height, ...extra}))});
  return {danmaku, step(time) { media.currentTime = time; frames.shift()(time * 1000); }};
}

test('scrolling comments on an empty stage spread over it instead of taking the top row', async () => {
  const rows = [];
  for (let run = 0; run < 100; run++) {
    const {danmaku, step} = await stage([[0.01]]);
    step(0.02);
    rows.push(danmaku.comments[0].y);
  }
  assert.ok(rows.some(row => row > 0) && rows.some(row => row >= 200), rows.join());
  assert.ok(rows.every(row => row >= 0 && row + 25 <= 400), rows.join());
});

test('a comment is drawn on the row its collision record holds, even on the bottom free row', async () => {
  const random = Math.random;
  try {
    for (const pick of [0, 0.5, 0.999999]) {
      Math.random = () => pick;
      const {danmaku, step} = await stage([[0.01]]);
      step(0.02);
      const record = danmaku._.space.rtl.find(cr => cr.width === 200);
      assert.equal(danmaku.comments[0].y, record.range - record.height, `random ${pick}`);
    }
  } finally {
    Math.random = random;
  }
});

test('a comment measured with no height (empty text, hidden layer) is still placed', async () => {
  const {danmaku, step} = await stage([[0.01, 0, 0]]);
  step(0.02);
  assert.equal(danmaku.comments[0].y, 0);
});

test('the collision records stay bounded while a dense stream overflows the stage', async () => {
  const rate = 21, seconds = 180, comments = [];
  for (let n = 0; n < rate * seconds; n++) comments.push([n / rate + 0.001]);
  const {danmaku, step} = await stage(comments);
  let longest = 0;
  for (let time = 0; time < seconds; time += 1 / 60) {
    step(time);
    longest = Math.max(longest, danmaku._.space.rtl.length);
  }
  assert.ok(longest < 200, `rtl records grew to ${longest}`);
  const ranges = danmaku._.space.rtl.map(cr => cr.range);
  assert.deepEqual(ranges, [...ranges].sort((a, b) => a - b), 'records out of order');
});

// #60: member (`pinned`) comments are drawn above external ones and share every row with them; with
// no free row an external scrolling comment is dropped and a member one takes upstream's choice.
const pinned = {pinned: true};

test('member and external scrolling comments can both take the first row', async () => {
  const random = Math.random;
  try {
    Math.random = () => 0;
    for (const extra of [{}, pinned]) {
      const {danmaku, step} = await stage([[0.01, 200, 25, extra]]);
      step(0.02);
      assert.equal(danmaku.comments[0].y, 0, JSON.stringify(extra));
    }
  } finally {
    Math.random = random;
  }
});

test('on a full stage an external scrolling comment is dropped and a member one takes upstream\'s row', async () => {
  const comments = [];
  // 15 rows of 25px fill the 400px stage: a free row ends above its last pixel
  for (let n = 0; n < 15; n++) comments.push([0.01]);
  comments.push([0.01], [0.01, 200, 25, pinned], [0.01], [0.01, 200, 25, pinned], [0.01]);
  const {danmaku, step} = await stage(comments);
  step(0.02);
  const running = danmaku._.runningList;
  assert.equal(running.length, 17);
  assert.equal(running.filter(cmt => cmt.pinned).length, 2);
  assert.equal(danmaku._.stage.children.length, 17, 'a dropped comment left its node on the stage');
  assert.ok(running.every(cmt => danmaku._.stage.children.includes(cmt.node)));
  assert.equal(danmaku._.space.rtl.length, 17 + 2, 'a dropped comment took a row record');
  const rows = running.filter(cmt => !cmt.pinned).map(cmt => cmt.y).sort((a, b) => a - b);
  assert.deepEqual(rows, Array.from({length: 15}, (_, n) => n * 25));
  // upstream: after the last colliding record (range 375, then 400), wrapped by height - 25
  assert.deepEqual(running.filter(cmt => cmt.pinned).map(cmt => cmt.y), [0, 25]);
});

test('top and bottom comments keep upstream\'s rows, also past a full stage', async () => {
  const comments = [];
  for (let n = 0; n < 17; n++) comments.push([0.01, 200, 25, {mode: 'top'}], [0.01, 200, 25, {mode: 'bottom'}]);
  const {danmaku, step} = await stage(comments);
  step(0.02);
  const rows = mode => danmaku._.runningList.filter(cmt => cmt.mode === mode).map(cmt => cmt.y);
  const edge = Array.from({length: 16}, (_, n) => n * 25);
  assert.deepEqual(rows('top'), [...edge.slice(0, 15), 0, 25]);  // upstream wraps by height - 25
  assert.deepEqual(rows('bottom'), [...edge.map(row => 375 - row), 375]);
  assert.equal(danmaku._.stage.children.length, 34);
});

test('a dense mix of member and external comments keeps records bounded and no stray node', async () => {
  const rate = 21, seconds = 60, comments = [];
  for (let n = 0; n < rate * seconds; n++) comments.push([n / rate + 0.001, 200, 25, n % 7 ? {} : pinned]);
  const {danmaku, step} = await stage(comments, {speed: 30});  // slow, so the stage stays full
  let longest = 0, dropped = 0;
  for (let time = 0; time < seconds; time += 1 / 60) {
    step(time);
    longest = Math.max(longest, danmaku._.space.rtl.length);
    assert.equal(danmaku._.stage.children.length, danmaku._.runningList.length, `stray nodes at ${time}`);
  }
  dropped = danmaku.comments.filter(cmt => cmt.y === null).length;
  assert.ok(dropped > 0, 'the stage never filled');
  assert.ok(danmaku.comments.every(cmt => !cmt.pinned || cmt.y !== null), 'a member comment was dropped');
  assert.ok(longest < 200, `rtl records grew to ${longest}`);
  const ranges = danmaku._.space.rtl.map(cr => cr.range);
  assert.deepEqual(ranges, [...ranges].sort((a, b) => a - b), 'records out of order');
});
