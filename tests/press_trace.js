'use strict';
// Day 48: a trace of one press on Home, kept so a red tap test explains itself (docs/HOME-PRESS.md "Day 48").
// Run it in the page with b.evaluate(TRACE) before the press; read it back with b.evaluate(READ) in the test's finally.
// It records every pointer/mouse/key/click event (capture, and whether it reached the end of bubbling), each change to
// the New episodes row, every fetch, every dialog opened, and the page's errors. Media ids and element names only.
const TRACE = () => {
  if (window.__pressTrace) return true;
  const t0 = performance.now(), log = window.__pressTrace = [];
  const at = () => Math.round(performance.now() - t0);
  const desc = (el) => (el && el.nodeType === 1
    ? `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).join('.') : ''}`
    : String(el));
  for (const type of ['pointerdown', 'pointerup', 'pointercancel', 'mousedown', 'mouseup', 'keydown', 'keyup', 'click']) {
    document.addEventListener(type, (e) => {
      const card = e.target.closest?.('.card');
      log.push({ t: at(), ev: type, target: desc(e.target), card: card?.dataset.base ?? null, connected: e.target.isConnected });
    }, true);
    document.addEventListener(type, (e) => log.push({ t: at(), ev: `${type}:bubbled`, prevented: e.defaultPrevented }), false);
  }
  new MutationObserver((ms) => {
    for (const m of ms) if (m.target.closest?.('#new-shelf')) log.push({ t: at(), ev: 'row-redrawn', target: desc(m.target), added: m.addedNodes.length, removed: m.removedNodes.length });
  }).observe(document.body, { childList: true, subtree: true });
  const fetch0 = window.fetch;
  window.fetch = function (input, ...rest) {
    const url = String(typeof input === 'string' ? input : input.url).replace(location.origin, '');
    log.push({ t: at(), ev: 'fetch', url });
    return fetch0.call(this, input, ...rest).then((r) => (log.push({ t: at(), ev: 'fetched', url, status: r.status }), r),
      (e) => { log.push({ t: at(), ev: 'fetch-failed', url }); throw e; });
  };
  const open = HTMLDialogElement.prototype.showModal;
  HTMLDialogElement.prototype.showModal = function (...a) { log.push({ t: at(), ev: 'dialog', id: this.id }); return open.apply(this, a); };
  addEventListener('error', (e) => log.push({ t: at(), ev: 'error', msg: String(e.message) }));
  addEventListener('unhandledrejection', (e) => log.push({ t: at(), ev: 'rejection', msg: String(e.reason) }));
  window.__traceMark = (what) => log.push({ t: at(), ev: 'mark', what });
  return true;
};
const READ = () => window.__pressTrace ?? null;
// The trace as lines a failing test prints (one event per line).
const lines = (trace) => (trace ? trace.map((e) => JSON.stringify(e)).join('\n') : '(no trace: the page never ran it)');

module.exports = { TRACE, READ, lines };
