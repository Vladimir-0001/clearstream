'use strict';
// The taskbar thumbnail's buttons on Windows (back 10 s, play/pause, forward 10 s), driven by the page's own
// MediaSession: the web player already tells the OS what it shows (playbackState is "what the buttons say",
// app.js syncPosition) and which actions it handles. A press runs the page's own handler, the same path as a
// keyboard's media keys or Windows' media overlay, so the taskbar can never disagree with the player.

const STATES = new Set(['none', 'paused', 'playing']);
const ACTIONS = ['play', 'pause', 'seekbackward', 'seekforward'];
const SEEK_SECONDS = 10;

// What the page reported (a JSON string from the preload), cleaned: { state, actions[] }. Anything else is "none".
function parse(raw) {
  let value;
  try { value = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch { value = null; }
  const state = STATES.has(value?.state) ? value.state : 'none';
  const actions = Array.isArray(value?.actions) ? ACTIONS.filter((a) => value.actions.includes(a)) : [];
  return { state, actions };
}

// The buttons for that state; none while nothing plays (the player is closed). Play or Pause follows the state the
// player shows. A button whose action the page doesn't handle is greyed rather than missing, so the row never
// jumps under the mouse.
function buttons(media) {
  const { state, actions } = parse(media);
  if (state === 'none' || !actions.some((a) => a === 'play' || a === 'pause')) return [];
  const has = (a) => actions.includes(a);
  const toggle = state === 'playing'
    ? { id: 'pause', icon: 'pause', tooltip: 'Pause', action: 'pause' }
    : { id: 'play', icon: 'play', tooltip: 'Play', action: 'play' };
  return [
    { id: 'back', icon: 'back', tooltip: `Back ${SEEK_SECONDS} seconds`, action: 'seekbackward' },
    toggle,
    { id: 'forward', icon: 'forward', tooltip: `Forward ${SEEK_SECONDS} seconds`, action: 'seekforward' },
  ].map((b) => ({ ...b, enabled: has(b.action) }));
}

// A key that changes only when the buttons do, so Windows isn't asked to redraw them on every report.
function key(list) {
  return list.map((b) => `${b.id}:${b.enabled ? 1 : 0}`).join(',');
}

// The details a MediaSession handler receives for an action, as a browser would pass them.
function details(action) {
  if (!ACTIONS.includes(action)) return null;
  return action.startsWith('seek') ? { action, seekOffset: SEEK_SECONDS } : { action };
}

module.exports = { ACTIONS, SEEK_SECONDS, parse, buttons, key, details };
