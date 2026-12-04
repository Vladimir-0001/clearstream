#!/usr/bin/env python3
"""Emit the browser-side probe used by docs/days/archive/day29/day29-jellyfin-streaming-comparison.md.

Run `python3 scripts/jellyfin-ab.py SELECTOR`, evaluate its output in the prepared
page, then click the selected normal Play button with browser automation. Read
window.__ab after status becomes done/timeout. Does not navigate, sign in, change
server settings, suppress failures, or send any result over the network.
"""

import argparse
import json

PROBE = r"""(() => {
  if (window.__abCleanup) window.__abCleanup();
  const selector = SELECTOR;
  const out = window.__ab = {status:'armed', ua:navigator.userAgent,
    viewport:[innerWidth,innerHeight], visibility:document.visibilityState,
    clicked:null, first:null, seek:null, frames:0, events:[], gaps:[], errors:[]};
  let video, lastFrame, timeout, watchTimer, closed=false, observer;
  const registered = new WeakSet(), disposers=[];
  function on(el, name, fn, options) {
    el.addEventListener(name,fn,options);
    disposers.push(() => el.removeEventListener(name,fn,options));
  }
  function finish(status) {
    if (closed) return;
    closed=true; out.status=status; out.end=performance.now();
    out.mediaTime=video?.currentTime;
    const quality=video?.getVideoPlaybackQuality?.();
    out.quality=quality ? {total:quality.totalVideoFrames, dropped:quality.droppedVideoFrames} : null;
    out.videoRect=video?.getBoundingClientRect().toJSON();
    out.resources=performance.getEntriesByType('resource')
      .filter(r=>r.startTime>=out.clicked)
      .map(r=>({path:new URL(r.name).pathname, initiator:r.initiatorType,
        duration:r.duration, transferSize:r.transferSize,
        encodedBodySize:r.encodedBodySize}));
    out.sourcePath=video?.currentSrc ? new URL(video.currentSrc).pathname : null;
    video?.pause(); cleanup();
  }
  function cleanup() {
    clearTimeout(timeout); clearTimeout(watchTimer); observer?.disconnect();
    for (const dispose of disposers) dispose();
  }
  window.__abCleanup=cleanup;
  function attach(v) {
    if (registered.has(v)) return; registered.add(v);
    if (!v.requestVideoFrameCallback) {out.errors.push('rVFC unavailable'); finish('unsupported'); return;}
    for (const name of ['playing','waiting','stalled','seeking','seeked','pause','error','ended']) {
      on(v,name,()=> {if(out.clicked!==null && !closed) out.events.push({event:name,
        ms:performance.now()-out.clicked, mediaTime:v.currentTime,
        error:v.error?.code || null});});
    }
    function frame(now, meta) {
      if(closed) return;
      if(out.clicked!==null && !v.paused) {
        video=v; out.frames++;
        if(out.first===null) {
          out.first={ms:performance.now()-out.clicked, callbackNow:now,
            expectedDisplayTime:meta.expectedDisplayTime, mediaTime:meta.mediaTime,
            presentedFrames:meta.presentedFrames};
          out.status='watching';
          watchTimer=setTimeout(()=> {
            out.watchEnd=performance.now(); out.watchMediaTime=v.currentTime;
            out.seek={target:45, started:performance.now(), first:null, second:null};
            out.status='seeking'; v.currentTime=45;
          },30000);
        }
        if(lastFrame && !out.seek && now-lastFrame>250)
          out.gaps.push({ms:now-lastFrame,at:now-out.clicked});
        lastFrame=now;
        if(out.seek && meta.mediaTime>=44.95) {
          if(!out.seek.first) out.seek.first={ms:performance.now()-out.seek.started,mediaTime:meta.mediaTime};
          else if(meta.mediaTime>out.seek.first.mediaTime) {
            out.seek.second={ms:performance.now()-out.seek.started,mediaTime:meta.mediaTime};
            finish('done'); return;
          }
        }
      }
      v.requestVideoFrameCallback(frame);
    }
    v.requestVideoFrameCallback(frame);
  }
  observer=new MutationObserver(()=>document.querySelectorAll('video').forEach(attach));
  observer.observe(document.documentElement,{childList:true,subtree:true});
  document.querySelectorAll('video').forEach(attach);
  on(document,'click',e=> {
    if(out.clicked===null && e.target.closest(selector)) {
      out.clicked=performance.now(); out.trusted=e.isTrusted;
      out.status='starting'; performance.clearResourceTimings();
      timeout=setTimeout(()=>finish('timeout'),60000);
    }
  },true);
  return {status:out.status, selector, matches:document.querySelectorAll(selector).length};
})()
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("selector", help="CSS selector for the visible normal Play button")
    args = parser.parse_args()
    print(PROBE.replace("SELECTOR", json.dumps(args.selector)))


if __name__ == "__main__":
    main()
