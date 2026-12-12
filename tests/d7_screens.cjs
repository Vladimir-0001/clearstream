// Day 7, screens team (docs/PLAY-NOW.md "Day 7: screens"), on the real openPlayer (tests/player_harness.js) and the
// real packWords. Run: node --test tests/d7_screens.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// S1  U7-3: the "Playing on too many screens" card names the screen that took over and offers "Play here instead",
//     which asks the server to give the place back (POST /api/media/screens/take-back) and then starts here again.
// S2  an older server (no /screens/taken), or none recorded: the day-3 card with Try again, as before.
// S3  a re-encode another account needed is still "Your library is converting other films", and asks nothing more.
// P1  U7-7: the pack chooser no longer says an episode waits for the whole download.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { player, between, text } = require('./player_harness.js');
const PinnedDate = require('./fixed_locale.js').pinnedDate(Date); // day 30: clock times as the page shows them

const LIMIT = 'Your account is already playing on 2 other screens, as many as one account can at once. Playback here stopped when one of them started; stop one to watch here. A screen closed without stopping frees its place within about 1–3 minutes.';
const TAKEN = "Your other screen (Chrome on Linux) took this screen's place 2 minutes ago: one account can play on 2 screens at once. Play here instead to stop it there, or watch here once one of your screens stops.";
const refused = (message) => Object.assign(new Error(message), { status: 409 });

// The player, its first start refused with `message`; `taken`: what GET /api/media/screens/taken answers (undefined:
// an older server, 404). Every other ask goes to the harness. `asked` records the screens asks.
function refusedPlayer(message, taken) {
  const t = player({ session: (r, i) => (i === 0 ? refused(message) : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'event' }) });
  const harness = t.ctx.api;
  t.asked = [];
  t.ctx.api = (url, opts = {}) => {
    if (!url.startsWith('/api/media/screens/')) return harness(url, opts);
    t.asked.push(`${opts.method ?? 'GET'} ${url}`);
    if (url === '/api/media/screens/taken' && taken !== undefined) return Promise.resolve(taken);
    if (url === '/api/media/screens/take-back' && taken !== undefined) return Promise.resolve(null);
    return Promise.reject(Object.assign(new Error('Not Found'), { status: 404 }));
  };
  return t;
}
const button = (t, words) => t.elements.find((e) => e.tag === 'button' && text(e) === words);

test('S1. the card names who took over, and Play here instead takes the place back', async () => {
  const t = refusedPlayer(LIMIT, { text: TAKEN, holds: true, ago: 120 });
  await t.open();
  await t.answer();
  const card = t.card();
  assert.equal(card.title, 'Playing on too many screens');
  // Day 8 (tests/d8_player.cjs F1): the choice is the card's own button (fail's `action`), no longer in its words.
  // Day 8 follow-up (tests/d8_followup.cjs C3): the "when" is this device's clock time, from the answer's `ago`.
  // Day 11, player 3 (tests/d11_player3.cjs C2): a 2-digit hour, and "has had … since" while that screen holds it.
  const at = new PinnedDate(t.now() - 120_000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  assert.equal(card.text, TAKEN.replace("took this screen's place 2 minutes ago", `has had this screen's place since ${at}`), 'the server’s words');
  assert.deepEqual(card.buttons, ['Play here instead', 'Close'], 'then the choice; no Try again: it would only get the same answer');
  assert.deepEqual(t.asked, ['GET /api/media/screens/taken']);
  const here = button(t, 'Play here instead');
  assert.ok(here, 'a Play here instead button');
  assert.equal(t.document.activeElement, here, 'focused: the choice the viewer came for');
  here.attrs.onclick();
  await t.flush();
  assert.deepEqual(t.asked, ['GET /api/media/screens/taken', 'POST /api/media/screens/take-back']);
  assert.equal(t.requests.length, 2, 'then a fresh start here');
  assert.ok(t.asked.indexOf('POST /api/media/screens/take-back') >= 0 && t.requests[1], 'asked after the tap, never before');
});

test('S1. the refused player never takes the place back by itself', async () => {
  const t = refusedPlayer(LIMIT, { text: TAKEN, holds: true, ago: 1 });
  await t.open();
  await t.answer();
  await t.advance(60_000);
  assert.equal(t.requests.length, 1, 'no start of its own');
  assert.ok(!t.asked.some((a) => a.startsWith('POST')), 'no take-back without a tap');
});

test('S2. an older server, or no screen recorded: the day-3 card, with Try again', async () => {
  for (const taken of [undefined, { text: null }]) {
    const t = refusedPlayer(LIMIT, taken);
    await t.open();
    await t.answer();
    assert.deepEqual(t.card(), { title: 'Playing on too many screens', text: LIMIT, buttons: ['Try again', 'Close'] });
    assert.equal(button(t, 'Play here instead'), undefined);
  }
});

test('S3. another account’s re-encode is no screen limit and asks nothing more', async () => {
  const words = 'Your library converts 2 films at once, and another account needed one, so the film converting here was stopped.';
  const t = refusedPlayer(words, { text: TAKEN, holds: true, ago: 1 });
  await t.open();
  await t.answer();
  assert.equal(t.card().title, 'Your library is converting other films');
  assert.deepEqual(t.asked, []);
});

test('P1. U7-7: a pack’s line says the episode plays as it arrives, not when the download finishes', () => {
  const ctx = vm.createContext({});
  vm.runInContext(between('function packSpan(', '// ---------- press play ----------'), ctx);
  const pack = (kind, seasons) => ({ release: { kind, seasons } });
  for (const packs of [[pack('season', [3])], [pack('series', [1, 2, 3]), pack('series', [1, 2, 3])]]) {
    const { line } = ctx.packWords(packs, { season: 3, episode: 2 }, 'Mr Halfway S3 E2');
    assert.doesNotMatch(line, /when the download finishes/);
    // Day 8 (tests/d8_words.cjs W1, U8-2): the pack comes in order, so the episode plays once the download reaches it.
    assert.match(line, /It downloads in order, from its first episode: your episode plays once the download has reached it, and one already downloaded plays straight away\.$/);
  }
});
