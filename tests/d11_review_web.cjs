'use strict';
// Day 11 review fixes, web (docs/IOS-PLAYBACK.md "Day 11 review fixes: web"): the independent client review of
// 186e090's player. The real openPlayer in the shared harness (tests/player_harness.js), and isCommentary from
// app.js's languages slice.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d11_review_web.cjs
// R1  askLower's grant uses the answer's moment: a pause while the NAS answers stays paused (before: the film started
//     on its own), the film played on meanwhile isn't thrown back to where the ask went out, and a seek meanwhile
//     drops the answer (before: the grant jumped back to the ask's spot)
// R2  a permanent refusal (`not_lower`) holds only while the NAS copies the film: re-encoded (a damaged copy's
//     repair, `p.force`), Lower is on offer again (before: greyed out with untrue words for the whole viewing)
// R3  a commentary by the day-9 stems (comment, coment, komment, koment, and the Russian/Ukrainian ones), in any case
//     and with or without accents: Comentário, commentaar, komentář, kommentár (before: no label)
// R4  after the end, a seek takes "Watch again" off the play buttons too (before: "Watch again" that played from the
//     new spot); back at the load's 0:00 it is Replay, as replayed() says
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const NOT_LOWER = "This film is already small: a lower quality wouldn't load any faster. This one keeps the original quality.";
const lowerItem = (t) => t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'low');
const qualityNote = (t) => t.elements.find((e) => e.attrs?.id === 'player-quality-note');
const checked = (t) => t.menu('Quality').items.find((i) => i.checked)?.label;

function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);

// A film the NAS copies (remux), from 10:00, playing; its lower quality granted.
async function copied({ watchdog = false, info = {} } = {}) {
  const t = harness.player({ watchdog, position: 600, limit: 7200, info: { mode: 'remux', ...info },
    session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
const pause = async (t) => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };

// ---------- R1: askLower's grant

test('R1. the viewer\'s Lower: paused while the NAS answers, the granted quality loads paused (before: it played)', async () => {
  const t = await copied();
  const v = t.video();
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.filter(low).length, 1, 'the ask is out');
  await t.advance(3000, { answer: false }); // the NAS holds the ask while its encoder starts (up to 8 s)
  await pause(t);
  await t.answer();
  assert.equal(t.requests.length, 2, 'played from the answer');
  assert.equal(v.paused, true, 'before: the grant called play() and the film started on its own');
  assert.equal(checked(t), 'Lower');
});

test('R1. Auto\'s step down: paused while the NAS answers, the granted quality loads paused (before: it played)', async () => {
  const t = await copied({ watchdog: true });
  const run = await t.stepDown({ kbps: 700 });
  assert.ok(run.request, 'Auto asked');
  await pause(t);
  await t.answer();
  assert.equal(t.requests.length, 2);
  assert.equal(t.video().paused, true, 'before: the film started on its own');
});

test('R1. the film plays on while the NAS answers: the lower quality starts where it is, not where the ask went out', async () => {
  const t = await copied();
  const v = t.video();
  await t.choose('Quality', 'Lower');
  for (let s = 1; s <= 5; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000, { answer: false }); }
  await t.answer();
  assert.equal(t.requests.length, 2, 'played from the answer');
  assert.equal(t.client().config.startPosition, 5, 'before: 0, five seconds back');
  assert.equal(v.paused, false, 'it was playing, and plays on');
});

test('R1. a seek inside the buffer while the NAS answers: the answer is dropped (before: it jumped back)', async () => {
  const t = await copied();
  const calls = spy(t);
  const v = t.video(), before = t.client();
  await t.choose('Quality', 'Lower');
  v.currentTime = 40; v.emit('seeking'); v.emit('seeked'); // 10:40, buffered: no new load
  await t.advance(1000, { answer: false });
  await t.answer(); await t.flush();
  assert.equal(t.client(), before, 'before: a new hls.js at 10:00, 40 s back');
  assert.equal(before.destroyed, false);
  assert.deepEqual(deletes(calls), ['/api/media/hls/s1'], 'the unwanted answer\'s session ended');
  assert.equal(t.requests.length, 2, 'nothing restarted');
  assert.equal(checked(t), 'Auto', 'what plays: Lower may be picked again');
  assert.ok(!lowerItem(t).disabled);
  assert.equal(t.note(), '', 'the "Asking…" words go');
});

test('R1. a seek inside the buffer while Auto asks: dropped, and Auto may ask again later', async () => {
  const t = await copied({ watchdog: true });
  const calls = spy(t);
  const run = await t.stepDown({ kbps: 700 });
  const v = t.video(), before = t.client();
  v.currentTime = run.at + 60; v.emit('seeking'); v.emit('seeked');
  await t.answer(); await t.flush();
  assert.equal(t.client(), before, 'before: reloaded at the ask\'s spot');
  assert.deepEqual(deletes(calls), [`/api/media/hls/s${t.requests.indexOf(run.request)}`]);
  const again = await t.stepDown({ kbps: 700, from: run.at + 60 });
  assert.ok(again.request, 'a fresh slow measure asks again');
});

// ---------- R2: a permanent refusal holds only while the NAS copies

test('R2. not_lower, then the copy is damaged and re-encoded: Lower is on offer again, and asks', async () => {
  const t = await copied({ info: { low_code: 'not_lower', low_reason: NOT_LOWER } });
  assert.equal(lowerItem(t).disabled, true, 'greyed out while the NAS copies the film (day 11, player 3)');
  await t.plays(1.2);
  await t.decodeError(); // #83: the same spot again first
  await t.answer();
  await t.decodeError(); // it fails there again, the copy is damaged: a re-encode at the spot (p.force)
  assert.match(t.requests.at(-1).path, /force=true/);
  await t.answer(); await t.plays(0);
  assert.equal(lowerItem(t).disabled, false, 'before: greyed out for the whole viewing, with "already small"');
  assert.notEqual(qualityNote(t)?.hidden, false, 'its words go');
  const asked = t.requests.length;
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.length, asked + 1, 'Lower asks the re-encode for its lower quality');
  assert.ok(low(t.requests.at(-1)) && /force=true/.test(t.requests.at(-1).path));
});

test('R2. guard: not_lower on a film the NAS copies stays greyed out for the whole viewing', async () => {
  const t = await copied({ info: { low_code: 'not_lower', low_reason: NOT_LOWER } });
  await t.advance(30 * 60_000);
  assert.equal(lowerItem(t).disabled, true);
  assert.equal(qualityNote(t)?.textContent, NOT_LOWER);
});

// ---------- R3: commentary stems

const ctx = vm.createContext({ Intl });
vm.runInContext(SOURCE.slice(SOURCE.indexOf('const languageNames = '), SOURCE.indexOf('// ---------- home ----------')), ctx);
vm.runInContext(SOURCE.slice(SOURCE.indexOf('function trickplayTile('), SOURCE.indexOf('function presentPlayer(')), ctx); // audioLabels
const UKRAINIAN = String.fromCodePoint(0x41a, 0x43e, 0x43c, 0x435, 0x43d, 0x442, 0x430, 0x440); // Коментар
const RUSSIAN = String.fromCodePoint(0x41a, 0x43e, 0x43c, 0x43c, 0x435, 0x43d, 0x442, 0x430, 0x440, 0x438, 0x439); // Комментарий

test('R3. a commentary by the day-9 stems, with or without accents (before: Comentário, commentaar, komentář lost it)', () => {
  for (const title of ['Comentário do realizador', 'Comentario', 'COMENTÁRIOS', 'Audiocommentaar', 'Commentaar van de regisseur',
    'Komentář režiséra', 'Komentar', 'Rendezői kommentár', 'Kommentar', 'Commentary', 'Commentaire', 'Commento', 'Komentarz',
    RUSSIAN, UKRAINIAN, 'Director’s Commentary']) {
    assert.equal(ctx.isCommentary(title), true, title);
    assert.equal(ctx.audioLabels([{ codec: 'aac', channels: 2, language: 'por', title }])[0], 'Commentary · Stereo', title);
  }
  for (const title of ['Deutsch', 'English', 'Original', 'Stereo', 'Documentary', 'Moment', 'Momento', 'Complemento',
    'Português', '', undefined, null]) {
    assert.equal(ctx.isCommentary(title), false, String(title));
  }
});

// ---------- R4: the end, then a seek

const endCard = (t) => t.elements.find((e) => e.attrs?.class === 'player-end');
const named = (t, label) => t.elements.filter((e) => e.tag === 'button' && e.getAttribute('aria-label') === label);

test('R4. after the end, a seek in the film: the play buttons say Play, and play goes on from there', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  assert.ok(named(t, 'Watch again').length >= 2);
  const v = t.video();
  v.ended = false; v.currentTime = 1800; v.emit('seeking'); await t.flush();
  assert.equal(endCard(t).hidden, true);
  assert.equal(named(t, 'Watch again').length, 0, 'before: "Watch again" stayed, and pressing it played from 40:00');
  assert.ok(named(t, 'Play').length >= 2, t.buttons().join(' · '));
  v.emit('seeked'); await t.flush();
  assert.equal(named(t, 'Watch again').length, 0);
  const asked = t.requests.length;
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.requests.length, asked, 'plays on from the seek, no Replay load');
});

test('R4. after the end, back at the load\'s 0:00: Replay, as play would do (replayed)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  const v = t.video();
  v.ended = false; v.currentTime = 0; v.emit('seeking'); v.emit('seeked'); await t.flush();
  assert.ok(named(t, 'Watch again').length >= 2, t.buttons().join(' · '));
  v.paused = false; v.emit('play'); await t.flush();
  assert.equal(t.start(t.requests.at(-1)), 0, 'Replay from the film\'s 0:00');
});

test('R4. a new load after the end (here the viewer\'s Lower on a converted film): the end goes from the buttons too', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd();
  assert.ok(named(t, 'Watch again').length >= 2);
  await t.choose('Quality', 'Lower');
  assert.ok(low(t.requests.at(-1)), 'a new load');
  assert.equal(named(t, 'Watch again').length, 0, 'before: "Watch again" on a load that is not at its end');
  assert.equal(endCard(t).hidden, true);
});
