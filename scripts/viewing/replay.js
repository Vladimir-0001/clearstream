'use strict';
// Shared by the isolated extension world and the offline Node fixture. No I/O.
(() => {
  const limit = 512, deadline = 2400; // quarter-second ticks
  const starts = ['play', 'resume', 'next', 'retry'];
  const actions = new Set([...starts, 'search', 'open', 'down', 'lost', 'cancelPointer',
    'response', 'wait', 'error', 'close', 'frame', 'stall', 'seek', 'recover', 'interrupted', 'cue', 'stop']);

  function validate(rows) {
    let last = 0;
    if (!Array.isArray(rows) || !rows.length || rows.length > limit) throw Error('Invalid sample');
    for (const [index, row] of rows.entries()) {
      if (!Array.isArray(row) || row.length !== 2 || !Number.isInteger(row[0]) ||
          row[0] < last || row[0] > deadline || !actions.has(row[1]) ||
          (row[1] === 'stop') !== (index === rows.length - 1)) throw Error('Invalid sample');
      last = row[0];
    }
  }

  function timing(ticks) {
    ticks.sort((a, b) => a - b);
    const n = ticks.length;
    return { n, medianSeconds: n ? (ticks[(n - 1) >> 1] + ticks[n >> 1]) / 8 : null,
      rangeSeconds: n ? [ticks[0] / 4, ticks[n - 1] / 4] : null };
  }

  // One foreground attempt. A replacement ends observation of the old attempt.
  function observe(rows) {
    const counts = {}, jobs = [], byAction = Object.fromEntries(starts.map(k => [k, []]));
    const outcomes = { advancing: 0, closedBeforeFrame: 0, replaced: 0, censored: 0 };
    const gaps = { stall: [], seek: [] }, searchOpen = [], openPlay = [], journey = [];
    let pending, search, opened, gap, playing = false, down = false;
    let noResponse = 0, unknownGaps = 0, repeated = 0, pointerCensored = 0;
    function finish(t, outcome) {
      if (!pending) return;
      outcomes[outcome]++;
      if (!pending.response && outcome !== 'advancing') noResponse++;
      if (outcome === 'advancing') {
        byAction[pending.kind].push(t - pending.at);
        if (pending.search != null) journey.push(t - pending.search);
      }
      jobs.push([pending.at, t]);
      pending = null;
    }
    for (const [t, event] of rows) {
      counts[event] = (counts[event] || 0) + 1;
      if (event === 'down') down = true;
      if (event === 'cancelPointer' || event === 'lost') down = false;
      if (event === 'search') { search = t; opened = null; }
      if (event === 'open') {
        finish(t, 'replaced');
        playing = false;
        if (search != null) searchOpen.push(t - search);
        opened = { at: t, search };
        search = null;
      }
      if (starts.includes(event)) {
        if (pending) repeated++;
        finish(t, 'replaced');
        down = playing = false;
        if (opened) openPlay.push(t - opened.at);
        pending = { kind: event, at: t, search: opened?.search };
        opened = search = null;
      }
      if (pending && ['response', 'wait', 'error'].includes(event)) pending.response = true;
      if (event === 'frame' && pending) { finish(t, 'advancing'); playing = true; }
      if (event === 'recover' && gap) { gaps[gap.kind].push(t - gap.at); gap = null; }
      if (event === 'close' || event === 'stop') {
        finish(t, event === 'close' ? 'closedBeforeFrame' : 'censored');
        playing = false;
        opened = search = null;
        if (event === 'stop' && down) pointerCensored++;
      }
      if (gap && (!playing || event === 'interrupted' || event === 'seek' || event === 'stall')) { unknownGaps++; gap = null; }
      if (playing && (event === 'seek' || event === 'stall')) gap = { at: t, kind: event };
    }
    const samples = Object.values(byAction).flat();
    const observed = {
      seconds: rows.at(-1)[0] / 4, counts, outcomes, clicks: jobs.length, noResponse,
      repeatedWhilePending: repeated, pointerCensored, unrecovered: unknownGaps,
      frameCoverage: [samples.length, jobs.length], clickToFrame: timing(samples),
      byAction: Object.fromEntries(starts.map(k => [k, timing(byAction[k])])),
      searchToOpen: timing(searchOpen), openToClick: timing(openPlay), searchToFrame: timing(journey),
      stallRecovery: timing(gaps.stall), seekRecovery: timing(gaps.seek),
      subtitleSync: 'unknown', cacheState: 'unknown',
      uncertainty: 'One short, selected sample. Missing frames may skew timings. Repeats add no evidence.',
    };
    return { observed, jobs };
  }

  // Loss system fixture. An attempt occupies one of four workers for its observed
  // window (even a censored one). Idle workers stay warm for 15 virtual seconds.
  // The fixture never predicts playback latency or assumes a repeated title.
  function simulate(jobs, span, copies, mode) {
    const workers = Array(4).fill(-Infinity);
    let overflow = 0, warm = 0, cold = 0, peak = 0;
    function arrive(t, duration) {
      const free = workers.filter(end => end <= t);
      if (!free.length) { overflow++; return; }
      const end = Math.max(...free);
      if (t - end <= 60) warm++;
      else cold++;
      workers[workers.indexOf(end)] = t + Math.max(1, duration);
      peak = Math.max(peak, 5 - free.length);
    }
    const cycle = Math.max(span, 1);
    let horizon = cycle;
    if (mode === 'burst') {
      for (const [a, b] of jobs) for (let i = 0; i < copies; i++) arrive(a, b - a);
    } else {
      const step = mode === 'daily' ? 345600 : cycle;
      const speed = mode === 'compressed' ? 10 : 1;
      for (let i = 0; i < copies; i++) {
        for (const [a, b] of jobs) arrive((i * step + a) / speed, b - a);
      }
      horizon = ((copies - 1) * step + cycle) / speed;
    }
    return { mode, copies, arrivalWindowSeconds: horizon / 4, offered: copies * jobs.length,
      peak, overflow, warm, cold };
  }

  function report(rows) {
    validate(rows);
    const { observed, jobs } = observe(rows);
    const run = (n, mode) => simulate(jobs, rows.at(-1)[0], n, mode);
    return { observed, projected: {
      model: 'Four simulated workers, 15 s idle warmth. Counts only. No speed or capacity inference.',
      runs: [run(1, 'paced'), run(10, 'paced'), run(100, 'paced'),
        run(10, 'compressed'), run(100, 'compressed'), run(10, 'burst'), run(100, 'burst'), run(30, 'daily')],
    } };
  }
  const api = Object.freeze({ report, limit, deadline, starts, allowed: event => actions.has(event) });
  if (typeof module !== 'undefined') module.exports = api;
  else globalThis.viewingReplay = api;
})();
