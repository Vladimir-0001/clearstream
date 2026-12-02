#!/usr/bin/env python3
"""Emit a local browser probe; no network, credentials, or product-specific hooks.

Arm in the ready item page, click its normal Play control, then read window.__ossAB.
Use the same selector/probe parameters and browser policy for each product.
"""
import argparse
import json
import subprocess

PROBE = r"""(() => {
  window.__ossABCleanup?.();
  const cfg = CONFIG;
  const out = window.__ossAB = {status:'armed', protocol:1,
    ua:navigator.userAgent, viewport:[innerWidth,innerHeight],
    visibility:document.visibilityState, config:cfg, trusted:null,
    firstMs:null, seekFirstMs:null, seekAdvancingMs:null,
    frames:0, gaps:[], events:[], errors:[], waitingMs:0, watchMs:null};
  const dispose=[], attached=new WeakSet();
  let closed=false, clicked=null, video=null, last=null, firstAt=null,
    seekAt=null, seekMedia=null, waitingAt=null, timeout=null, watch=null;
  const frames=new Map();
  function listen(el,name,fn,capture=false) {
    el.addEventListener(name,fn,capture);
    dispose.push(()=>el.removeEventListener(name,fn,capture));
  }
  function cleanup() {
    clearTimeout(timeout); clearTimeout(watch); observer.disconnect();
    frames.forEach((id,v)=>v.cancelVideoFrameCallback(id)); frames.clear();
    dispose.forEach(fn=>fn());
  }
  function finish(status) {
    if(closed) return; closed=true;
    out.status=status;
    out.elapsedMs=clicked===null ? null : performance.now()-clicked;
    out.mediaTime=video?.currentTime ?? null;
    const q=video?.getVideoPlaybackQuality?.();
    out.quality=q ? {total:q.totalVideoFrames,dropped:q.droppedVideoFrames} : null;
    video?.pause(); cleanup();
  }
  window.__ossABCleanup=()=>finish('cancelled');
  function attach(v) {
    if(attached.has(v)) return; attached.add(v);
    if(!v.requestVideoFrameCallback || !v.cancelVideoFrameCallback) {
      out.errors.push('Video frame callbacks unavailable'); finish('unsupported'); return;
    }
    for(const event of ['playing','waiting','stalled','seeking','seeked','error','ended']) {
      listen(v,event,()=>{
        if(clicked===null || closed) return;
        out.events.push({event,ms:performance.now()-clicked,mediaTime:v.currentTime});
        if(event==='error') {out.errors.push('media error '+v.error?.code); finish('error');}
        if(event==='ended') finish('ended-before-completion');
        if(firstAt!==null && seekAt===null) {
          if(event==='waiting' && waitingAt===null) waitingAt=performance.now();
          if(event==='playing' && waitingAt!==null) {
            out.waitingMs+=performance.now()-waitingAt; waitingAt=null;
          }
        }
      });
    }
    function frame(now,meta) {
      frames.delete(v);
      if(closed) return;
      if(clicked!==null && !v.paused) {
        if(video && video!==v) {out.errors.push('Multiple playing video elements');finish('invalid');return;}
        video=v; out.frames++;
        if(firstAt===null) {
          firstAt=performance.now(); out.firstMs=firstAt-clicked;
          out.firstMediaTime=meta.mediaTime; out.status='watching';
          watch=setTimeout(()=>{
            const end=performance.now(); out.watchMs=end-firstAt;
            if(waitingAt!==null) out.waitingMs+=end-waitingAt;
            out.watchMediaAdvance=v.currentTime-out.firstMediaTime;
            seekAt=end; out.status='seeking';
            if(!Number.isFinite(v.duration) || v.duration<=cfg.seek+1) {
              out.errors.push('Seek target outside known duration');finish('invalid');return;
            }
            v.currentTime=cfg.seek;
          },cfg.watch*1000);
        }
        if(last!==null && seekAt===null && now-last>cfg.gap)
          out.gaps.push({ms:now-last,atMs:now-clicked});
        last=now;
        if(seekAt!==null && meta.mediaTime>=cfg.seek-0.05 && meta.mediaTime<=cfg.seek+2) {
          if(seekMedia===null) {seekMedia=meta.mediaTime;out.seekFirstMs=performance.now()-seekAt;}
          else if(meta.mediaTime>seekMedia) {out.seekAdvancingMs=performance.now()-seekAt;finish('done');return;}
        }
      }
      frames.set(v,v.requestVideoFrameCallback(frame));
    }
    frames.set(v,v.requestVideoFrameCallback(frame));
  }
  const observer=new MutationObserver(()=>document.querySelectorAll('video').forEach(attach));
  observer.observe(document.documentElement,{subtree:true,childList:true});
  listen(document,'visibilitychange',()=>{
    if(clicked!==null && document.visibilityState!=='visible') {
      out.errors.push('Page hidden during trial');finish('invalid');
    }
  });
  listen(document,'click',e=>{
    if(clicked!==null || !e.target.closest(cfg.selector)) return;
    clicked=performance.now(); out.utc=new Date().toISOString();out.trusted=e.isTrusted;
    if(!e.isTrusted || document.visibilityState!=='visible') {
      out.errors.push('Trusted visible click required');finish('invalid');return;
    }
    out.status='starting';timeout=setTimeout(()=>finish('timeout'),cfg.timeout*1000);
  },true);
  document.querySelectorAll('video').forEach(attach);
  return {status:out.status,matches:document.querySelectorAll(cfg.selector).length};
})()
"""


def emit(selector, watch=30, seek=45, timeout=60, gap=250):
    if not selector or not 1 <= watch <= 300 or not seek > watch + 1:
        raise ValueError('selector, watch >= 1, and seek > watch + 1 required')
    if timeout <= watch + 5 or gap <= 0:
        raise ValueError('timeout must exceed watch + 5; gap must be positive')
    return PROBE.replace('CONFIG', json.dumps(dict(selector=selector, watch=watch,
        seek=seek, timeout=timeout, gap=gap)), 1)


def self_test():
    """Exercise timeout, callback timing, cancellation and invalid-trial boundaries."""
    js = r"""
const vm=require('node:vm'), assert=require('node:assert/strict');
const probe=PROBE_JSON;
function rig() {
  let now=0,id=0, paused=false;
  const timers=new Map(), callbacks=new Map(), handlers=new Map();
  function target(name){return {addEventListener(e,f){handlers.set(name+e,f)},
    removeEventListener(e){handlers.delete(name+e)}};}
  const video=Object.assign(target('v'),{currentTime:0,duration:60,
    get paused(){return paused},pause(){paused=true},
    requestVideoFrameCallback(f){callbacks.set(++id,f);return id},
    cancelVideoFrameCallback(i){callbacks.delete(i)},
    getVideoPlaybackQuality(){return {totalVideoFrames:2,droppedVideoFrames:0}}});
  const document=Object.assign(target('d'),{visibilityState:'visible',documentElement:{},
    querySelectorAll:s=>s==='video'?[video]:[{}]});
  const context={window:{},document,navigator:{userAgent:'synthetic-test'},innerWidth:1280,
    innerHeight:800,performance:{now:()=>now},Date,
    MutationObserver:class{observe(){} disconnect(){}},
    setTimeout(f,ms){timers.set(++id,{f,ms});return id},clearTimeout:i=>timers.delete(i)};
  vm.runInNewContext(probe,context);
  return {out:context.window.__ossAB,callbacks,timers,handlers,document,
    click(trusted=true){handlers.get('dclick')({isTrusted:trusted,target:{closest:()=>true}})},
    frame(t,media){now=t;video.currentTime=media;const [key,fn]=callbacks.entries().next().value;
      callbacks.delete(key);fn(t,{mediaTime:media})},
    timer(ms,t){now=t;const [key,item]=[...timers].find(([,v])=>v.ms===ms);
      timers.delete(key);item.f()},
    cleanup:()=>context.window.__ossABCleanup()};
}
let r=rig();r.click();r.frame(20,0);r.frame(320,0.3);
assert.equal(r.out.firstMs,20);assert.equal(r.out.gaps.length,1);
r.timer(30000,30020);r.frame(30035,45);assert.equal(r.out.seekFirstMs,15);
r.frame(30075,45.04);assert.equal(r.out.seekAdvancingMs,55);
assert.equal(r.out.status,'done');assert.equal(r.callbacks.size,0);assert.equal(r.timers.size,0);
r=rig();r.click();r.timer(60000,60000);assert.equal(r.out.status,'timeout');
assert.equal(r.out.firstMs,null);assert.equal(r.callbacks.size,0);
r=rig();r.click(false);assert.equal(r.out.status,'invalid');
r=rig();r.click();r.document.visibilityState='hidden';r.handlers.get('dvisibilitychange')();
assert.equal(r.out.status,'invalid');
r=rig();r.cleanup();assert.equal(r.out.status,'cancelled');assert.equal(r.callbacks.size,0);
console.log('probe boundaries passed: completion, timeout, untrusted, hidden, cancellation');
""".replace('PROBE_JSON', json.dumps(emit('button.play')))
    subprocess.run(['node', '-e', js], check=True, timeout=10)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('selector', nargs='?')
    parser.add_argument('--watch', type=float, default=30)
    parser.add_argument('--seek', type=float, default=45)
    parser.add_argument('--timeout', type=float, default=60)
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
    elif args.selector:
        print(emit(args.selector, args.watch, args.seek, args.timeout))
    else:
        parser.error('selector or --self-test required')
