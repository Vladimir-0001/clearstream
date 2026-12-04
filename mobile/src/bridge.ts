import { isOrigin, Origin, ROUTES } from "./navigation";
import { MOBILE_RULES } from "./presentation";
// Runs only in the chosen server's main document. No auth tokens or content cross the bridge.
export function bridgeScript(origin: Origin): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return `(() => {
  if (location.origin !== ${JSON.stringify(origin)} || location.pathname !== '/' || window.__clearView) return;
  const routes = ${JSON.stringify(ROUTES)};
  const route = () => { const r = location.hash.slice(2).split('?')[0]; return routes.includes(r) ? r : 'home'; };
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
  let lastMessage = '';
  const send = () => { const message = JSON.stringify({type:'state',route:route(),canBack:index>0||dialogs().length>0,modal:dialogs().length>0,player:!!document.querySelector('#player-dialog[open]'),landscape:!!document.querySelector('#player-dialog[open] .player-stage:not(.is-audio)'),authenticated:document.getElementById('appbar')?.hidden===false}); if(message!==lastMessage){lastMessage=message;window.ReactNativeWebView.postMessage(message);} };
  // CSP style-src 'self' rejects injected <style> text. Direct CSSOM property
  // assignment is allowed and does not change the site's CSP or ordinary UI.
  const set = (selector, property, value) => document.querySelectorAll(selector).forEach(el => el.style.setProperty(property,value,'important'));
  set('#tabbar, #appbar .primary-nav, #appbar .appbar-actions > a[data-nav="downloads"], #account-menu a[href="#/downloads"], #account-menu .menu-status','display','none');
  set(':root','--tabbar-h','0px');
  set('#main','padding-bottom','16px');
  set('.toasts','bottom','12px');
  set('#appbar .search','display','flex');
  set('#appbar .search','max-width','none');
  set('#appbar .appbar-inner','gap','12px');
  const rules = ${JSON.stringify(MOBILE_RULES)};
  const installPresentation = () => {
    const sheet = [...document.styleSheets].reverse().find(s => s.href && new URL(s.href).origin === location.origin);
    if (!sheet || window.__clearViewPresentation) return;
    try { for (const rule of rules) sheet.insertRule(rule,sheet.cssRules.length); window.__clearViewPresentation=true; } catch (_) { return; }
  };
  installPresentation();
  window.addEventListener('load',installPresentation,{once:true});
  const brand = document.querySelector('#appbar .brand-name');
  if(brand) brand.textContent='Clearstream';
  // The app's own player (src/player.ts): the page hands it a film and hears back what it does. Only plain JSON
  // crosses; the app checks every field again (parsePlayer).
  let heard = null;
  const tell = o => { if (!o || typeof o !== 'object' || !['play','meta','subs','cues','stop'].includes(o.type)) return false; try { window.ReactNativeWebView.postMessage(JSON.stringify(o)); return true; } catch (_) { return false; } };
  window.__clearView = {
    play(film, listener) { heard = typeof listener === 'function' ? listener : null; return tell({...film, type:'play'}); },
    tell,
    player(event) { try { heard?.(event); } catch (_) {} },
    navigate(r) {
      if (!routes.includes(r) || dialogs().length) return;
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
  window.addEventListener('popstate',syncHistory);
  window.addEventListener('hashchange',syncHistory);
  const observer = new MutationObserver(send);
  observer.observe(document.body,{subtree:true,attributes:true,attributeFilter:['open','hidden'],childList:true});
  document.addEventListener('close',send,true);
  send();
})();true;`;
}
