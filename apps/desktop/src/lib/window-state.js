'use strict';
// Remembered window size and position. A saved window that no longer fits any display (a monitor
// was unplugged, the resolution changed) is moved back onto the primary display.

const DEFAULTS = { width: 1280, height: 800 };
const MIN = { width: 640, height: 400 };

function intersects(a, b) {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

// saved: { x, y, width, height, maximized, fullscreen } or anything; displays: [{ workArea }], primary first.
function restore(saved, displays) {
  const primary = displays?.[0]?.workArea ?? { x: 0, y: 0, width: 1920, height: 1080 };
  const s = saved && typeof saved === 'object' ? saved : {};
  const num = (v) => (Number.isFinite(v) ? Math.round(v) : null);
  let width = num(s.width) ?? DEFAULTS.width;
  let height = num(s.height) ?? DEFAULTS.height;
  width = Math.max(MIN.width, Math.min(width, primary.width));
  height = Math.max(MIN.height, Math.min(height, primary.height));
  const out = { width, height, maximized: s.maximized === true, fullscreen: s.fullscreen === true };
  const x = num(s.x), y = num(s.y);
  if (x != null && y != null) {
    // At least 100x60 px of the title bar area must land on some display.
    const grip = { x: x + 20, y, width: Math.min(100, width - 40), height: 60 };
    if ((displays ?? []).some((d) => intersects(grip, d.workArea))) Object.assign(out, { x, y });
  }
  if (out.x == null) {
    out.x = Math.round(primary.x + (primary.width - width) / 2);
    out.y = Math.round(primary.y + (primary.height - height) / 2);
  }
  return out;
}

// What to save: the normal (unmaximized) bounds plus the maximized / fullscreen flags.
function capture(normalBounds, { maximized = false, fullscreen = false } = {}) {
  const { x, y, width, height } = normalBounds;
  return { x, y, width, height, maximized, fullscreen };
}

module.exports = { restore, capture, DEFAULTS, MIN };
