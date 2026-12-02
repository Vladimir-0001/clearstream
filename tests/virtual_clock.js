// A per-test limit for the virtual clocks of the Play harnesses (not a test file itself; docs/SANDBOX.md "Test
// helpers"). Those harnesses answer app.js's setTimeout by moving their clock on and running the callback on a
// microtask, so a wait in pressPlay that never ends never yields to the event loop: node's test runner, its
// `timeout` option included, never runs again and the whole file hangs at 100% CPU. With the limit, the clock stops
// once it has run `seconds` past its first timer (or run `timers` timers, for a loop of 0 ms waits), and the test
// fails with that message instead.
//
//   const { clockLimit } = require('./virtual_clock.js');
//   const later = clockLimit();            // one per virtual clock (per setup); clockLimit(7200) for a longer one
//   setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
'use strict';

// An hour of virtual time: the longest harness test on 2026-11-21 ran 347 s (press_play's "at most two copies").
const DEFAULT_SECONDS = 3600;
const DEFAULT_TIMERS = 100000; // that test used about 300

function clockLimit(seconds = DEFAULT_SECONDS, { timers = DEFAULT_TIMERS } = {}) {
  let start = null, count = 0, tripped = false;
  // `fn`: the timer's callback; `now`: the harness's clock after this timer's delay.
  return function later(fn, now) {
    if (tripped) return; // stopped: nothing on this clock runs again
    start ??= now;
    count += 1;
    const over = now - start > seconds * 1000 ? `virtual clock passed ${seconds} s`
      : count > timers ? `virtual clock ran ${timers} timers` : null;
    if (!over) {
      Promise.resolve().then(fn);
      return;
    }
    tripped = true;
    const what = fn?.name ? ` (the last timer was ${fn.name})` : '';
    const error = new Error(`${over} without the test finishing: a wait never ended${what}. ` +
      'If the test really needs longer, give its harness clockLimit(seconds).');
    // Thrown from a real macrotask, outside app.js's own try/catch: node's test runner fails the running test with
    // it and goes on to the next one (the stopped chain leaves that test's promise pending, which is fine).
    setImmediate(() => { throw error; });
  };
}

module.exports = { clockLimit, DEFAULT_SECONDS, DEFAULT_TIMERS };
