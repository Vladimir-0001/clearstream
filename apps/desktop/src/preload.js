'use strict';
// Runs before every page in the window. On the server's page it makes the web app treat the
// window as the installed app (greedy cache on) and reports playback for the display-awake lock.
// On the app's own connect page it exposes the few calls that page needs. Sandboxed: only
// Electron's renderer modules are available here, so the decisions live in the main process.
const { contextBridge, ipcRenderer } = require('electron');

if (location.protocol === 'file:') {
  contextBridge.exposeInMainWorld('clearstreamConnect', {
    test: (address) => ipcRenderer.invoke('connect:test', address),
    save: (origin) => ipcRenderer.invoke('connect:save', origin),
    retry: () => ipcRenderer.invoke('connect:retry'),
    info: () => ipcRenderer.invoke('connect:info'),
  });
} else {
  serverPage();
}

function serverPage() {
  // The web app treats a page in display-mode "standalone" as the installed app (inAppShell() in
  // app/static/app.js), which turns the greedy cache's "auto" setting on. Chromium reports
  // "browser" inside Electron, so the query is answered here, in the page's own world.
  let standaloneDetected = false;
  try {
    contextBridge.executeInMainWorld({
      func: () => {
        const original = window.matchMedia.bind(window);
        window.matchMedia = function matchMedia(query) {
          const list = original(query);
          if (/display-mode\s*:\s*standalone/i.test(String(query))) Object.defineProperty(list, 'matches', { value: true });
          return list;
        };
      },
    });
    standaloneDetected = true;
  } catch { /* older Electron: the main process falls back to setting the mode to "on" */ }

  const keys = ['clearstream.cache.mode', 'clearstream.cache.budgetGb', 'clearstream.desktop.defaults'];
  const snapshot = {};
  try { for (const k of keys) snapshot[k] = localStorage.getItem(k); } catch { /* storage blocked */ }
  const info = ipcRenderer.sendSync('desktop:page-info', { storage: snapshot, standaloneDetected });
  if (!info?.server) return;
  try { for (const [k, v] of Object.entries(info.changes || {})) localStorage.setItem(k, v); } catch { /* storage blocked */ }

  contextBridge.exposeInMainWorld('clearstreamDesktop', { app: 'desktop', version: info.version, platform: info.platform });

  // Playback: keep the display awake while any video plays.
  let last = null;
  let sendMedia = () => {}; // the taskbar buttons' state, below
  const report = () => {
    const playing = [...document.querySelectorAll('video')].some((v) => !v.paused && !v.ended);
    if (playing !== last) ipcRenderer.send('desktop:playing', (last = playing));
    sendMedia();
  };
  for (const ev of ['playing', 'pause', 'ended', 'emptied', 'abort', 'error']) document.addEventListener(ev, report, true);
  window.addEventListener('pagehide', () => ipcRenderer.send('desktop:playing', false));

  // Taskbar buttons (Windows): the player's MediaSession says what it shows and which actions it handles. Its
  // setActionHandler and playbackState are watched in the page's own world (the page sets them there), reported
  // here by a DOM event, and a taskbar press comes back the same way and runs the page's own handler.
  try {
    contextBridge.executeInMainWorld({
      func: () => {
        const session = navigator.mediaSession;
        if (!session) return;
        const proto = Object.getPrototypeOf(session);
        const stateProp = Object.getOwnPropertyDescriptor(proto, 'playbackState');
        const setHandler = proto.setActionHandler;
        const handlers = new Map();
        let last = '';
        const report = () => {
          const value = JSON.stringify({ state: stateProp.get.call(session), actions: [...handlers.keys()] });
          if (value !== last) window.dispatchEvent(new CustomEvent('clearstream-desktop-media', { detail: (last = value) }));
        };
        proto.setActionHandler = function setActionHandler(action, handler) {
          setHandler.call(this, action, handler); // throws for actions this browser doesn't know, as before
          if (this === session) { if (typeof handler === 'function') handlers.set(action, handler); else handlers.delete(action); report(); }
        };
        Object.defineProperty(proto, 'playbackState', {
          configurable: true, enumerable: stateProp.enumerable, get: stateProp.get,
          set(value) { stateProp.set.call(this, value); if (this === session) report(); },
        });
        window.addEventListener('clearstream-desktop-media-action', (e) => {
          let details = null;
          try { details = JSON.parse(String(e.detail)); } catch { /* not ours */ }
          const handler = details && handlers.get(details.action);
          if (handler) try { handler(details); } catch { /* the page's own handler failed; nothing to add */ }
        });
      },
    });
    // Only while a video is in the page: closing the player doesn't always clear the MediaSession (app.js's
    // dialog close handler drops the player's token before destroy(), whose clean-up checks that token).
    let pageMedia = null, sent = '';
    sendMedia = () => {
      const value = pageMedia && document.querySelector('video') ? pageMedia : '{"state":"none","actions":[]}';
      if (value !== sent) ipcRenderer.send('desktop:media', (sent = value));
    };
    window.addEventListener('clearstream-desktop-media', (e) => { pageMedia = String(e.detail); sendMedia(); });
    document.addEventListener('close', () => setTimeout(sendMedia, 0), true); // after the page's own close handler
    ipcRenderer.on('desktop:media-action', (_e, details) => {
      window.dispatchEvent(new CustomEvent('clearstream-desktop-media-action', { detail: JSON.stringify(details) }));
    });
  } catch { /* older Electron: no taskbar buttons */ }

  // Mouse back / forward buttons (Windows delivers these as app commands to the main process).
  if (process.platform !== 'win32') {
    window.addEventListener('mouseup', (e) => {
      if (e.button === 3) ipcRenderer.send('desktop:navigate', 'back');
      if (e.button === 4) ipcRenderer.send('desktop:navigate', 'forward');
    });
  }
}
