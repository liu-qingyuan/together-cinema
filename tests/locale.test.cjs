const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const assets = path.join(__dirname, '../web/assets');
function language(languages, saved, blocked = false) {
  const store = new Map(saved ? [['watchLanguage', saved]] : []);
  const context = vm.createContext({navigator: {languages}, Intl, Date,
    localStorage: {getItem(k) {if (blocked) throw Error('blocked'); return store.get(k);},
      setItem(k, v) {if (blocked) throw Error('blocked'); store.set(k, v);}}});
  for (const file of ['locale-zh-CN.js', 'locale-en.js', 'locale.js']) vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), context);
  return {locale: context.CinemaLocale, store};
}
const run = (context, file) => vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), context);
// A page: only locale.js is in the HTML; it writes the shown language's pack, and appends another one when chosen.
function page(languages) {
  const written = [], appended = [], events = [];
  const document = {written, appended, events, documentElement: {}, head: {append: script => appended.push(script)},
    write: html => written.push(html), createElement: () => ({remove() {}}), querySelectorAll: () => [],
    getElementById: () => null, addEventListener() {}, dispatchEvent: event => events.push(event.type)};
  const context = vm.createContext({navigator: {languages}, Intl, Date, Event: class {constructor(type) {this.type = type;}},
    localStorage: {getItem() {}, setItem() {}}, document});
  run(context, 'locale.js');
  return {context, document, locale: context.CinemaLocale};
}
test('only the shown language pack loads; switching loads the other one before it applies', async () => {
  const {context, document, locale} = page(['en-US']);
  assert.deepEqual(document.written, ['<script src="/assets/locale-en.js?v=1"><\/script>']);
  run(context, 'locale-en.js');
  assert.equal(locale.t('room.code'), 'Room code');
  const switching = locale.setLanguage('zh-CN');
  assert.equal(document.appended.length, 1);
  assert.match(document.appended[0].src, /^\/assets\/locale-zh-CN\.js\?v=\d+$/);
  assert.equal(locale.language, 'en');
  run(context, 'locale-zh-CN.js');
  document.appended[0].onload();
  await switching;
  assert.equal(locale.language, 'zh-CN');
  assert.equal(locale.t('room.code'), '房间码');
  assert.deepEqual(document.events, ['languagechange']);
  locale.setLanguage('en');
  assert.equal(locale.language, 'en', 'a loaded pack switches at once');
  assert.equal(document.appended.length, 1);
});
test('local language resolves preferences and still switches when storage is unavailable', () => {
  assert.equal(language(['fr', 'en-GB']).locale.language, 'en');
  assert.equal(language(['zh-TW', 'en']).locale.language, 'zh-CN');
  assert.equal(language(['ja']).locale.language, 'zh-CN');
  assert.equal(language(['en'], 'zh-CN').locale.language, 'zh-CN');
  assert.equal(language(['en'], 'invalid').locale.language, 'en');
  const {locale, store} = language(['zh-CN']);
  locale.setLanguage('en');
  assert.equal(locale.language, 'en');
  assert.equal(store.get('watchLanguage'), 'en');
  const unavailable = language(['en'], null, true).locale;
  unavailable.setLanguage('zh-CN');
  assert.equal(unavailable.language, 'zh-CN');
});

test('stable error IDs localize while unknown and legacy responses remain readable', async () => {
  const {locale} = language(['en']);
  const known = await locale.responseError({text: async () => '旧中文错误', headers: {get: () => 'source_expired'}});
  assert.equal(locale.t(locale.error(known).key), 'Online source expired or released. Find the source again.');
  for (const code of [null, 'future_error']) {
    const legacy = await locale.responseError({text: async () => 'Readable legacy detail', headers: {get: () => code}});
    assert.equal(locale.error(legacy), 'Readable legacy detail');
  }
  assert.throws(() => locale.t('room.label'), /Missing interpolation/);
  assert.throws(() => locale.t('missing.key'), /Missing translation/);
  assert.equal(locale.t('network.filmTitle', {title: '<original> 中文', mode: locale.message('network.direct')}), '<original> 中文 · Direct');
});

test('upload rejections explain local conversion in English', async () => {
  const {locale} = language(['en']);
  for (const code of ['upload_unreadable', 'upload_needs_reencode', 'upload_hdr']) {
    const rejected = await locale.responseError({text: async () => '请在电脑上转成 H.264 MP4 后重新上传', headers: {get: () => code}});
    const text = locale.t(locale.error(rejected).key);
    assert.match(text, /Convert it to an H\.264 MP4 on your computer/);
    assert.doesNotMatch(text, /[一-鿿]/);
  }
});
