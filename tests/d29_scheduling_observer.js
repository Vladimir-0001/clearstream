'use strict';
// Passive manual-fixture diagnostics only; install with public BrowserContext.add_init_script.
// Independent of the frozen c905 media/command observer. No commands or application hooks.
(() => {
  if (window !== window.top) return;
  const maximum = 256;
  const events = [], heartbeats = [], attached = new WeakSet();
  let output = null, selected = null, sequence = 0;
  const finite = value => Number.isFinite(value) ? value : null;
  const stamp = () => ({perf: finite(performance.now()), wall: Date.now()});
  const keep = (ring, row) => {
    ring.push(row);
    if (ring.length > maximum) ring.shift();
  };
  const documentState = () => ({
    visibility: document.visibilityState, hidden: document.hidden, focused: document.hasFocus(),
    activeTag: document.activeElement?.tagName ?? null, activeId: document.activeElement?.id ?? null,
  });
  const mediaState = video => {
    if (!video) return null;
    let quality = null;
    if (typeof video.getVideoPlaybackQuality === 'function') {
      try {
        const value = video.getVideoPlaybackQuality();
        quality = {total: finite(value.totalVideoFrames), dropped: finite(value.droppedVideoFrames)};
      } catch (error) { quality = {error: String(error)}; }
    }
    return {
      source: video.currentSrc, time: finite(video.currentTime), duration: finite(video.duration),
      paused: video.paused, ended: video.ended, seeking: video.seeking, readyState: video.readyState,
      rate: finite(video.playbackRate), errorCode: video.error?.code ?? null, quality,
    };
  };
  const cardState = () => {
    const card = document.querySelector('.player-upnext');
    const button = card?.querySelector('.upnext-go');
    return {
      found: !!card, cardHidden: card?.hidden ?? null, buttonHidden: button?.hidden ?? null,
      busy: button?.getAttribute('aria-busy') ?? null, fill: button?.style.getPropertyValue('--fill') ?? null,
    };
  };
  const state = () => ({...stamp(), document: documentState(), media: mediaState(selected), card: cardState()});
  const publish = () => {
    if (!output) return;
    output.textContent = JSON.stringify({schema: 1, sequence: ++sequence, ...state(), events, heartbeats});
  };
  const record = (category, event, video = selected) => {
    const row = {
      category, name: event.type, trusted: event.isTrusted, eventTimeStamp: finite(event.timeStamp),
      ...stamp(), media: mediaState(video),
    };
    // Defer the DOM observation rather than intercepting or invoking any application listener.
    // Native listener registration order remains an instrumentation limit.
    queueMicrotask(() => {
      row.queued = {...state(), dispatchComplete: event.eventPhase === Event.NONE};
      keep(events, row);
      publish();
    });
  };
  const discover = () => {
    if (!document.documentElement) return;
    if (!output) {
      output = document.createElement('output');
      output.id = 'd29-scheduling-output';
      output.hidden = true;
      document.documentElement.append(output);
    }
    selected = document.querySelector('#player-slot video');
    if (selected && !attached.has(selected)) {
      const video = selected;
      attached.add(video);
      for (const name of ['timeupdate', 'play', 'playing', 'seeking', 'seeked', 'pause', 'ended',
        'waiting', 'stalled', 'ratechange']) {
        video.addEventListener(name, event => record('media', event, video), {passive: true});
      }
      publish();
    }
  };
  for (const name of ['visibilitychange', 'freeze', 'resume']) {
    document.addEventListener(name, event => record('document', event), {passive: true});
  }
  for (const name of ['focus', 'blur', 'pageshow', 'pagehide']) {
    window.addEventListener(name, event => record('window', event), {passive: true});
  }
  const observer = new MutationObserver(discover);
  observer.observe(document, {childList: true, subtree: true});
  // At most one scheduled heartbeat per second; event observations do not drive media or app renders.
  const tick = setInterval(() => { discover(); keep(heartbeats, state()); publish(); }, 1000);
  window.addEventListener('pagehide', () => { clearInterval(tick); observer.disconnect(); }, {once: true});
  discover();
  publish();
})();
