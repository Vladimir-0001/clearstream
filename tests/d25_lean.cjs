'use strict';
// Day 25 lean (docs/FRONTEND-PERFORMANCE.md "Day 25: lean"): app.js trimmed back under 167,000 bytes served gzip
// without changing what anyone sees. Each trim here keeps a check that the code it replaced and the code that is left
// give the same answers. The bytes themselves are tests/test_perf_budget.py's.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d25_lean.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const ctx = vm.createContext({ Intl });
vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// Day 11 (docs/IOS-PLAYBACK.md')), ctx);

// The ISO 639-2 table languageName looked codes up in until day 25.
const RETIRED_ISO639_2 = { eng: 'en', swe: 'sv', rus: 'ru', fre: 'fr', fra: 'fr', ger: 'de', deu: 'de', ita: 'it',
  spa: 'es', jpn: 'ja', kor: 'ko', chi: 'zh', zho: 'zh', por: 'pt', pol: 'pl', dut: 'nl', nld: 'nl', dan: 'da',
  nor: 'no', fin: 'fi', tur: 'tr', hin: 'hi', ara: 'ar', cze: 'cs', ces: 'cs', hun: 'hu', gre: 'el', ell: 'el', heb: 'he' };

test('a three-letter code names the language its retired two-letter mapping did, in any case', () => {
  const names = new Intl.DisplayNames(['en'], { type: 'language' });
  for (const [three, two] of Object.entries(RETIRED_ISO639_2)) {
    for (const code of [three, three.toUpperCase(), three[0].toUpperCase() + three.slice(1)]) {
      assert.equal(ctx.languageName(code), names.of(two), code);
    }
  }
  assert.equal(ctx.languageName('fre'), 'French');
  assert.equal(ctx.languageName('ger'), 'German');
});

test('no code, "und" and an unreadable code read as before', () => {
  assert.equal(ctx.languageName(''), '');
  assert.equal(ctx.languageName(null), '');
  assert.equal(ctx.languageName(undefined), '');
  assert.equal(ctx.languageName('und'), '');
  assert.equal(ctx.languageName('x'), 'x'); // DisplayNames throws on it: the code as it came
});
