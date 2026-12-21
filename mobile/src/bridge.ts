import { serversLabel } from "./tabs";
import { isOrigin, Origin, ROUTES } from "./navigation";
// Runs only in the chosen server's main document. No auth tokens or content cross the bridge.
export function bridgeScript(
  origin: Origin,
  bottomInset = 0,
  badge: string | null = null,
  topInset = 0,
): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return `(() => {
  if (location.origin !== ${JSON.stringify(origin)} || location.pathname !== '/' || window.__clearView) return;
  const routes = ${JSON.stringify(ROUTES)};
  const route = () => { const r = location.hash.slice(location.hash.startsWith('#/') ? 2 : 1).split('?')[0]; return routes.includes(r) ? r : 'home'; };
  const historyKey = "__clearViewHistory";
  const validEntry = entry => typeof entry?.session === 'string' && entry.session.length < 100 && Number.isSafeInteger(entry.index) && entry.index >= 0;
  const restored = history.state?.[historyKey];
  const session = validEntry(restored) ? restored.session : String(Date.now()) + Math.random();
  let index = validEntry(restored) ? restored.index : 0;
  let returning = false;
  const stamp = () => history.replaceState({...history.state, [historyKey]: {session,index}},'');
  stamp();
  const syncHistory = () => {
    const entry = history.state?.[historyKey];
    if(validEntry(entry) && entry.session === session) index=entry.index;
    else { index++; stamp(); }
    returning=false;
    send();
  };
  const dialogs = () => [...document.querySelectorAll('dialog[open]')];
  const menuOpen = () => { try { return !!document.querySelector('[popover]:popover-open'); } catch (_) { return false; } };
  let lastMessage = '';
  const safeHash = () => { const h = location.hash || ''; return h.length <= 200 && JSON.stringify(h).length <= 240 ? h : '#/' + route(); };
  // A remembered Home is visible but inert until the server confirms the account.
  const checking = () => document.getElementById('appbar')?.hasAttribute('inert');
  const send = () => {
    const modal = dialogs().length > 0;
    const authenticated = document.getElementById('appbar')?.hidden === false && !checking();
    const message = JSON.stringify({
      type:'state', route:route(), canBack:index>0 || modal, modal, menu:menuOpen(),
      signIn:!!document.querySelector('.auth-view:not([hidden])'),
      reachNote:!authenticated && !!document.querySelector('.reach-note'),
      player:!!document.querySelector('#player-dialog[open]'),
      landscape:!!document.querySelector('#player-dialog[open] .player-stage:not(.is-audio)'),
      authenticated, hash:safeHash()
    });
    if (message !== lastMessage) {
      lastMessage = message;
      window.ReactNativeWebView.postMessage(message);
    }
  };
  // The page is the site's own mobile web UI, untouched (docs/IPHONE-APP.md "No presentation overrides"): the app
  // changes no colour, size or spacing. It hides only the web's floating dock, which the shell replaces with the same
  // dock in native Liquid Glass (src/TabBar.tsx), and adds one item to the account menu. CSP style-src 'self' rejects
  // injected style text; setting a property through CSSOM is allowed.
  const hide = el => el.style.setProperty('display','none','important');
  const dock = document.getElementById('tabbar');
  if (dock) hide(dock);
  // The dock takes the room the web gave it (--tabbar-h, plus the home-indicator inset the web adds from env()). If
  // this web view reports a smaller env(safe-area-inset-bottom) than the phone's real one, the missing part is added
  // to --tabbar-h so the last row still clears the native dock. Only at phone widths, where the web shows its dock.
  let nativeInset = 0;
  const inset = n => {
    nativeInset = Number.isFinite(n) && n > 0 && n < 100 ? n : 0;
    const root = document.documentElement;
    root.style.removeProperty('--tabbar-h');
    if (!nativeInset || typeof matchMedia !== 'function' || !matchMedia('(max-width: 767px)').matches) return;
    const probe = document.createElement('div');
    probe.style.cssText = 'position:fixed;left:0;bottom:0;height:0;visibility:hidden;padding-bottom:env(safe-area-inset-bottom)';
    document.body.append(probe);
    const env = probe.offsetHeight;
    probe.remove();
    const base = getComputedStyle(root).getPropertyValue('--tabbar-h').trim();
    const missing = Math.round(nativeInset - env);
    if (missing > 0 && /^[0-9.]+px$/.test(base)) root.style.setProperty('--tabbar-h','calc('+base+' + '+missing+'px)');
  };
  window.addEventListener('resize',() => inset(nativeInset));
  // Glass top bar (default off, EXPO_PUBLIC_GLASS_TOPBAR=1): the shell stops padding the status bar with a native band, so
  // the web's glass bar and hero art run up to the top of the screen; the web pads its own bar by --app-safe-top instead
  // (docs/UI.md "Day 34: the glass top bar"). Zero (the flag off) removes the property: the web is untouched.
  const top = n => {
    const root = document.documentElement;
    if (Number.isFinite(n) && n > 0 && n < 100) root.style.setProperty('--app-safe-top', Math.round(n)+'px');
    else root.style.removeProperty('--app-safe-top');
  };
  // Servers: the saved servers live in the app, so the account menu (where the web keeps who you are) gets the item.
  const menu = document.getElementById('account-menu');
  if (menu && !document.getElementById('menu-servers')) {
    const item = document.createElement('button');
    item.type = 'button'; item.className = 'menu-item'; item.id = 'menu-servers';
    item.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-plug"></use></svg>';
    // Only a server other than the first is named, so a second server (a beta) is never mistaken for the main one.
    item.append(document.createTextNode(${JSON.stringify(serversLabel(badge))}));
    item.addEventListener('click',() => { try { menu.hidePopover?.(); } catch (_) {} try { window.ReactNativeWebView.postMessage(JSON.stringify({type:'servers'})); } catch (_) {} });
    menu.querySelector('#logout-btn')?.before(item);
  }
  // The label follows the saved servers without a reload (a server added or removed while the page stays open).
  const servers = text => { const t = document.getElementById('menu-servers')?.lastChild; if (t && t.nodeType === 3 && typeof text === 'string' && text.length < 64) t.nodeValue = text; };
  const emit = name => {
    try {
      window.dispatchEvent(typeof CustomEvent === 'function' ? new CustomEvent(name) : new Event(name));
    } catch (_) {}
  };
  window.__clearView = {
    inset,
    top,
    servers,
    onResume() {
      emit('clearstream:app-resume');
      send();
    },
    onSuspend() {
      emit('clearstream:app-suspend');
    },
    ping(id) {
      if (typeof id !== 'string' || !id || id.length > 64) return;
      try {
        window.ReactNativeWebView.postMessage(JSON.stringify({ type: 'pong', id }));
      } catch (_) {}
    },
    navigate(r) {
      if (!routes.includes(r) || checking() || dialogs().length) return;
      const browsing = v => v === 'movies' || v === 'series';
      const q = browsing(route()) && browsing(r) ? new URLSearchParams(location.hash.split('?')[1] || '').get('q') : null;
      location.hash = '/'+r+(q ? '?'+new URLSearchParams({q}).toString() : '');
    },
    back() {
      const ds = dialogs();
      if(ds.length) {
        const focused = document.activeElement?.closest('dialog[open]');
        const d = focused || ds[ds.length-1];
        if(d.dispatchEvent(new Event('cancel',{cancelable:true}))) d.close();
      } else if(index>0 && !returning) { returning=true; history.back(); }
    }
  };
  inset(${JSON.stringify(Number(bottomInset) || 0)});
  top(${JSON.stringify(Number(topInset) || 0)});
  window.addEventListener('popstate',syncHistory);
  window.addEventListener('hashchange',syncHistory);
  const observer = new MutationObserver(send);
  observer.observe(document.body,{subtree:true,attributes:true,attributeFilter:['open','hidden','inert'],childList:true});
  document.addEventListener('close',send,true);
  document.addEventListener('toggle',send,true);
  send();
})();true;`;
}
