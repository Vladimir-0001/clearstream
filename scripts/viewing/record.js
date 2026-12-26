'use strict';
// The first probe installs the identity guard synchronously. No viewer or page
// data leaves this isolated world before an explicit Stop in the extension.
(() => {
  if (globalThis.viewingActive) return false;
  const { limit, deadline, report, allowed, starts } = globalThis.viewingReplay;
  const $ = selector => document.querySelector(selector);
  const identity = $('#menu-username'), bar = $('#appbar'), body = document.body;
  const signedIn = () => chrome.runtime?.id && chrome.extension.inIncognitoContext &&
    window === top && !document.hidden && navigator.onLine && location.pathname === '/' &&
    body === document.body && body.dataset.auth === 'in' && bar?.isConnected &&
    !bar.hidden && identity?.isConnected && $('#menu-username') === identity &&
    !!identity.firstChild && !!$('#player-slot');
  if (location.protocol !== 'https:' || !signedIn() || !bar.contains(identity) ||
      !$('script[data-core][src^="/static/app.js"]') || !$('#player-dialog:not([open]) #player-slot')) return false;

  const lifetime = new AbortController(), capture = new AbortController();
  const rows = [], start = performance.now(), expires = Date.now() + deadline * 250;
  const consentExpires = Date.now() + 5000;
  const tick = () => Math.floor((performance.now() - start) / 250);
  const badge = document.createElement('div');
  badge.popover = 'manual';
  badge.style.cssText = 'position:fixed;inset:8px 8px auto auto;margin:0;border:0;border-radius:6px;' +
    'background:#21172b;color:white;padding:6px 10px;font:14px Inter,sans-serif;pointer-events:none';
  const panel = badge.attachShadow({ mode: 'closed' });
  panel.textContent = '● Recording · Stop from Static viewing check';
  const ancestors = new Set();
  const invalidated = records => records.some(record => record.type !== 'childList' ||
    record.target === identity || identity.contains(record.target) ||
    [...record.removedNodes].some(node => ancestors.has(node)));
  const changes = new MutationObserver(records => { if (invalidated(records)) erase(); });
  // This random challenge is single-use, lives for at most five seconds, and
  // never enters the measurement or report. Stale popups cannot arm a new probe.
  const invitation = crypto.randomUUID(), viewers = new Set();
  let timer, armed = false, stopped = false, result, current, down, lostTimer, foreground;
  function cancelFrame() {
    if (current?.callback != null) current.video.cancelVideoFrameCallback(current.callback);
    if (current) current.callback = null;
  }
  function position() {
    // A later modal covers an earlier popover. Keep the indicator in the top layer,
    // with pointer events disabled throughout capture, including over a player.
    const parent = document.fullscreenElement || $('#player-dialog[open]') || $('dialog[open]') || body;
    if (parent === foreground) return;
    foreground = parent;
    parent.append(badge);
    badge.showPopover();
  }

  function erase() {
    if (lifetime.signal.aborted) return;
    lifetime.abort();
    result = null;
    try { chrome.runtime.onConnect.removeListener(connect); } catch { /* disconnected */ }
    for (const port of viewers) {
      try { port.disconnect(); } catch { /* disconnected */ }
    }
    viewers.clear();
    capture.abort();
    cancelFrame();
    clearInterval(timer);
    clearTimeout(lostTimer);
    changes.disconnect();
    rows.length = 0;
    current = down = null;
    panel.replaceChildren();
    badge.remove();
    delete globalThis.viewingActive;
  }
  function valid() {
    try {
      if (!lifetime.signal.aborted && tick() < deadline && Date.now() < expires &&
          !invalidated(changes.takeRecords()) && signedIn() &&
          (armed ? (stopped || (badge.isConnected && badge.matches(':popover-open'))) :
            (tick() < 20 && Date.now() < consentExpires && !$('#player-dialog[open]')))) return true;
    } catch { /* extension disconnected */ }
    erase();
    return false;
  }
  function guarded(fn) {
    return (...args) => {
      try { if (valid()) return fn(...args); } catch { erase(); }
      return false;
    };
  }
  function stop() {
    if (stopped) return true;
    stopped = true;
    capture.abort();
    cancelFrame();
    clearTimeout(lostTimer);
    current = down = null;
    rows.push([tick(), 'stop']);
    result = report(rows);
    rows.length = 0;
    panel.replaceChildren();
    badge.remove();
    return true;
  }

  function connect(port) {
    if (!valid() || (port.name !== 'delete' && port.name !== (armed ? 'stop' : invitation))) {
      port.disconnect();
      return;
    }
    viewers.add(port);
    port.onDisconnect.addListener(() => {
      viewers.delete(port);
      if (!armed && port.name === invitation) erase();
    });
    const receive = guarded(command => {
      port.onMessage.removeListener(receive);
      if (command === 'start' && port.name === invitation && !armed) {
        position();
        port.postMessage('ok');
        armed = true;
      } else if (command === 'stop' && port.name === 'stop' && armed) {
        stop();
        if (valid()) port.postMessage({ result, remaining: Math.floor((expires - Date.now()) / 1000) });
      } else if (command === 'delete' && port.name === 'delete') {
        port.postMessage('ok');
        erase();
      } else port.disconnect();
    });
    port.onMessage.addListener(receive);
  }
  function emit(event) {
    if (stopped || !valid()) return;
    if (!allowed(event)) return erase();
    rows.push([tick(), event]);
    if (rows.length === limit - 1) stop();
  }
  function listen(target, type, fn) {
    target.addEventListener(type, guarded(e => {
      if (!e.isTrusted) return;
      if ((type === 'pointerdown' || type === 'click') && e.target.closest(account)) return erase();
      if (armed) fn(e);
    }),
      { capture: true, passive: true, signal: capture.signal });
  }

  // Only fixed selectors. Never read button labels, field contents, media sources or cues.
  const buttonFor = el => el.closest('button:not(:disabled), .suggest-option');
  function action(b) {
    if (!b) return;
    if (b.matches('.upnext-go, .player-end-go, .player-action:has(use[href="#i-skip-next"])')) return 'next';
    if (b.matches('#title-bar-resume, .pickup-go, .continuity-play, .continuity-thumb, ' +
      'button.card:has(.resume-bar), .primary-slot button[aria-label^="Resume "], [data-ep-action][aria-label^="Resume "]')) return 'resume';
    if (b.matches('.prep-body button.btn-primary, .player-error-actions button:has(use[href="#i-refresh"])')) return 'retry';
    if (b.matches('#home-hero .hero-actions button.btn-primary:has(use[href="#i-play"]), ' +
      '.primary-slot button.btn-primary:has(use[href="#i-play"]), [data-ep-action]:has(use[href="#i-play"]), ' +
      '.suggest-option:has([data-badge="Play"]), button.card-wide:not(.card-next-up)[aria-label^="Play "]')) return 'play';
    if (b.matches('button.card, .hero-info, .suggest-option:not(.suggest-all)')) return 'open';
    if (b.matches('#player-dialog [data-close], #title-dialog [data-close]')) return 'close';
  }
  const account = '#menu-switch, #logout-btn, #logout-all, #settings-signout, #account-menu, .avatar-btn';
  function lost(reason) {
    if (down) emit(reason);
    down = null;
    clearTimeout(lostTimer);
  }
  listen(document, 'pointerdown', e => {
    if (!e.isPrimary || e.button !== 0) return;
    lost('lost');
    const button = buttonFor(e.target);
    if (!starts.includes(action(button))) return;
    down = button;
    emit('down');
    lostTimer = setTimeout(guarded(() => lost('lost')), 3000);
  });
  listen(document, 'pointercancel', e => { if (e.isPrimary) lost('cancelPointer'); });
  listen(document, 'pointerup', e => {
    if (e.isPrimary && down && buttonFor(e.target) !== down) lost('lost');
  });
  listen(document, 'click', e => {
    const button = buttonFor(e.target), kind = action(button);
    if (button !== down) lost('lost');
    down = null;
    clearTimeout(lostTimer);
    if (!kind) return;
    if (starts.includes(kind)) {
      cancelFrame();
      current = { old: video(), oldStage: stage(), button };
    } else if (kind === 'close' || kind === 'open') {
      cancelFrame();
      current = null;
    }
    emit(kind);
  });
  // Escape is a cancel event. An unqualified dialog close can also be a
  // transition to playback, so don't equate arbitrary removals with abandonment.
  listen(document, 'cancel', e => {
    if (!e.target.matches('#player-dialog, #title-dialog')) return;
    cancelFrame();
    current = null;
    emit('close');
  });
  for (const selector of ['#global-q', '#search-page-q']) {
    const input = $(selector);
    if (input) listen(input, 'input', () => {
      // Keep only the last edit in an uninterrupted search, never a typing cadence.
      if (rows.at(-1)?.[1] === 'search') rows.pop();
      emit('search');
    });
  }
  const stage = () => $('#player-dialog[open] #player-slot .player-stage');
  const video = () => stage()?.querySelector('video');
  function scan() {
    if (!armed || stopped) return;
    position();
    const a = current;
    if (!a) return;
    const s = stage(), v = video();
    if (!a.response && ((s && s !== a.oldStage) || a.button.matches('[aria-busy=true]'))) {
      a.response = true;
      emit('response');
    }
    if (s && s !== a.oldStage && !a.started && !a.wait && s.matches('.is-loading')) {
      a.wait = true;
      emit('wait');
    }
    if (s && s !== a.oldStage && !a.error && s.matches('.is-error, .is-preparing:not(.is-loading)')) {
      a.error = true;
      emit('error');
    }
    if (!v || v === a.old || (a.video && v !== a.video)) return;
    a.video = v;
    if (a.started && !a.cue && s.querySelector('.player-subs > span:not(.player-subs-status)')) {
      a.cue = true;
      emit('cue');
    }
    if (stopped || !v.requestVideoFrameCallback || a.callback != null || (a.started && !a.gap) || v.seeking) return;
    let previous;
    const frame = guarded((_, meta) => {
      a.callback = null;
      if (current !== a || video() !== v || v.seeking || v.paused || v.ended) return;
      if (previous != null && meta.mediaTime > previous) {
        emit(a.started ? 'recover' : 'frame');
        a.started = true;
        a.gap = null;
      } else {
        previous = meta.mediaTime;
        a.callback = v.requestVideoFrameCallback(frame);
      }
    });
    a.callback = v.requestVideoFrameCallback(frame);
  }
  for (const event of ['playing', 'seeking', 'seeked', 'waiting', 'pause']) listen(document, event, e => {
    if (!current || e.target !== video() || e.target === current.old) return;
    const a = current;
    if (a.started && a.video === e.target) {
      if (event === 'pause' && a.gap) {
        cancelFrame();
        a.gap = null;
        emit('interrupted');
      }
      if (event === 'seeking' && !e.target.paused) {
        cancelFrame();
        emit(a.gap = 'seek');
      }
      if (event === 'waiting' && !a.gap && !e.target.paused && !e.target.seeking) emit(a.gap = 'stall');
    }
    scan();
  });
  try {
    for (const event of ['toggle', 'fullscreenchange']) {
      document.addEventListener(event, guarded(scan), { capture: true, signal: lifetime.signal });
    }
    changes.observe(identity, { childList: true, subtree: true, characterData: true, attributeFilter: ['id'] });
    // Also catch detach/replace/restore of the marker or its ancestors. Observe
    // direct children only, so ordinary catalog and player updates stay outside.
    ancestors.add(identity);
    for (let node = identity.parentNode; node; node = node.parentNode) {
      ancestors.add(node);
      changes.observe(node, { childList: true });
    }
    changes.observe(body, { childList: true, attributeFilter: ['data-auth'] });
    changes.observe(bar, { childList: true, attributes: true, attributeFilter: ['hidden'] });
    for (const event of ['pagehide', 'pageshow', 'offline', 'visibilitychange', 'freeze']) {
      window.addEventListener(event, erase, { capture: true, signal: lifetime.signal });
    }
    globalThis.viewingActive = true;
    chrome.runtime.onConnect.addListener(connect);
    timer = setInterval(guarded(scan), 200);
    return valid() && invitation;
  } catch { erase(); return false; }
})();
