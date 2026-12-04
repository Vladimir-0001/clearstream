'use strict';
// Round 13, item 5 (docs/UI.md "Round 13: axe on Settings"): axe-core on every card Settings draws for the
// administrator, settings.js's lazy cards (Language & subtitles, Devices, Services) and Connectors included, at a
// laptop's and a phone's size. Serious and critical violations fail; the rest are listed in docs/UI.md. Colour contrast
// is judged with the film grain and the page's glow off (axe can't read a colour through a background image; the
// grain is an overlay that keeps black black). The caretaker card isn't on the default yet (its branch is open).
// axe-core comes from AXE_CORE or a local npm/npx cache; without it the browser test is skipped (no new dependency).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_settings_axe.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');

const npx = path.join(os.homedir(), '.npm/_npx');
const AXE = [process.env.AXE_CORE, ...(fs.existsSync(npx) ? fs.readdirSync(npx).map((d) => path.join(npx, d, 'node_modules/axe-core/axe.min.js')) : [])]
  .find((p) => p && fs.existsSync(p));
const skip = (!chrome() && 'no Chrome or Chromium') || (!AXE && 'no axe-core (set AXE_CORE)');
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const answers = {
  '/api/auth/session': ADMIN,
  '/api/system/status': { qbittorrent: 'ok', qbittorrent_version: 'v5.0.4', index: { items: 1234, running: false, last_run: 1764720000 },
    storage: [{ name: 'Media', used_bytes: 4e11, total_bytes: 1e12, free_bytes: 6e11 }], min_free_bytes: 5e10,
    legal_notice: 'Only download what you have the right to.', version: 'v1' },
  '/api/health': { items: [{ id: 7, title: 'Damaged Film', name: 'Damaged.Film.mkv', issue: 'damaged', played: [] }], checking: null, subtitles: { items: [] } },
  '/api/ready-ahead': { enabled: false },
  '/api/auth/devices': [{ id: 'd1', name: 'Chrome on Linux', current: true, last_seen_at: 1764720000, sessions: 1 }],
  '/api/admin/connectors': { connectors: [{ name: 'opensubtitles', label: 'OpenSubtitles', configured: false, fields: [{ name: 'api_key', label: 'API key', secret: true }] }] },
  '/api/admin/access': { status: 'off' },
};

for (const [name, viewport, mobile] of [['a laptop', { width: 1280, height: 800 }, false], ['a phone', { width: 390, height: 844 }, true]]) {
  test(`axe on Settings on ${name}: no serious or critical violations, every card drawn`, { skip }, async () => {
    const b = await launch({ answers, viewport, mobile });
    try {
      await b.open('#/system');
      await b.waitFor(() => ['Language & subtitles', 'Devices', 'Services', 'Storage', 'Library health', 'Connectors']
        .every((t) => document.querySelector('#system-cards')?.innerText.includes(t)), { what: 'every Settings card' });
      // Once the page's own 0.22 s arrival is over: mid-fade every word is part transparent (axe reads its contrast low).
      await b.waitFor(() => document.getAnimations().every((a) => a.playState !== 'running' || a.effect?.getTiming().iterations === Infinity), { what: 'the page settled' });
      await b.evaluate(fs.readFileSync(AXE, 'utf8'));
      const result = await b.evaluate(async () => {
        document.documentElement.classList.remove('grain');
        document.querySelector('#view-system').style.background = 'var(--bg)';
        const r = await axe.run(document.querySelector('#view-system'));
        return { passes: r.passes.length, bad: r.violations.filter((v) => ['serious', 'critical'].includes(v.impact))
          .map((v) => `${v.id} (${v.impact}): ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(', ')}`) };
      });
      assert.ok(result.passes > 20, `axe ran (${result.passes} rules passed)`);
      assert.deepEqual(result.bad, []);
    } finally {
      await b.close();
    }
  });
}
