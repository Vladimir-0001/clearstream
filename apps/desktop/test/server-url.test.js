'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const s = require('../src/lib/server-url');

test('a bare host tries HTTPS first, then HTTP', () => {
  assert.deepEqual(s.candidates('nas.tail1234.ts.net'), ['https://nas.tail1234.ts.net', 'http://nas.tail1234.ts.net']);
  assert.deepEqual(s.candidates(' 192.168.1.13:8000 '), ['https://192.168.1.13:8000', 'http://192.168.1.13:8000']);
});
test('a full URL is kept to its origin; paths and hashes are dropped', () => {
  assert.deepEqual(s.candidates('https://nas.example.ts.net/#/library?x=1'), ['https://nas.example.ts.net']);
  assert.equal(s.normalize('HTTP://NAS.local:8000/'), 'http://nas.local:8000');
});
test('rejects empty text, other schemes and credentials in the address', () => {
  assert.deepEqual(s.candidates(''), []);
  assert.deepEqual(s.candidates('file:///etc/passwd'), []);
  assert.equal(s.normalize('javascript:alert(1)'), null);
  assert.equal(s.normalize('https://user:pw@nas.example'), null);
  assert.equal(s.normalize('ftp://nas.example'), null);
});
test('same origin compares scheme, host and port', () => {
  assert.equal(s.sameOrigin('https://nas.ts.net/api/x', 'https://nas.ts.net'), true);
  assert.equal(s.sameOrigin('http://nas.ts.net/', 'https://nas.ts.net'), false);
  assert.equal(s.sameOrigin('https://nas.ts.net:444/', 'https://nas.ts.net'), false);
  assert.equal(s.sameOrigin('https://nas.ts.net.evil.com/', 'https://nas.ts.net'), false);
  assert.equal(s.sameOrigin('not a url', 'https://nas.ts.net'), false);
});
test('only a JSON answer with an authenticated flag counts as Clearstream', () => {
  assert.equal(s.looksLikeClearstream(200, { authenticated: false, setup_required: false }), true);
  assert.equal(s.looksLikeClearstream(200, { status: 'ok' }), false);
  assert.equal(s.looksLikeClearstream(404, { authenticated: false }), false);
  assert.equal(s.looksLikeClearstream(200, null), false);
});
