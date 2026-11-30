// What counts as something to say, and where streamed text is cut into
// spoken lines, on her page (web/app.js) and in the Discord call helper
// (discord/bridge.mjs). Both once assumed English: the page dropped every
// line with no ASCII letter in it, which is why Japanese was silent.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const page = fs.readFileSync(path.join(ROOT, 'web', 'app.js'), 'utf8');
const bridge = fs.readFileSync(path.join(ROOT, 'discord', 'bridge.mjs'), 'utf8');

function regexFrom(source, pattern, what) {
  const found = pattern.exec(source);
  assert.ok(found, `${what} not found`);
  return new RegExp(found[1], found[2]);
}

test('the page speaks lines written wholly in another script', () => {
  const speakable = regexFrom(page, /if \(!voiced\(\) \|\| !\/(.+?)\/([a-z]*)\.test\(text\)\) return(?: act\(0\))?;/, "say()'s check");
  for (const line of ['Hello.', 'こんにちは。', 'はい', '你好', '안녕하세요', 'Привет', '42']) {
    assert.ok(speakable.test(line), line);
  }
  for (const line of ['', '...', ' !? ', '。。。']) assert.ok(!speakable.test(line), JSON.stringify(line));
});

for (const [name, source] of [['page', page], ['bridge', bridge]]) {
  test(`the ${name} cuts streamed speech at Japanese sentence ends`, () => {
    const cutter = regexFrom(source, /\/(\[\.!\?…\]\+\["'\)\\\]\]\*\(\?=\\s\)\|.+?\|\\n\+)\/(g)/, 'the sentence cutter');
    const cutAt = (text) => { let cut = 0; for (const m of text.matchAll(cutter)) cut = m.index + m[0].length; return cut; };
    assert.equal(cutAt('こんにちは。今日は'), 'こんにちは。'.length);
    assert.equal(cutAt('「本当？」と言った'), '「本当？」'.length);
    assert.equal(cutAt('すごい！！次'), 'すごい！！'.length);
    assert.equal(cutAt('まだ途中です'), 0);
    // English is cut as before: only where a space follows.
    assert.equal(cutAt('It costs 3.50 today. And then'), 'It costs 3.50 today.'.length);
    assert.equal(cutAt('Not finished yet'), 0);
  });
}
