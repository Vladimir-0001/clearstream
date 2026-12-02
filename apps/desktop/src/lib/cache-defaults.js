'use strict';
// Greedy cache defaults for the desktop app. The web player (app/static/app.js, "Greedy cache")
// reads these localStorage keys; the app sets them once per server, before the page's scripts
// run, and never again, so a choice made later under Settings → Player sticks.

const KEYS = {
  mode: 'clearstream.cache.mode',
  budget: 'clearstream.cache.budgetGb',
  applied: 'clearstream.desktop.defaults', // set by this app once its defaults are in place
};
const BUDGET_OPTIONS = [1, 2, 4, 8, 16, 32]; // what Settings → Player offers
const DEFAULTS_VERSION = '1';

// The largest Settings option that uses at most a third of the free disk: 16 GB from 48 GB free,
// 32 GB from 96 GB free. A budget is a ceiling, not a reservation; the web player evicts the least
// recently watched films first and stops storing if the disk itself refuses a write.
function budgetFor(freeBytes) {
  const gb = (Number(freeBytes) || 0) / 1024 ** 3;
  let pick = BUDGET_OPTIONS[0];
  for (const o of BUDGET_OPTIONS) if (o <= gb / 3) pick = o;
  return pick;
}

// storage: { getItem, setItem }. standaloneDetected: the page will see the app as installed
// (display-mode: standalone), so "auto" already means on and the mode is left alone.
function apply(storage, { freeBytes, standaloneDetected }) {
  const changed = {};
  if (storage.getItem(KEYS.applied)) return changed;
  if (!standaloneDetected && storage.getItem(KEYS.mode) == null) changed[KEYS.mode] = 'on';
  if (storage.getItem(KEYS.budget) == null) changed[KEYS.budget] = String(budgetFor(freeBytes));
  changed[KEYS.applied] = DEFAULTS_VERSION;
  for (const [k, v] of Object.entries(changed)) storage.setItem(k, v);
  return changed;
}

module.exports = { KEYS, BUDGET_OPTIONS, budgetFor, apply };
