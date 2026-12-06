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
// `mode`); `options` reach the engine (e.g. `reserve`, or `height` of the stage).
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

// #52: the top `reserve` pixels belong to pinned (member) comments.
const pinned = {pinned: true};

test('pinned comments take the topmost free rows, then continue below the reserve', async () => {
  const {danmaku, step} = await stage([[0.01, 200, 25, pinned], [0.01, 200, 25, pinned], [0.01, 200, 25, pinned],
    [0.01, 200, 25, pinned], [0.01, 200, 25, pinned]], {reserve: 75});
  step(0.02);
  assert.deepEqual(danmaku.comments.map(cmt => cmt.y), [0, 25, 50, 75, 100]);
});

test('other scrolling comments spread below the reserve and leave it empty with no pinned comment', async () => {
  const rows = [];
  for (let run = 0; run < 100; run++) {
    const {danmaku, step} = await stage([[0.01]], {reserve: 75});
    step(0.02);
    rows.push(danmaku.comments[0].y);
  }
  assert.ok(rows.every(row => row >= 75 && row + 25 <= 400), rows.join());
  assert.ok(rows.some(row => row < 200) && rows.some(row => row >= 200), rows.join());
});

test('top and bottom comments ignore the reserve', async () => {
  const {danmaku, step} = await stage([[0.01, 200, 25, {mode: 'top'}], [0.01, 200, 25, {mode: 'bottom'}]],
    {reserve: 75});
  step(0.02);
  assert.deepEqual(danmaku.comments.map(cmt => [cmt.mode, cmt.y]), [['top', 0], ['bottom', 375]]);
});

test('below a full stage other scrolling comments stay under the reserve', async () => {
  const comments = [];
  for (let n = 0; n < 40; n++) comments.push([0.01]);
  const {danmaku, step} = await stage(comments, {reserve: 75});
  step(0.02);
  assert.ok(danmaku.comments.every(cmt => cmt.y >= 75 && cmt.y + 25 <= 400), danmaku.comments.map(cmt => cmt.y).join());
});

test('a stage too short below the reserve draws other scrolling comments on its last row', async () => {
  const {danmaku, step} = await stage([[0.01], [0.01]], {reserve: 90, height: 100});
  step(0.02);
  assert.deepEqual(danmaku.comments.map(cmt => cmt.y), [75, 75]);
});

test('a reserve given as a function of the stage height follows a resize', async () => {
  const reserve = height => (height >= 300 ? 75 : 25);
  const tall = [], short = [];
  for (let run = 0; run < 50; run++) {
    const {danmaku, step} = await stage([[0.01]], {reserve});
    step(0.02);
    tall.push(danmaku.comments[0].y);
    const resized = await stage([[0.01]], {reserve});
    resized.danmaku.container.offsetHeight = 100;
    resized.danmaku.resize();
    resized.step(0.02);
    short.push(resized.danmaku.comments[0].y);
  }
  assert.ok(tall.every(row => row >= 75 && row + 25 <= 400), tall.join());
  assert.deepEqual([...new Set(short)].sort(), [25, 50], short.join());
});

test('the collision records stay bounded and ordered with pinned comments and a reserve', async () => {
  const rate = 21, seconds = 60, comments = [];
  for (let n = 0; n < rate * seconds; n++) comments.push([n / rate + 0.001, 200, 25, n % 7 ? {} : pinned]);
  const {danmaku, step} = await stage(comments, {reserve: 75});
  let longest = 0;
  for (let time = 0; time < seconds; time += 1 / 60) {
    step(time);
    longest = Math.max(longest, danmaku._.space.rtl.length);
    for (const cmt of danmaku._.runningList) {
      if (!cmt.pinned) assert.ok(cmt.y >= 75, `y ${cmt.y} at ${time}`);
    }
  }
  assert.ok(longest < 200, `rtl records grew to ${longest}`);
  const ranges = danmaku._.space.rtl.map(cr => cr.range);
  assert.deepEqual(ranges, [...ranges].sort((a, b) => a - b), 'records out of order');
});
