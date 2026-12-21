'use strict';
// The server address typed on first run: "nas.tail1234.ts.net", "192.168.1.13:8000" or a full URL.
// Returns the addresses to try, in order. Without a scheme HTTPS comes first (Tailscale Serve),
// then plain HTTP (a LAN address or a bare port). Paths, queries and hashes are dropped: the web
// app lives at the server's root.

function candidates(input) {
  const raw = String(input ?? '').trim();
  if (!raw) return [];
  const hasScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(raw);
  const tries = hasScheme ? [raw] : [`https://${raw}`, `http://${raw}`];
  const out = [];
  for (const t of tries) {
    let u;
    try { u = new URL(t); } catch { continue; }
    if (u.protocol !== 'https:' && u.protocol !== 'http:') continue;
    if (!u.hostname || u.username || u.password) continue;
    const origin = u.origin;
    if (!out.includes(origin)) out.push(origin);
  }
  return out;
}

// One address, or null when the text cannot be a Clearstream server address.
function normalize(input) {
  return candidates(input)[0] ?? null;
}

// True when `url` belongs to the server at `origin` (same scheme, host and port).
function sameOrigin(url, origin) {
  try { return new URL(url).origin === new URL(origin).origin; } catch { return false; }
}

// A server's /api/auth/session answers JSON with an "authenticated" flag; anything else is not Clearstream.
function looksLikeClearstream(status, body) {
  return status === 200 && body != null && typeof body === 'object' && typeof body.authenticated === 'boolean';
}

module.exports = { candidates, normalize, sameOrigin, looksLikeClearstream };
