// Day 21, feels bought, round 2 (clearstream-nas/docs/BRAND.md "Day 21: feels bought, round 2"; user team U21-6, U21-7).
// - Add a person and the sign-in screen show a QR code of the link with its code (CS.qrCode, made on the TV). This file
//   reads the code back with its own small reader (format bits, unmasking, the zigzag, Reed-Solomon syndromes), so it
//   checks the encoder against ISO/IEC 18004, not against itself. (OpenCV's reader decoded versions 1-10 too: the
//   day-21 scratchpad polish21/NOTES.md.)
// - Who's watching? shows names in their display form; Settings speaks plainly ("Video saved on this TV"); a Continue
//   card draws no second title over its caption while its art loads.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

// ---------- an independent QR reader (versions 1-4, any error correction level; enough for a sign-in link)
const BLOCKS = { // [blocks, data codewords per block, error-correction codewords per block] at level M
  1: [1, 16, 10], 2: [1, 28, 16], 3: [1, 44, 26], 4: [2, 32, 18],
};
const EXP = [], LOG = [];
for (let i = 0, x = 1; i < 255; i++) { EXP[i] = x; LOG[x] = i; x = (x << 1) ^ (x & 0x80 ? 0x11d : 0); }
const gmul = (a, b) => (a && b ? EXP[(LOG[a] + LOG[b]) % 255] : 0);
function read(m) {
  const size = m.length, ver = (size - 17) / 4;
  assert.ok(ver >= 1 && ver <= 4, `version ${ver} (the reader covers 1-4)`);
  // Finder patterns at three corners: 7x7 dark ring, light ring, 3x3 dark centre.
  for (const [cx, cy] of [[3, 3], [size - 4, 3], [3, size - 4]]) {
    for (let dy = -3; dy <= 3; dy++) for (let dx = -3; dx <= 3; dx++) {
      const d = Math.max(Math.abs(dx), Math.abs(dy));
      assert.equal(m[cy + dy][cx + dx], d !== 2, `finder at ${cx},${cy}`);
    }
  }
  for (let i = 8; i < size - 8; i++) assert.equal(m[6][i], i % 2 === 0, "timing row");
  // Format: the copy around the top-left finder, then the copy split between the other two; both the same.
  const fbits = (pts) => pts.reduce((v, [x, y], i) => v | ((m[y][x] ? 1 : 0) << i), 0);
  const first = [[8, 0], [8, 1], [8, 2], [8, 3], [8, 4], [8, 5], [8, 7], [8, 8], [7, 8], [5, 8], [4, 8], [3, 8], [2, 8], [1, 8], [0, 8]];
  const second = [...Array(8)].map((_, i) => [size - 1 - i, 8]).concat([...Array(7)].map((_, i) => [8, size - 7 + i]));
  const format = fbits(first);
  assert.equal(fbits(second), format, "both format copies agree");
  assert.equal(m[size - 8][8], true, "the dark module");
  const f = format ^ 0x5412, data5 = f >>> 10;
  let rem = data5;
  for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
  assert.equal(((data5 << 10) | rem) & 0x7fff, f, "format BCH(15,5) is valid");
  assert.equal(data5 >>> 3, 0, "error correction M");
  const mask = data5 & 7;
  // Which modules are data: everything but finders + separators + format, timing, the alignment pattern, dark module.
  const isFn = (x, y) => (x < 9 && y < 9) || (x >= size - 8 && y < 9) || (x < 9 && y >= size - 8) || x === 6 || y === 6 ||
    (ver > 1 && Math.abs(x - (size - 7)) <= 2 && Math.abs(y - (size - 7)) <= 2);
  const MASK = [(x, y) => (x + y) % 2 === 0, (x, y) => y % 2 === 0, (x) => x % 3 === 0, (x, y) => (x + y) % 3 === 0,
    (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0, (x, y) => ((x * y) % 2) + ((x * y) % 3) === 0,
    (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2 === 0, (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2 === 0][mask];
  const bits = [];
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    const up = ((size - 1 - right) >> 1) % 2 === 0 ? true : false;
    for (let k = 0; k < size; k++) for (let j = 0; j < 2; j++) {
      const x = right - j, y = up ? size - 1 - k : k;
      if (!isFn(x, y)) bits.push((m[y][x] !== MASK(x, y)) ? 1 : 0);
    }
  }
  const words = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) words.push(bits.slice(i, i + 8).reduce((v, b) => (v << 1) | b, 0));
  const [nb, nd, ne] = BLOCKS[ver];
  const blocks = [...Array(nb)].map((_, b) => [...Array(nd)].map((__, i) => words[i * nb + b])
    .concat([...Array(ne)].map((__, i) => words[nd * nb + i * nb + b])));
  // Reed-Solomon: a valid block is divisible by the generator, so it is zero at alpha^0 .. alpha^(ne-1).
  for (const block of blocks) {
    for (let s = 0; s < ne; s++) {
      let v = 0;
      for (const c of block) v = gmul(v, EXP[s]) ^ c;
      assert.equal(v, 0, `syndrome ${s}`);
    }
  }
  const data = blocks.flatMap((b) => b.slice(0, nd));
  const stream = data.flatMap((b) => [...Array(8)].map((_, i) => (b >>> (7 - i)) & 1));
  const take = (n) => stream.splice(0, n).reduce((v, b) => (v << 1) | b, 0);
  assert.equal(take(4), 4, "byte mode");
  const len = take(8);
  return Buffer.from([...Array(len)].map(() => take(8))).toString("utf8");
}

test("CS.qrCode: a sign-in link reads back exactly, by an independent reader", () => {
  for (const text of ["https://nas.example.ts.net/#link?code=K7QM42", "http://192.168.1.12:8002/#link?code=ABCDEF", "hi", "Ana é ✓"]) {
    assert.equal(read(CS.qrCode(text)), text);
  }
  assert.equal(CS.qrCode("https://nas.example.ts.net/#link?code=K7QM42").length, 33, "version 4: 33 modules");
  assert.equal(CS.qrCode("x".repeat(300)), null, "too long for version 10: no code, the words stay");
  assert.equal(CS.qrCode("x".repeat(213)).length, 57, "version 10 at its limit");
});

test("CS.personName: the display form of an account name", () => {
  assert.equal(CS.personName("sbx-member"), "Sbx member");
  assert.equal(CS.personName("quill"), "Quill");
  assert.equal(CS.personName("ana_maria.b"), "Ana maria b");
  assert.equal(CS.personName(""), "");
});

const PEOPLE = { people: [{ id: 4, name: "sbx-member", current: true }] };
const START = { device_code: "dc", user_code: "K7Q-4M2", verification_uri: "https://nas.example/#link",
  verification_uri_complete: "https://nas.example/#link?code=K7Q4M2", interval: 3, expires_in: 600 };

test("Add a person: a QR code of the link with its code, beside the address and the code; tiles in display form", async () => {
  const t = await tv({ who: null, answers: { "/api/auth/tv/people": PEOPLE, "/api/auth/device/start": START,
    "/api/auth/device/poll": reply(428, { status: "pending" }) } });
  assert.equal(t.screen(), "whos");
  const tile = t.H.screens.whos.el.querySelector(".person");
  assert.equal(tile.querySelector(".person-name").textContent, "Sbx member", "before: sbx-member");
  assert.equal(tile.getAttribute("aria-label"), "Sbx member");
  await t.key("right");
  await t.key("ok");
  assert.equal(t.screen(), "whosadd");
  const code = t.H.screens.whosadd.el.querySelector(".whos-code");
  const qr = code.querySelector("svg");
  assert.ok(qr && qr.getAttribute("class") === "qr", "before: no QR code; the phone typed the URL");
  assert.ok(code.classList.contains("has-qr"));
  assert.match(code.textContent, /Scan this with their phone’s camera, or open https:\/\/nas\.example\/#link and enter/);
  assert.equal(code.querySelector("b").textContent, "K7Q-4M2");
  // The path draws exactly the dark modules of the code for verification_uri_complete, inside a 4-module quiet zone.
  const m = CS.qrCode(START.verification_uri_complete);
  const dots = qr.querySelector("path").getAttribute("d").match(/M\d+ \d+/g);
  assert.equal(dots.length, m.flat().filter(Boolean).length);
  assert.equal(qr.getAttribute("viewBox"), `0 0 ${m.length + 8} ${m.length + 8}`);
  assert.equal(read(m), "https://nas.example/#link?code=K7Q4M2");
});

test("the sign-in screen offers the QR code too; an older server without the full link keeps the words only", async () => {
  const out = { "/api/auth/session": { authenticated: false }, "/api/auth/device/poll": reply(428, { status: "pending" }) };
  const t = await tv({ answers: { ...out, "/api/auth/device/start": START } });
  await t.advance(100);
  assert.equal(t.screen(), "signin");
  const box = t.H.screens.signin.el.querySelector(".device-code");
  assert.ok(box.querySelector("svg.qr"));
  assert.match(box.textContent, /Or scan this with your phone’s camera, or open https:\/\/nas\.example\/#link and enter/);
  const old = await tv({ answers: { ...out, "/api/auth/device/start": { ...START, verification_uri_complete: undefined } } });
  await old.advance(100);
  const words = old.H.screens.signin.el.querySelector(".device-code");
  assert.equal(words.querySelector("svg.qr"), null);
  assert.match(words.textContent, /Or sign in on your phone: open https:\/\/nas\.example\/#link and enter/);
});

test("U21-6: Settings says \"Video saved on this TV\", the person in words, and the NAS's address under About", async () => {
  const t = await tv({ answers: { "/api/auth/tv/people": PEOPLE } });
  t.H.show("settings", {});
  await t.flush();
  const el = t.H.screens.settings.el;
  const heads = el.querySelectorAll("h2").map((x) => x.textContent);
  assert.ok(heads.includes("Video saved on this TV"), "before: Downloaded video (greedy cache)");
  assert.ok(!heads.some((x) => /greedy/i.test(x)));
  const rows = el.querySelectorAll(".setting").map((x) => x.textContent);
  assert.ok(rows.includes("Signed in as Viewer"), "no address beside the name");
  assert.ok(rows.some((x) => /^Your NAS/.test(x)), "the address is under About");
});

test("U21-7: a Continue card's art placeholder carries no second title over its caption", async () => {
  const point = { media: { id: 1, title: "The Matrix", kind: "video", size: 1, mtime: 1 }, position: 186, duration: 8160,
    played_at: 1_700_000_000 - 3600, display: { title: "The Matrix", kind: "movie" }, saved_from: { screen: "Windows PC", here: true, ago: 3600 } };
  const t = await tv({ library: [film(1, "The Matrix")], answers: { "/api/playback": [point] } });
  await t.flush();
  const card = t.H.screens.home.el.querySelectorAll(".card").find((c) => c.classList.contains("wide"));
  assert.ok(card, "the Continue card");
  assert.equal(card.querySelector(".fallback").textContent, "", "before: \"The Matrix\" under the caption's \"The Matrix\"");
  assert.match(card.querySelector(".caption").textContent, /^The Matrix/);
});
