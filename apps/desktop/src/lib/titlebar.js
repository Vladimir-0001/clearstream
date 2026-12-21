'use strict';
// The window's title bar on Windows: Clearstream's own app bar is the title bar (owner pick A, docs/ROADMAP.md
// item 2). The window has no grey frame; Windows draws its minimise, maximise and close buttons over the top right
// of the page (Electron's titleBarOverlay), and the stylesheet below makes the web app's bar the part that drags
// the window and keeps its buttons clear of Windows' ones. The web app (app/static) is not changed: this file is
// the desktop app's own, applied only to the configured server's page.
// macOS and Linux keep their native frames: macOS's is already the system's own, and on Linux the desktop
// environment draws it (GNOME, KDE and others differ, and some draw no buttons at all).

// Windows' own caption height (32 px at 100 %), as in the mockup: the buttons sit in the top of the 64 px bar,
// and they stay clear of a title sheet's close button (24 px from the top).
const HEIGHT = 32;
// Transparent, so Home's hero runs under the buttons as it runs under the rest of the bar; the symbols use the
// web app's text colour (--text). Windows draws its own hover fills (red for close).
const COLORS = { color: '#00000000', symbolColor: '#f5f5f7' };

// On by default on Windows. CLEARSTREAM_TITLEBAR=native brings back the system frame (if the integrated bar ever
// misbehaves on someone's Windows); CLEARSTREAM_TITLEBAR=overlay turns it on elsewhere for tests.
function enabled(platform, env = {}) {
  const pick = String(env.CLEARSTREAM_TITLEBAR || '').toLowerCase();
  if (pick === 'native') return false;
  if (pick === 'overlay') return true;
  return platform === 'win32';
}

// Extra BrowserWindow options.
function windowOptions(platform, env) {
  if (!enabled(platform, env)) return {};
  return { titleBarStyle: 'hidden', titleBarOverlay: { ...COLORS, height: HEIGHT } };
}

// The player's "chrome hidden" state, exactly as app/static/styles.css writes it: while a film plays untouched,
// its top bar is invisible and must not drag the window, so a mouse move there still wakes the controls.
// test/titlebar.test.js checks styles.css still has this selector.
const PLAYER_CHROME_HIDDEN = '.player:has(.player-stage:not(.is-active, .is-paused, .is-loading:not(.is-switching), .is-audio, .is-preparing, .is-error), .player-stage.is-dismissed:not(.is-active)):not(:has(:is(.player-head, .player-controls, .player-center, .player-note) :focus-visible))';

const DRAG = '-webkit-app-region: drag; app-region: drag;';
const NO_DRAG = '-webkit-app-region: no-drag; app-region: no-drag;';

// The page's stylesheet. The Window Controls Overlay's CSS variables say where Windows' buttons are; outside the
// overlay (full screen, a film in full screen) they are undefined and the fallbacks make every value 0.
// insertCSS sheets cascade before the page's own, so a property the web app also sets needs !important.
const PAGE_CSS = `
:root { --cs-caption-w: max(0px, calc(100vw - env(titlebar-area-x, 0px) - env(titlebar-area-width, 100vw))); }
/* The app bar is the title bar: its empty parts drag the window, a double-click maximises. */
.appbar { ${DRAG} }
.appbar :is(a, button, input, select, label, form, [popover], [role="listbox"]) { ${NO_DRAG} }
/* Its last button (the account menu) stays left of Windows' buttons. The bar's content is centred within
   --content-max, so only the part of the buttons' width beyond that margin is added. */
.appbar-inner {
  padding-right: max(var(--gutter), calc(var(--cs-caption-w) + 12px - (100vw - min(100vw, var(--content-max))) / 2)) !important;
}
/* Signed out (and while the app starts) there is no bar: a strip as tall as Windows' buttons drags the window. */
body:has(> #appbar[hidden])::after {
  content: ""; position: fixed; inset: 0 0 auto; z-index: 2147483647;
  height: env(titlebar-area-height, 0px); pointer-events: none; ${DRAG}
}
/* Dialogs never drag; the player's top bar does while it is shown (a windowed film can be moved). */
dialog[open] { ${NO_DRAG} }
.player-head { ${DRAG} }
/* Changing the content width also wakes the player's ResizeObserver on overlay changes.
   The fullscreen frame uses the regular web padding even if Windows still reports a caption. */
.player-frame:not(:fullscreen) .player-head:has([aria-haspopup="dialog"]:not([hidden])) {
  padding-right: max(20px, env(safe-area-inset-right, 0px), calc(var(--cs-caption-w) + 12px)) !important;
}
.player-head :is(a, button) { ${NO_DRAG} }
${PLAYER_CHROME_HIDDEN} .player-head { ${NO_DRAG} }
`;

// Windows apps open their menu when Alt is pressed and released alone. Without the system frame the window has no
// menu bar, so this tells main.js when to open the menu instead. Feed it every before-input-event's input; it
// returns true on the Alt release that ends a lone Alt press (not Alt+Left, not a held Alt).
function altTap() {
  let armed = false;
  return (input) => {
    const isAlt = input?.key === 'Alt';
    if (input?.type === 'keyDown') {
      armed = isAlt && !input.isAutoRepeat && !input.control && !input.shift && !input.meta;
      return false;
    }
    if (input?.type === 'keyUp' && isAlt) {
      const tap = armed;
      armed = false;
      return tap;
    }
    return false;
  };
}

module.exports = { HEIGHT, COLORS, PAGE_CSS, PLAYER_CHROME_HIDDEN, enabled, windowOptions, altTap };
