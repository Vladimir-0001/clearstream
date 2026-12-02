'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const d = require('../src/lib/deep-link');

test('views', () => {
  assert.deepEqual(d.parse('clearstream://library'), { type: 'view', hash: '#/library' });
  assert.deepEqual(d.parse('clearstream://Watchlist/'), { type: 'view', hash: '#/watchlist' });
  assert.deepEqual(d.parse('clearstream:downloads'), { type: 'view', hash: '#/downloads' });
  assert.deepEqual(d.parse('clearstream://'), { type: 'view', hash: '#/home' });
});
test('search only on Movies and TV Shows', () => {
  assert.deepEqual(d.parse('clearstream://movies?q=the%20thing'), { type: 'view', hash: '#/movies?q=the%20thing' });
  assert.deepEqual(d.parse('clearstream://library?q=x'), { type: 'view', hash: '#/library' });
});
test('connect needs a server', () => {
  assert.deepEqual(d.parse('clearstream://connect?server=https://nas.ts.net'), { type: 'connect', server: 'https://nas.ts.net' });
  assert.equal(d.parse('clearstream://connect'), null);
});
test('unknown views and other schemes are ignored', () => {
  assert.equal(d.parse('clearstream://evil'), null);
  assert.equal(d.parse('https://library'), null);
  assert.equal(d.parse('not a link'), null);
});
test('finds the link among a second instance\'s arguments', () => {
  assert.equal(d.fromArgv(['/opt/Clearstream/clearstream', '--no-sandbox', 'clearstream://library']), 'clearstream://library');
  assert.equal(d.fromArgv(['/opt/Clearstream/clearstream']), null);
});
