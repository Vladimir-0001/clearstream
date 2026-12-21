// Replay the actual pending and ready replies from test_mkv_playlist_opening.py.
// The harnesses read app/static/app.js and apps/tv-web/www/js/app.js, so the
// same check can run against copies of the installed bundles mounted there.
const assert = require("node:assert/strict");
const { player } = require("./player_harness.js");
const { tv, film } = require("../apps/tv-web/tests/tv_harness.js");
const statuses = JSON.parse(process.argv[2]);

async function check() {
  const counts = [];
  for (const apple of [false, true]) {
    let n = 0;
    const t = player({ apple, playlist: () => {
      const status = statuses[n++] ?? 200;
      return { ok: status === 200, status };
    } });
    await t.open();
    await t.answer();
    await t.advance(1100);
    counts.push([t.requests.length, n, apple ? !!t.video().src : t.clients.length === 1]);
  }

  const t = await tv({ library: [film(1)], playlist: (_, i) => ({ status: statuses[i] ?? 200 }) });
  await t.open(1);
  await t.answer();
  await t.advance(1100);
  counts.push([t.sessions.length, t.asked(/index\.m3u8$/).length, !!t.clients.length]);
  assert.deepEqual(counts, Array(3).fill([1, 2, true]), "web, Apple and TV must each attach after two reads of one session");
}

check().catch(error => { console.error(error); process.exitCode = 1; });
