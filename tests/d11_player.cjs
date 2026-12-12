'use strict';
// Day 11, player team (docs/IOS-PLAYBACK.md "Day 11: player"). The real openPlayer in the shared harness
// (tests/player_harness.js), and audioLabels/isCommentary from app.js's languages and trickplay slices.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d11_player.cjs
// H1  the header's buttons (Close, Lock): a tap whose pointerdown met the picture (the header hidden) and whose click
//     lands on Close or Lock only wakes the controls (measured in real Chrome: it locked the screen, and closed the
//     player); a tap, a mouse click or a key on a header already shown still presses it
// H2  stallDamage on a busy page: a picture held over buffered data while the page's own timers run late is not
//     called damage; once the page keeps time, a picture still held there is
// H3  U10-5: Lower refused by the NAS (no converter, no graphics card) is greyed out with the NAS's words, and a
//     second press asks nothing; after LOW_REFUSED_MS it may be asked again
// H4  a commentary in its title's own words: the word list (commentary, Kommentar, commentaire, commento, comentario,
//     комментарий…), in the menu's name and in the show's kept soundtrack
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);

// ---------- H1: the header's buttons

// A tap as Chrome on a phone sends it (the real run: pointerdown and pointerup on `video`, the click on Lock's `svg`).
// The dialog's capture phase sees every event first; the stage's only those whose target is inside it. `under`: what
// the pointerdown met: 'picture' (the header hidden, so it takes no pointer) or 'button' (the header shown).
// `pointerType`, `detail`: a mouse, a key (detail 0).
function headTap(t, name, { under = 'picture', pointerType = 'touch', detail = 1, shown = under === 'button' } = {}) {
  const dialog = t.dialog();
  const stage = t.elements.find((e) => String(e.attrs?.class ?? '').startsWith('player-stage') && e.listeners.has('pointerdown'));
  stage.matches = () => shown;
  const head = new t.Element('div', { class: 'player-head' });
  const button = Object.assign(new t.Element('button', { 'aria-label': name }), {
    closest: (s) => (s === '.player-head' ? head : null) });
  const pressed = [];
  const ev = (extra) => ({ pointerId: 7, pointerType, prevented: false, stopped: false,
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }, ...extra });
  const send = (type, event, inStage) => {
    for (const fn of dialog.listeners.get(type) || []) { if (event.stopped) return event; fn(event); }
    if (inStage && !event.stopped) for (const fn of stage.listeners.get(type) || []) { if (event.stopped) break; fn(event); }
    return event;
  };
  const onPicture = under === 'picture';
  if (detail !== 0) {
    send('pointerdown', ev({ target: onPicture ? stage : button }), onPicture);
    send('pointerup', ev({ target: onPicture ? stage : button }), onPicture);
  }
  const down = detail !== 0 ? send('mousedown', ev({ target: button, detail }), false) : null;
  if (down && !down.prevented) button.focus(); // the browser's focus on a press it wasn't stopped from
  const click = send('click', ev({ target: button, detail }), false);
  if (!click.stopped) pressed.push(name); // Lock's own listener, or the dialog's [data-close] one (bubble phase)
  return { down, click, pressed, stage, button };
}

async function playing() {
  const t = harness.player({ info: { mode: 'transcode' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}

test('H1. a tap where the hidden Close or Lock sits only wakes the controls: no close, no lock, no focus left', async () => {
  for (const name of ['Close player', 'Lock screen']) {
    const t = await playing();
    const { down, click, pressed, stage, button } = headTap(t, name);
    assert.ok(click.prevented && click.stopped, `${name}: its click is dropped (before: real Chrome ${name === 'Lock screen' ? 'locked the screen' : 'closed the player'})`);
    assert.deepEqual(pressed, []);
    assert.ok(down.prevented, `${name}: its mouse press is stopped (no focus)`);
    assert.notEqual(t.document.activeElement, button);
    assert.equal(t.document.activeElement, stage);
  }
});

test('H1. also a second late (a busy page), and with the controls\' classes already saying shown (is-loading)', async () => {
  for (const how of [{ late: 900 }, { shown: true }]) {
    const t = await playing();
    const dialog = t.dialog();
    const stage = t.elements.find((e) => String(e.attrs?.class ?? '').startsWith('player-stage') && e.listeners.has('pointerdown'));
    stage.matches = () => !!how.shown;
    const head = new t.Element('div', { class: 'player-head' });
    const close = Object.assign(new t.Element('button'), { closest: (s) => (s === '.player-head' ? head : null) });
    const ev = (target, extra = {}) => ({ target, pointerId: 3, pointerType: 'touch', detail: 1, stopped: false, prevented: false,
      preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }, ...extra });
    for (const type of ['pointerdown', 'pointerup']) {
      const e = ev(stage);
      for (const fn of dialog.listeners.get(type) || []) fn(e);
      for (const fn of stage.listeners.get(type) || []) fn(e);
    }
    if (how.late) await t.advance(how.late, { answer: false });
    const click = ev(close);
    for (const fn of dialog.listeners.get('click') || []) { if (click.stopped) break; fn(click); }
    assert.ok(click.stopped, `${JSON.stringify(how)}: dropped`);
  }
});

test('H1. guard: a tap on a header already shown, a mouse click and a key press Close and Lock as before', async () => {
  for (const how of [{ under: 'button' }, { under: 'button', pointerType: 'mouse' }, { pointerType: 'mouse', under: 'picture' }, { detail: 0 }]) {
    for (const name of ['Close player', 'Lock screen']) {
      const t = await playing();
      const { down, click, pressed } = headTap(t, name, how);
      assert.ok(!click.prevented && !click.stopped, `${name} ${JSON.stringify(how)}: the click reaches the button`);
      assert.ok(!down?.prevented, `${name} ${JSON.stringify(how)}: its press too`);
      assert.deepEqual(pressed, [name]);
    }
  }
});

test('H1. guard: a tap on the shown Close right after a swipe on the picture (no click) still closes', async () => {
  const t = await playing();
  const dialog = t.dialog();
  const stage = t.elements.find((e) => String(e.attrs?.class ?? '').startsWith('player-stage') && e.listeners.has('pointerdown'));
  stage.matches = () => true;
  const ev = (target, extra = {}) => ({ target, pointerId: 1, pointerType: 'touch', detail: 1, stopped: false, prevented: false,
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }, ...extra });
  for (const type of ['pointerdown', 'pointerup']) { // the swipe: down and up on the picture, no click
    const e = ev(stage);
    for (const fn of dialog.listeners.get(type) || []) fn(e);
    for (const fn of stage.listeners.get(type) || []) fn(e);
  }
  const { click, pressed } = headTap(t, 'Close player', { under: 'button' });
  assert.ok(!click.stopped);
  assert.deepEqual(pressed, ['Close player']);
});

test('H1. the header\'s listeners go with the player', async () => {
  const t = await playing();
  const count = (type) => (t.dialog().listeners.get(type) || []).length;
  assert.equal(count('click'), 1, 'the header gate\'s click');
  t.ctx.state.player.destroy();
  assert.equal(count('click'), 0);
  assert.equal(count('mousedown'), 0);
  assert.equal(count('pointerup'), 0);
});

// ---------- H2: stallDamage on a busy page

const watchdogOf = (t) => t.timers.find((x) => x.every && x.fn.toString().includes('stuckSince'));

// A converted film at 0:13 holding over 10 s of buffered data (readyState 4), as the loaded host's headless Chrome
// did (pfu10/slow-after.txt: t 9.6 with [0, 20] buffered, called damage 6.7 s later).
async function heldOverData() {
  const t = harness.player({ info: { mode: 'transcode' }, watchdog: true, session: answering });
  await t.open(); await t.answer(); await t.plays(13);
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 23);
  return t;
}
const hold = (t) => { t.video().currentTime = 13; }; // the watchdog's 0.1 s nudges don't land

test('H2. a picture held over buffered data while the page\'s timers run 3 s late: no damage in 40 s', async () => {
  const t = await heldOverData();
  for (let i = 0; i < 10; i++) { // ten looks, each 4 s after the last (STEP_BUSY_MS is 2.5 s)
    watchdogOf(t).due += 3000;
    await t.advance(4000, { answer: false });
    hold(t);
  }
  assert.equal(t.requests.length, 1, `no repair (before: one at about 8 s): ${t.requests.map((r) => r.path).join(' ')}`);
  assert.doesNotMatch(t.note(), /damaged/);
});

test('H2. once the page keeps time, a picture still held there is damage (6 s from the last late look)', async () => {
  const t = await heldOverData();
  for (let i = 0; i < 3; i++) { watchdogOf(t).due += 3000; await t.advance(4000, { answer: false }); hold(t); }
  const busyUntil = t.now();
  let at = null;
  for (let i = 0; i < 10 && at === null; i++) {
    await t.advance(1000, { answer: false });
    hold(t);
    if (t.requests.length > 1) at = (t.now() - busyUntil) / 1000;
  }
  assert.ok(at !== null, 'the rule came');
  assert.ok(at >= 6 && at <= 8, `${at} s after the last late look`);
  // Day 26 (F4): its first answer is a silent fresh load at 0:13; held there again, it is the copy's.
  assert.equal(t.start(t.requests[1]), 13);
  assert.doesNotMatch(t.note(), /damaged/);
  await t.answer(); await t.plays(0);
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 10);
  for (let i = 0; i < 8 && t.requests.length < 3; i++) { await t.advance(1000, { answer: false }); v.currentTime = 0; }
  assert.match(t.note(), /^This copy is damaged at 0:13/);
});

test('H2. guard: on a page that keeps time the damage rule is as before (within 8 s)', async () => {
  const t = await heldOverData();
  for (let i = 0; i < 8; i++) { await t.advance(1000, { answer: false }); hold(t); }
  assert.equal(t.requests.length, 2);
});

// ---------- H3: U10-5, Lower refused

const NO_GPU = 'A lower quality of this film needs the graphics card, which isn’t available right now. This one keeps the original quality.';
async function refusing(reason = NO_GPU) {
  const t = harness.player({ info: { mode: 'transcode' }, position: 120,
    session: (r, i) => ({ ...answering(r, i), quality: 'auto', ...(low(r) && reason !== null ? { quality_reason: reason } : {}) }) });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
const lowerItem = (t) => t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'low');
const qualityNote = (t) => t.elements.find((e) => e.attrs?.id === 'player-quality-note');

test('H3. Lower refused (no graphics card): greyed out with the NAS\'s words, and a second press restarts nothing', async () => {
  const t = await refusing();
  await t.choose('Quality', 'Lower');
  await t.answer(); await t.plays(0);
  assert.equal(t.requests.filter(low).length, 1);
  const lower = lowerItem(t);
  assert.equal(lower.disabled, true, 'before: Lower stayed on offer');
  assert.equal(lower.getAttribute('aria-disabled'), 'true');
  const note = qualityNote(t);
  assert.ok(note && !note.hidden, 'a line under it');
  assert.equal(note.textContent, NO_GPU);
  assert.equal(t.menu('Quality').element.getAttribute('aria-describedby'), 'player-quality-note');
  assert.equal(t.menu('Quality').items.find((i) => i.checked)?.label, 'Auto', 'what plays');
  const asked = t.requests.length;
  for (let i = 0; i < 3; i++) await t.choose('Quality', 'Lower');
  assert.equal(t.requests.length, asked, 'before: each press restarted the film for the same refusal');
});

test('H3. no reason from the NAS: the player\'s own words; after 2 minutes Lower may be asked again', async () => {
  const t = await refusing(null);
  await t.choose('Quality', 'Lower');
  await t.answer(); await t.plays(0);
  assert.equal(qualityNote(t).textContent, 'Your library couldn’t play this film at a lower quality just now');
  await t.advance(121_000);
  assert.equal(lowerItem(t).disabled, false);
  assert.equal(qualityNote(t).hidden, true, 'the line goes with it');
  assert.equal(t.menu('Quality').element.getAttribute('aria-describedby'), null);
  const asked = t.requests.filter(low).length;
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.filter(low).length, asked + 1);
});

test('H3. guard: a Lower the NAS gives is not greyed out, and no line shows', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, position: 120,
    session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  await t.choose('Quality', 'Lower');
  await t.answer(); await t.plays(0);
  assert.ok(!lowerItem(t).disabled);
  assert.equal(qualityNote(t), undefined);
  assert.equal(t.menu('Quality').items.find((i) => i.checked)?.label, 'Lower');
});

// ---------- H4: commentary

const ctx = vm.createContext({ Intl });
vm.runInContext(SOURCE.slice(SOURCE.indexOf('const languageNames = '), SOURCE.indexOf('// ---------- home ----------')), ctx);
vm.runInContext(SOURCE.slice(SOURCE.indexOf('function trickplayTile('), SOURCE.indexOf('function presentPlayer(')), ctx);
const RUSSIAN = 'Комментарий режиссера'; // Комментарий режиссера
const RUSSIAN_PLURAL = 'Комментарии'; // Комментарии

test('H4. a commentary by its own language\'s word, also inside a longer word and in any case', () => {
  for (const title of ['Commentary', 'Director\'s commentary', 'Commentaries', 'Kommentar', 'Audiokommentar',
    'Commentaire du réalisateur', 'Commento', 'Commenti del regista', 'Comentario del director', 'Komentarz', RUSSIAN,
    RUSSIAN_PLURAL]) {
    assert.equal(ctx.isCommentary(title), true, title);
    assert.equal(ctx.audioLabels([{ codec: 'aac', channels: 2, language: 'ger', title }])[0], 'Commentary · Stereo', title);
  }
  for (const title of ['Deutsch', 'English', 'Original', 'Stereo', 'Documentary', 'Moment', '', undefined, null]) {
    assert.equal(ctx.isCommentary(title), false, String(title));
  }
});

test('H4. the menu names a Russian commentary "Commentary" (before: only the English word)', () => {
  const names = ctx.audioLabels([
    { codec: 'ac3', channels: 6, language: 'rus', title: 'Original' },
    { codec: 'aac', channels: 2, language: 'rus', title: RUSSIAN },
    { codec: 'aac', channels: 2, language: 'ger', title: 'Deutsch' },
  ]);
  assert.deepEqual([...names], ['Russian · 5.1', 'Commentary · Stereo', 'German · Stereo']);
});

test('H4. a show\'s kept Russian soundtrack never falls back to its commentary (before: the commentary, track 1)', async () => {
  const SHOW = { title: 'Mr Halfway', id: 'tt8100001', kind: 'series', episodes: [] }, KEY = `clearstream.player.audio:viewer:mrhalfway`;
  const tracks = [{ codec: 'ac3', channels: 6, language: 'eng', title: 'English', default: true },
    { codec: 'aac', channels: 2, language: 'rus', title: RUSSIAN, default: false },
    { codec: 'aac', channels: 2, language: 'rus', title: 'Stereo', default: false }];
  const t = harness.player({ info: { mode: 'remux', audio: tracks }, context: { nextEpisodeAfter: () => null } });
  t.storage.set(KEY, JSON.stringify({ language: 'rus', title: 'Дубляж', commentary: false }));
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S02E03', kind: 'video', mtime: 1 }, null, { title: SHOW, season: 2, episode: 3 }, {});
  await t.flush();
  assert.match(t.requests[0].path, /[?&]audio=2(&|$)/, t.requests[0].path);
});

test('H4. the font-subset rule: no Cyrillic character or \\u escape of one in app.js outside comments', () => {
  const lines = SOURCE.split('\n').filter((l) => !l.trim().startsWith('//'));
  const decoded = lines.join('\n').replace(/\\u\{([0-9a-fA-F]+)\}|\\u([0-9a-fA-F]{4})/g, (_, a, b) => String.fromCodePoint(parseInt(a || b, 16)));
  assert.doesNotMatch(decoded, /[Ѐ-ӿ]/);
});
