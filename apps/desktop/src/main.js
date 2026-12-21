'use strict';
// Clearstream for Windows, macOS and Linux. The window shows the server's own web app, so every
// feature stays in step with the web; the app adds what a browser tab cannot: the greedy cache on
// by default with a large budget, media keys and the OS's Now Playing (through the page's
// MediaSession), real fullscreen, a display kept awake during playback, one instance, a
// remembered window, clearstream:// links and Open at login. On Windows (day 21): Clearstream's own bar is the
// title bar, the taskbar thumbnail has play/pause and ±10 s, and the app offers new versions. See README.md.
const { app, BrowserWindow, Menu, dialog, ipcMain, nativeImage, net, powerSaveBlocker, screen, session, shell } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const serverUrl = require('./lib/server-url');
const windowState = require('./lib/window-state');
const deepLink = require('./lib/deep-link');
const autostart = require('./lib/autostart');
const cacheDefaults = require('./lib/cache-defaults');
const { JsonStore } = require('./lib/store');
const { PlaybackTracker } = require('./lib/playback');
const titlebar = require('./lib/titlebar');
const thumbar = require('./lib/thumbar');
const update = require('./lib/update');

// Keep the installed profile and native app identity. Use the display name for windows and menus.
app.setName('Clearstream');
if (process.platform === 'win32') app.setAppUserModelId('app.clearstream.desktop');
// Tests and side-by-side profiles: CLEARSTREAM_USER_DATA points the app at another folder.
if (process.env.CLEARSTREAM_USER_DATA) app.setPath('userData', path.resolve(process.env.CLEARSTREAM_USER_DATA));

const SHELL_PAGE = path.join(__dirname, 'shell', 'connect.html');
const SHELL_URL = require('node:url').pathToFileURL(SHELL_PAGE).href;
const startHidden = process.argv.includes('--hidden');

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  // Register clearstream:// (in development the script path has to be passed along).
  if (process.defaultApp && process.argv.length >= 2) app.setAsDefaultProtocolClient('clearstream', process.execPath, [path.resolve(process.argv[1])]);
  else app.setAsDefaultProtocolClient('clearstream');
  app.on('second-instance', (_e, argv) => {
    showWindow();
    const link = deepLink.fromArgv(argv);
    if (link) openDeepLink(link);
  });
  app.on('open-url', (e, link) => { // macOS
    e.preventDefault();
    if (app.isReady()) openDeepLink(link); else pendingLink = link;
  });
  app.whenReady().then(start);
}

let config, win, pendingLink = deepLink.fromArgv(process.argv);
let blockerId = null;
const tracker = new PlaybackTracker((playing) => {
  if (playing && blockerId == null) blockerId = powerSaveBlocker.start('prevent-display-sleep');
  if (!playing && blockerId != null) { powerSaveBlocker.stop(blockerId); blockerId = null; }
});
const overlayTitleBar = titlebar.enabled(process.platform, process.env);

function server() { return config.get('server') || null; }

function start() {
  app.setAboutPanelOptions({ applicationName: 'Static', applicationVersion: app.getVersion() });
  config = new JsonStore(path.join(app.getPath('userData'), 'clearstream-desktop.json'));
  if (process.env.CLEARSTREAM_SERVER && !server()) {
    const origin = serverUrl.normalize(process.env.CLEARSTREAM_SERVER);
    if (origin) config.set('server', origin);
  }
  installSessionPolicy(session.defaultSession);
  buildMenu();
  createWindow();
  if (server()) loadServer(pendingLink ? deepLink.parse(pendingLink)?.hash : undefined);
  else showShell('connect');
  if (pendingLink && deepLink.parse(pendingLink)?.type === 'connect') openDeepLink(pendingLink);
  pendingLink = null;
  scheduleUpdateChecks();
}

// ----- Window
function createWindow() {
  const saved = windowState.restore(config.get('window'), [screen.getPrimaryDisplay(), ...screen.getAllDisplays()]);
  win = new BrowserWindow({
    x: saved.x, y: saved.y, width: saved.width, height: saved.height,
    minWidth: windowState.MIN.width, minHeight: windowState.MIN.height,
    title: 'Static',
    backgroundColor: '#0b0b0f',
    show: false,
    autoHideMenuBar: true,
    // Windows: the packaged exe carries the icon (build/icon.ico); the file also covers `npm start`.
    icon: { linux: path.join(__dirname, '..', 'build', 'icon.png'), win32: path.join(__dirname, '..', 'build', 'icon.ico') }[process.platform],
    ...titlebar.windowOptions(process.platform, process.env),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      spellcheck: false,
      // The greedy feed keeps downloading while the window is minimised or behind others.
      backgroundThrottling: false,
    },
  });
  if (saved.maximized) win.maximize();
  if (saved.fullscreen) win.setFullScreen(true);
  win.once('ready-to-show', () => { if (!startHidden) win.show(); });

  let saveTimer = null;
  const saveState = () => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      if (win.isDestroyed()) return;
      config.set('window', windowState.capture(win.getNormalBounds(), { maximized: win.isMaximized(), fullscreen: win.isFullScreen() }));
    }, 400);
  };
  for (const ev of ['resize', 'move', 'maximize', 'unmaximize', 'enter-full-screen', 'leave-full-screen']) win.on(ev, saveState);
  let htmlFullscreen = false;
  win.on('close', () => {
    clearTimeout(saveTimer);
    // Page fullscreen (a film) is not remembered as a window state.
    config.set('window', windowState.capture(win.getNormalBounds(), { maximized: win.isMaximized(), fullscreen: win.isFullScreen() && !htmlFullscreen }));
  });
  win.webContents.on('enter-html-full-screen', () => { htmlFullscreen = true; });
  win.webContents.on('leave-html-full-screen', () => { htmlFullscreen = false; });
  win.on('closed', () => { win = null; });

  const wc = win.webContents;
  const id = wc.id;
  wc.on('render-process-gone', () => { tracker.forget(id); setThumbar(null); });
  wc.on('destroyed', () => tracker.forget(id));
  wc.on('did-start-navigation', (_e, _url, inPlace, isMainFrame) => { if (isMainFrame && !inPlace) { tracker.forget(id); setThumbar(null); } });
  // The web app's bar becomes the title bar (src/lib/titlebar.js), on the server's page only.
  wc.on('dom-ready', () => {
    if (overlayTitleBar && server() && serverUrl.sameOrigin(wc.getURL(), server())) wc.insertCSS(titlebar.PAGE_CSS).catch(() => {});
  });

  // Links to other sites (trailers, IMDb, the indexer) open in the default browser.
  wc.setWindowOpenHandler(({ url }) => {
    if (server() && serverUrl.sameOrigin(url, server())) wc.loadURL(url);
    else openExternal(url);
    return { action: 'deny' };
  });
  wc.on('will-navigate', (e, url) => {
    if (url.startsWith('file:') ? url.split('?')[0] === SHELL_URL : server() && serverUrl.sameOrigin(url, server())) return;
    e.preventDefault();
    openExternal(url);
  });
  // The server cannot be reached: a plain page that says so and retries, instead of a blank window.
  wc.on('did-fail-load', (_e, code, desc, url, isMainFrame) => {
    if (!isMainFrame || code === -3 /* aborted by a newer navigation */) return;
    if (server() && serverUrl.sameOrigin(url, server())) showShell('offline', { error: desc });
  });
  // Mouse back / forward buttons (Windows sends app commands; Linux and macOS go through the preload).
  win.on('app-command', (_e, cmd) => {
    if (cmd === 'browser-backward') goBack();
    if (cmd === 'browser-forward') goForward();
  });
  const altTap = titlebar.altTap();
  wc.on('before-input-event', (e, input) => {
    // F11 toggles fullscreen on Windows and Linux (macOS uses the menu's Ctrl+Cmd+F).
    if (input.type === 'keyDown' && input.key === 'F11' && process.platform !== 'darwin') {
      e.preventDefault();
      win.setFullScreen(!win.isFullScreen());
    }
    // Without a system frame there is no menu bar: Alt pressed and released alone opens the menu under the bar.
    if (overlayTitleBar && altTap(input)) Menu.getApplicationMenu()?.popup({ window: win, x: 12, y: titlebar.HEIGHT });
  });
}

// ----- Taskbar thumbnail buttons (Windows): the page's MediaSession drives them, a press runs its handler.
let thumbarKey = '';
const thumbarIcons = {};
function thumbarIcon(name) {
  return (thumbarIcons[name] ||= nativeImage.createFromPath(path.join(__dirname, 'assets', `thumbar-${name}.png`)));
}
function setThumbar(media) {
  if (!win || win.isDestroyed()) return;
  const list = thumbar.buttons(media);
  const key = thumbar.key(list);
  if (key === thumbarKey) return;
  thumbarKey = key; // kept on every platform: the end-to-end check reads it on Linux
  if (!key) setTimeout(() => updater.filmClosed().catch(() => {}), 2000); // a waiting update offer, after the film
  if (process.platform !== 'win32') return;
  win.setThumbarButtons(list.map((b) => ({
    tooltip: b.tooltip,
    icon: thumbarIcon(b.icon),
    flags: b.enabled ? [] : ['disabled'],
    click: () => win?.webContents.send('desktop:media-action', thumbar.details(b.action)),
  })));
}

function showWindow() {
  if (!win) { createWindow(); server() ? loadServer() : showShell('connect'); return; }
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

function loadServer(hash) {
  const target = `${server()}/${hash || ''}`;
  win.loadURL(target).then(() => win?.webContents.navigationHistory.clear()).catch(() => { /* did-fail-load shows the offline page */ });
}

function showShell(mode, extra = {}) {
  const query = { mode, ...extra };
  if (server()) query.server = server();
  win.loadFile(SHELL_PAGE, { query });
}

function goBack() {
  const h = win?.webContents.navigationHistory;
  if (h?.canGoBack()) h.goBack();
}
function goForward() {
  const h = win?.webContents.navigationHistory;
  if (h?.canGoForward()) h.goForward();
}

function currentHash() {
  try { return new URL(win?.webContents.getURL() || '').hash; } catch { return ''; }
}

function openExternal(url) {
  try {
    const u = new URL(url);
    if (u.protocol === 'https:' || u.protocol === 'http:' || u.protocol === 'mailto:') shell.openExternal(u.href);
  } catch { /* not a URL */ }
}

async function openDeepLink(link) {
  const target = deepLink.parse(link);
  if (!target || !win) return;
  if (target.type === 'view' && server()) return loadServer(target.hash);
  if (target.type === 'connect') {
    const origin = serverUrl.normalize(target.server);
    if (!origin || origin === server()) return;
    const { response } = await dialog.showMessageBox(win, {
      title: 'Static',
      type: 'question', buttons: ['Switch', 'Cancel'], defaultId: 1, cancelId: 1,
      message: `Switch to the Static server at ${origin}?`,
      detail: 'A link asked to change the server this app uses. Only switch if you trust it: you will sign in there.',
    });
    if (response === 0) { config.set('server', origin); loadServer(); }
  }
}

// ----- Session: permissions and the user agent
function installSessionPolicy(ses) {
  const fromServer = (wc, url) => {
    const origin = server();
    return !!origin && serverUrl.sameOrigin(url || wc?.getURL() || '', origin);
  };
  const allowed = new Set(['fullscreen', 'clipboard-sanitized-write', 'persistent-storage', 'notifications', 'media', 'speaker-selection']);
  ses.setPermissionRequestHandler((wc, permission, callback, details) => callback(allowed.has(permission) && fromServer(wc, details.requestingUrl)));
  ses.setPermissionCheckHandler((wc, permission, requestingOrigin) => allowed.has(permission) && fromServer(wc, requestingOrigin));
  // A token the server can see (and log with player diagnostics); Chromium's own tokens stay, so
  // features detected from the user agent keep working.
  ses.setUserAgent(`${ses.getUserAgent()} ClearstreamDesktop/${app.getVersion()}`);
}

// ----- IPC from the connect page and the server page's preload
function senderIsShell(e) { return (e.senderFrame?.url || '').split('?')[0] === SHELL_URL; }
function senderIsServer(e) { return !!server() && serverUrl.sameOrigin(e.senderFrame?.url || '', server()); }

ipcMain.handle('connect:test', async (e, input) => {
  if (!senderIsShell(e)) return { ok: false };
  const tries = serverUrl.candidates(input);
  if (!tries.length) return { ok: false, message: 'That doesn’t look like a server address. Try something like https://nas.example.ts.net' };
  let last = 'unreachable';
  for (const origin of tries) {
    try {
      const res = await net.fetch(`${origin}/api/auth/session`, { signal: AbortSignal.timeout(8000), cache: 'no-store', credentials: 'omit' });
      const body = await res.json().catch(() => null);
      if (serverUrl.looksLikeClearstream(res.status, body)) return { ok: true, origin };
      last = 'not-clearstream';
    } catch (err) {
      if (last !== 'not-clearstream') last = /certificate|CERT/i.test(String(err)) ? 'certificate' : 'unreachable';
    }
  }
  const messages = {
    'not-clearstream': 'Something answered at that address, but it isn’t a Static server.',
    certificate: 'The server’s security certificate isn’t valid for that address.',
    unreachable: 'Couldn’t reach that address. Check that the server is on and that this computer is on the same network or Tailscale.',
  };
  return { ok: false, message: messages[last] };
});
ipcMain.handle('connect:save', (e, origin) => {
  if (!senderIsShell(e)) return false;
  const clean = serverUrl.normalize(origin);
  if (!clean) return false;
  config.set('server', clean);
  loadServer();
  return true;
});
ipcMain.handle('connect:retry', (e) => { if (senderIsShell(e) && server()) loadServer(); });
ipcMain.handle('connect:info', (e) => (senderIsShell(e) ? { server: server(), version: app.getVersion() } : null));

// The preload asks, synchronously and before the page's scripts run, whether this is the server's
// page and how much disk is free (for the cache budget).
ipcMain.on('desktop:page-info', (e, page) => {
  if (!senderIsServer(e)) { e.returnValue = { server: false }; return; }
  let freeBytes = 0;
  try {
    const st = fs.statfsSync(app.getPath('userData'));
    freeBytes = st.bavail * st.bsize;
  } catch { /* unknown: smallest budget */ }
  const stored = page?.storage || {};
  const changes = cacheDefaults.apply({ getItem: (k) => stored[k] ?? null, setItem: () => {} }, { freeBytes, standaloneDetected: !!page?.standaloneDetected });
  e.returnValue = { server: true, changes, version: app.getVersion(), platform: process.platform };
});
ipcMain.on('desktop:playing', (e, playing) => {
  if (senderIsServer(e)) tracker.set(e.sender.id, !!playing);
});
ipcMain.on('desktop:navigate', (_e, dir) => (dir === 'back' ? goBack() : goForward()));
ipcMain.on('desktop:media', (e, raw) => {
  if (senderIsServer(e) && win && e.sender === win.webContents) setThumbar(String(raw).slice(0, 2000));
});
// For the end-to-end tests (electronApp.evaluate runs in this process): is the display kept awake?
globalThis.clearstreamDesktopState = () => ({
  keepAwake: blockerId != null && powerSaveBlocker.isStarted(blockerId), server: server(),
  thumbar: thumbarKey, overlayTitleBar,
});
// For the end-to-end tests: a taskbar press (any platform), and an update check's outcome without its dialog.
globalThis.clearstreamDesktopPress = (action) => win?.webContents.send('desktop:media-action', thumbar.details(action));
globalThis.clearstreamDesktopUpdate = (manual = true) => updateOutcome(manual);

// ----- Updates: the server says which version is current (src/lib/update.js); the app offers the download and
// never installs anything itself.
// A film is open (playing or paused) while the player has a MediaSession: an offer waits until it closes.
function filmOpen() { return tracker.active || thumbarKey !== ''; }
function scheduleUpdateChecks() {
  if (process.env.CLEARSTREAM_UPDATE_CHECK === 'off') return;
  setTimeout(() => checkForUpdates(false), 20_000).unref?.();
  setInterval(() => checkForUpdates(false), 12 * 3600_000).unref?.();
}
async function fetchManifest() {
  const origin = server();
  if (!origin) return { manifest: null, reached: false };
  try {
    const res = await net.fetch(`${origin}${update.MANIFEST_PATH}`, { signal: AbortSignal.timeout(8000), cache: 'no-store', credentials: 'omit' });
    if (!res.ok) return { manifest: null, reached: true };
    return { manifest: update.parseManifest(await res.json().catch(() => null), { platform: process.platform, origin }), reached: true };
  } catch {
    return { manifest: null, reached: false };
  }
}
const updater = new update.Updater({
  current: app.getVersion(),
  platformName: { win32: 'Windows', darwin: 'macOS', linux: 'Linux' }[process.platform],
  fetchManifest,
  filmOpen,
  canShow: () => !!win && !win.isDestroyed(),
  ask: async ({ message, detail }) => (await dialog.showMessageBox(win, { title: 'Static', type: 'info', buttons: ['Download', 'Not now'], defaultId: 0, cancelId: 1, message, detail })).response === 0,
  tell: ({ message, detail }) => dialog.showMessageBox(win, { title: 'Static', type: 'info', buttons: ['OK'], message, detail }),
  openUrl: openExternal,
  store: { get: () => config.get('updateDismissed'), set: (version) => config.set('updateDismissed', version) },
});
function checkForUpdates(manual) { return updater.check(manual).catch(() => {}); }
// For the end-to-end tests: what a check would do, without its dialog.
async function updateOutcome(manual) {
  const { manifest, reached } = await fetchManifest();
  const outcome = reached
    ? update.decide({ current: app.getVersion(), manifest, dismissed: config.get('updateDismissed') ?? null, playing: filmOpen(), manual })
    : (manual ? 'unreachable' : 'quiet');
  return { outcome, manifest };
}

// ----- Open at login
function loginItemOpen() {
  if (process.platform === 'linux') return fs.existsSync(linuxAutostartFile());
  return app.getLoginItemSettings().openAtLogin;
}
function linuxAutostartFile() {
  const base = process.env.XDG_CONFIG_HOME || path.join(app.getPath('home'), '.config');
  return path.join(base, 'autostart', 'clearstream.desktop');
}
function setLoginItem(open) {
  if (process.platform === 'linux') {
    const file = linuxAutostartFile();
    if (open) {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file, autostart.desktopEntry(autostart.linuxExec(process.env, process.execPath), { hidden: true }));
    } else fs.rmSync(file, { force: true });
  } else app.setLoginItemSettings({ openAtLogin: open, args: ['--hidden'] });
}

// ----- Menu (hidden on Windows and Linux until Alt is pressed)
function buildMenu() {
  const mac = process.platform === 'darwin';
  const serverItems = [
    { label: 'Change Server…', click: () => { showWindow(); showShell('connect', { change: '1' }); } },
    { label: 'Open in Browser', click: () => server() && openExternal(`${server()}/${currentHash()}`) },
    { type: 'separator' },
    { label: 'Open at Login', type: 'checkbox', checked: loginItemOpen(), click: (item) => setLoginItem(item.checked) },
    { label: 'Check for Updates…', click: () => checkForUpdates(true) },
  ];
  const template = [
    ...(mac ? [{ label: 'Static', submenu: [{ role: 'about', label: 'About Static' }, { type: 'separator' }, ...serverItems, { type: 'separator' }, { role: 'hide', label: 'Hide Static' }, { role: 'hideOthers' }, { role: 'unhide' }, { type: 'separator' }, { role: 'quit', label: 'Quit Static' }] }] : []),
    ...(!mac ? [{ label: 'File', submenu: [...serverItems, { type: 'separator' }, { role: 'quit', label: 'Quit Static' }] }] : []),
    { role: 'editMenu' },
    {
      label: 'View',
      submenu: [
        { label: 'Back', accelerator: mac ? 'Cmd+[' : 'Alt+Left', click: goBack },
        { label: 'Forward', accelerator: mac ? 'Cmd+]' : 'Alt+Right', click: goForward },
        { label: 'Home', accelerator: mac ? 'Shift+Cmd+H' : 'Alt+Home', click: () => server() && loadServer('#/home') },
        { type: 'separator' },
        { role: 'reload' },
        { role: 'togglefullscreen' },
        { type: 'separator' },
        { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' },
        { type: 'separator' },
        { role: 'toggleDevTools' },
      ],
    },
    { role: 'windowMenu' },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
app.on('activate', () => { if (app.isReady() && config) showWindow(); });
