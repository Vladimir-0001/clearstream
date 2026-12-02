// Day 23, hls.js's retries on the TV (clearstream-nas/docs/STREAMING.md "Day 23: Chrome plays through a NAS drop").
// The config the app hands hls.js, through hls.js 1.6.13's own rules (vendor/hls.light.min.js): its merge (a legacy
// `fragLoadingMaxRetry` only counts when no `fragLoadPolicy` is given, and keeps the default 1, 2, 4, 8, 8, 8 s), its
// retry decision (Et: no answer, HTTP 0, only while navigator.onLine is false; a 4xx never; else the policy's
// `shouldRetry` decides) and its delay (getRetryDelay: retryDelayMs × 2^n, or flat with `backoff: "linear"`, capped).
// 1. A fragment that gets no answer, the TV online: tried at most 2 s apart, ~27 s in all (before: not retried, so
//    skipped as a gap on a growing playlist; on an ended one up to 8 s apart, a NAS back unasked 8 s).
// 2. The playlist's reload: the same for no answer; an answered error keeps hls.js's own 2 tries.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const HLS_FRAG_POLICY = { // hls.js 1.6.13 fragLoadPolicy.default
  maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 120000,
  timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
  errorRetry: { maxNumRetry: 6, retryDelayMs: 1000, maxRetryDelayMs: 8000 },
};
const HLS_PLAYLIST_POLICY = { // hls.js 1.6.13 playlistLoadPolicy.default
  maxTimeToFirstByteMs: 10000, maxLoadTimeMs: 20000,
  timeoutRetry: { maxNumRetry: 2, retryDelayMs: 0, maxRetryDelayMs: 0 },
  errorRetry: { maxNumRetry: 2, retryDelayMs: 1000, maxRetryDelayMs: 8000 },
};
// hls.js 1.6.13's mergeConfig for one policy.
function merged(user, name, legacy) {
  if (user[name]) return user[name].default;
  const p = JSON.parse(JSON.stringify(name === "fragLoadPolicy" ? HLS_FRAG_POLICY : HLS_PLAYLIST_POLICY));
  if (user[legacy + "MaxRetry"] !== undefined) p.errorRetry.maxNumRetry = p.timeoutRetry.maxNumRetry = user[legacy + "MaxRetry"];
  if (user[legacy + "RetryDelay"] !== undefined) p.errorRetry.retryDelayMs = p.timeoutRetry.retryDelayMs = user[legacy + "RetryDelay"];
  if (user[legacy + "MaxRetryTimeout"] !== undefined) p.errorRetry.maxRetryDelayMs = p.timeoutRetry.maxRetryDelayMs = user[legacy + "MaxRetryTimeout"];
  return p;
}
const retries = (r, n, code, online = true) => { // Et
  const would = n < r.maxNumRetry && ((code === 0 && !online) || (!!code && (code < 400 || code > 499)));
  return r.shouldRetry ? r.shouldRetry(r, n, false, { code, text: "" }, would) : would;
};
const tries = (r, code) => { let n = 0; while (retries(r, n, code)) n += 1; return n; };
const delays = (r, count) => Array.from({ length: count }, (_, n) => Math.min((r.backoff === "linear" ? 1 : 2 ** n) * r.retryDelayMs, r.maxRetryDelayMs));

async function opened() {
  const t = await tv({ library: [film(1)] });
  t.Hls.DefaultConfig.fragLoadPolicy = { default: HLS_FRAG_POLICY }; // as the real hls.js has them
  t.Hls.DefaultConfig.playlistLoadPolicy = { default: HLS_PLAYLIST_POLICY };
  await t.open(1);
  await t.answer();
  return t.client().config;
}

test("a fragment with no answer, the TV online: retried at most 2 s apart, ~27 s in all (before: not retried at all)", async () => {
  const config = await opened();
  const frag = merged(config, "fragLoadPolicy", "fragLoading");
  const n = tries(frag.errorRetry, 0), gaps = delays(frag.errorRetry, n);
  assert.equal(n, 14, `14 tries (${n})`);
  assert.ok(Math.max(...gaps) <= 2000, `at most 2 s apart (${gaps})`);
  const total = gaps.reduce((a, b) => a + b, 0);
  assert.ok(total >= 25000 && total <= 31000, `about as long in all as before (${total} ms)`);
  assert.equal(tries(frag.errorRetry, 404), 0, "a 404: none, as before");
  assert.equal(frag.timeoutRetry.maxNumRetry, 6, "timeouts as before");
});

test("the playlist's reload with no answer: retried as the fragments; an answered error keeps hls.js's own 2 tries", async () => {
  const config = await opened();
  const list = merged(config, "playlistLoadPolicy", "levelLoading").errorRetry;
  const n = tries(list, 0);
  assert.equal(n, 14, `no answer: 14 tries (${n})`);
  assert.ok(Math.max(...delays(list, n)) <= 2000);
  assert.equal(tries(list, 503), 2, "a 503: 2 tries, as before");
  assert.deepEqual(delays(list, 2), [1000, 2000], "with the same delays");
  assert.equal(tries(list, 404), 0);
});
