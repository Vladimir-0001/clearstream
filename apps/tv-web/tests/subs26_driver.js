'use strict';
// Bug #26 (README "Bug #26: Get English subtitles on the TV"): the whole TV app (tv_harness, no Chrome) playing one
// file, with every subtitle ask (the list, each .vtt, the kept pick's PUT) answered by the REAL server route: the test
// that starts this (tests/test_tv_get_subtitles_26.py) performs each one with the app's TestClient and a fake provider.
// Lines on stdout that start with "@@" are this bridge's (the app's own console lines pass through untouched):
//   @@{"ask":n,"method","path","query","body"}  answered on stdin by {"n":n,"status","body","headers"}
//   @@{"ask":n,"release":true}                   the held provider search may finish now (answered when it is set)
//   @@{"ask":n,"other":true}                     another screen presses Get English now (answered when it is done)
//   @@{"done":{...}}                             what the viewer saw and what the app asked
// Run by the pytest only: node subs26_driver.js '{"scenario":"...","media":ID}'.
const readline = require('node:readline');
const { tv, reply } = require('./tv_harness.js');

const { scenario, media } = JSON.parse(process.argv[2]);
const waiting = new Map();
let asks = 0;
readline.createInterface({ input: process.stdin }).on('line', (line) => {
  const got = JSON.parse(line);
  const entry = waiting.get(got.n);
  waiting.delete(got.n);
  if (entry) entry.resolve(got);
});
const send = (msg) => process.stdout.write('@@' + JSON.stringify(msg) + '\n');
const server = (fields) => new Promise((resolve) => {
  const n = ++asks;
  waiting.set(n, { resolve, path: fields.path || '' });
  send({ ask: n, ...fields });
});
// One list ask can be held: 'late' asks the server now and lands when `open` resolves (an answer overtaken by a later
// one); 'defer' asks the server only once `open` resolves (the list changed while the menu was open).
let listGate = null;
const gate = (mode) => { let open; listGate = { mode, open: new Promise((r) => { open = r; }) }; return open; };
const bridged = async (req) => {
  const held = /\/subtitles$/.test(req.path) && req.method === 'GET' && listGate;
  if (held) listGate = null;
  if (held && held.mode === 'defer') await held.open;
  const got = await server({ method: req.method, path: req.path, query: req.query, body: req.body });
  if (held && held.mode === 'late') await held.open;
  return reply(got.status, got.body, got.headers);
};
const pause = () => new Promise((r) => setTimeout(r, 5));

async function main() {
  const base = `/api/media/${media}/subtitles`;
  const answers = { [base]: bridged, [`${base}/find.vtt`]: bridged, [`${base}/fen.vtt`]: bridged,
    [`/api/playback/${media}/tracks`]: bridged };
  // A screen that saved the press itself ("find") as this file's pick, as the TV app did before this fix.
  if (scenario.startsWith('remembered')) answers[`/api/playback/${media}`] = { position: 0, duration: 5657.12, updated_at: 0,
    server_time: 1_700_000_000, tracks: { subtitle: { id: 'find', language: '', forced: false } } };
  // playback-info carries the account's language (media.py `_language_choice`); the harness's default has none.
  const t = await tv({ media: [media], answers, info: { language: 'en' } });
  const el = () => t.H.screens.player.el;
  const subsText = () => el().querySelector('.subs').textContent;
  const toastText = () => { const x = t.document.body.querySelector('.toast'); return x && /\bshow\b/.test(x.className) ? x.textContent : ''; };
  // Until no ask is out at the server, or only ones `except` names (a press held at the provider).
  const settle = async (except = () => false) => {
    for (let quiet = 0; quiet < 3;) {
      await t.flush();
      if ([...waiting.values()].some((w) => !except(w.path))) { quiet = 0; await pause(); } else quiet += 1;
    }
  };
  const held = (path) => path.endsWith('/find.vtt');
  // Opens Subtitles and waits for the list it asks again (the fixed app re-renders the menu when it changed).
  const menu = async () => {
    el().querySelectorAll('.osd-btn').find((b) => b.getAttribute('aria-label') === 'Subtitles')._activate();
    await settle(held);
    return el().querySelectorAll('.menu-item');
  };
  const label = (r) => r.textContent.replace(/^✓/, '');
  const rows = async () => {
    const out = (await menu()).map((r) => ({ label: label(r), on: r.textContent.startsWith('✓') }));
    await t.key('back');
    return out;
  };
  const pick = async (name) => {
    const items = await menu();
    const row = items.find((r) => label(r) === name) || items.find((r) => label(r).startsWith(name + ' '));
    if (!row) throw new Error(`no "${name}" in the menu: ${JSON.stringify(items.map(label))}`);
    row._activate();
    const said = t.note(); // what the viewer reads while the press waits
    await t.flush();
    return said;
  };

  await t.open(media);
  await t.answer();
  await t.manifest();
  await t.plays(2);
  await settle();
  const before = { asks: t.asked(/\/find\.vtt/).length, toast: toastText(), subs: subsText(), menu: await rows() };
  let releasedAt = null, looking = null, again = null, late = null, focus = null;
  if (scenario === 'off-while-finding') {
    // The press's ask is held at the provider (it stays out) while Off is picked and kept.
    looking = await pick('Get English subtitles');
    await pick('Off');
    await settle(held);
    releasedAt = t.requests.length;
    await server({ release: true });
  } else if (scenario === 'double-press') {
    // The press is pressed again while its ask is still at the provider (desk review of 46441a4f).
    looking = await pick('Get English subtitles');
    await settle(held);
    again = { said: await pick('Get English subtitles') };
    await settle(held);
    Object.assign(again, { note: t.note(), asks: t.asked(/\/find\.vtt/).length });
    await server({ release: true });
  } else if (scenario === 'late-list') {
    // The list asked as Subtitles opened (the press still finding) lands after the press swapped in the found track.
    looking = await pick('Get English subtitles');
    await settle(held);
    const open = gate('late');
    await menu();
    await t.key('back');
    await server({ release: true });
    await settle();
    open();
    await settle();
    gate('defer'); // never opened: the menu as the TV holds it now, before any later list
    late = (await menu()).map((r) => ({ label: label(r), on: r.textContent.startsWith('✓') }));
    await t.key('back');
  } else if (scenario === 'focus-kept') {
    // The viewer moved down the open menu when a list with a new track redraws it (another screen found English).
    const open = gate('defer');
    el().querySelectorAll('.osd-btn').find((b) => b.getAttribute('aria-label') === 'Subtitles')._activate();
    await settle();
    // The harness lays nothing out, so the cursor is put on the row as a remote's down key would (quality9.test.js).
    t.H.nav.current = [...el().querySelectorAll('.menu-item')].find((r) => label(r) === 'Get English subtitles') || null;
    focus = { moved: t.H.nav.current && label(t.H.nav.current) };
    await server({ other: true });
    open();
    await settle();
    Object.assign(focus, { after: label(t.H.nav.current), rows: [...el().querySelectorAll('.menu-item')].map(label) });
    await t.key('back');
    await pick('English');
  } else if (scenario === 'found-elsewhere') {
    // Another screen finds the English file after this one opened: opening Subtitles again offers it.
    await server({ other: true });
    await pick('English');
  } else if (!scenario.startsWith('remembered')) {
    looking = await pick('Get English subtitles');
  }
  await settle();
  await t.plays(2);
  await settle();
  const toast = toastText();
  send({ done: {
    before, looking, again, late, focus, toast, subs: subsText(), note: t.note(), menu: await rows(), releasedAt,
    asked: t.requests.filter((r) => r.path.startsWith(base) || r.path === `/api/playback/${media}/tracks`)
      .map((r) => ({ method: r.method, path: r.path, query: r.query, body: r.body })),
    kept: [...t.storage.entries()].filter(([k]) => k.endsWith(':subs')),
  } });
}

main().then(() => process.exit(0), (e) => { send({ done: { error: String(e && e.stack || e) } }); process.exit(1); });
