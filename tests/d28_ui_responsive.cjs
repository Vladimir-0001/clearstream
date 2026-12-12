'use strict';
// Real openPlayer controls, all optional actions enabled in a layout fixture. Playwright supplies real fine/coarse
// pointer contexts; this is geometry/accessibility coverage, not a visual score or a real-media playback test.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { player } = require('./player_harness.js');
const chrome = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1248/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome')].find(p => p && fs.existsSync(p));
const esc = s => String(s).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');
const byClass = (t, cls) => t.elements.find(e => String(e.attrs.class ?? '').split(' ').includes(cls));
function html(node, options = false) {
  if (node == null) return '';
  if (typeof node !== 'object') return esc(node);
  if (node.tag === 'svg') return '<svg class="icon" aria-hidden="true"></svg>'; // harness icon(), with the real icon class
  const attrs = Object.entries(node.attrs).filter(([k, v]) => !k.startsWith('on') && v != null && v !== false
    && !(options && node.tag === 'button' && ['hidden', 'disabled'].includes(k)))
    .map(([k, v]) => ` ${k}="${esc(v)}"`).join('');
  return `<${node.tag}${attrs}>${node.kids.map(k => html(k, options)).join('')}</${node.tag}>`;
}

test('all player actions fit and remain distinct at 320/390/844/1440, with fine/coarse pointers and audio/video',
  { skip: !chrome && 'no Chromium' }, async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-ui-responsive-'));
    try {
      for (const kind of ['video', 'audio']) {
        const t = player({ item: { id: 1, title: 'Layout fixture', kind, mtime: 1 },
          info: { audio: [{ codec: 'aac', channels: 2 }, { codec: 'aac', channels: 2, language: 'fr' }] } });
        t.ctx.document.fullscreenEnabled = true;
        t.$('.player-frame').requestFullscreen = () => {};
        await t.open(); await t.answer();
        const controls = byClass(t, 'player-controls');
        // Preserve menus' hidden state; expose only capability-gated action buttons for this worst-case fixture.
        for (const group of ['player-options', 'player-advanced']) for (const button of byClass(t, group).children) {
          if (button.tag === 'button') { delete button.attrs.hidden; delete button.attrs.disabled; }
        }
        const resume = byClass(t, 'player-resumed'); delete resume.attrs.hidden; resume.children[0].textContent = 'Resumed at 10:22:23';
        const css = ['base.css', 'styles.css'].map(p => `<link rel="stylesheet" href="${path.resolve('app/static', p)}">`).join('');
        fs.writeFileSync(path.join(dir, `${kind}.html`), `<!doctype html><meta name="viewport" content="width=device-width">${css}
          <dialog class="player" open><div class="player-frame"><div tabindex="-1" class="player-stage is-active is-paused ${kind === 'audio' ? 'is-audio' : ''}">
          ${html(byClass(t, 'player-center'))}${html(controls)}</div></div></dialog><script>
          const stage=document.querySelector('.player-stage'), controls=document.querySelector('.player-controls');
          new ResizeObserver(()=>stage.style.setProperty('--player-controls-h',controls.offsetHeight+'px')).observe(controls,{box:"border-box"});
          </script>`);
      }
      const result = JSON.parse(execFileSync('python3', ['-c', String.raw`
import json,sys
from pathlib import Path
from playwright.sync_api import sync_playwright
results=[]
measure='''() => {
       const visible = x => x.getBoundingClientRect().width > 0 && getComputedStyle(x).visibility !== 'hidden';
       const nodes=[...document.querySelectorAll('.player-controls button,.player-controls input,.player-center button,.player-resumed')].filter(visible);
       const boxes=nodes.map(x=>({label:x.getAttribute('aria-label') || x.textContent, ...x.getBoundingClientRect().toJSON()}));
       const outside=boxes.filter(r=>r.left < -1 || r.right > innerWidth+1 || r.top < -1 || r.bottom > innerHeight+1);
       const overlap=[];
       boxes.forEach((a,i)=>boxes.slice(i+1).forEach(b=>{if(!((a.label==='Start over' && b.label?.startsWith('Resumed')) || (b.label==='Start over' && a.label?.startsWith('Resumed'))) && Math.min(a.right,b.right)-Math.max(a.left,b.left)>2 && Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>2)overlap.push([a.label,b.label]);}));
       const menus=[...document.querySelectorAll('.player-menu')].map(m=>{m.hidden=false;const r=m.getBoundingClientRect();m.hidden=true;return {name:m.getAttribute('aria-label'),max:getComputedStyle(m).maxHeight,controls:document.querySelector('.player-controls').offsetHeight,measured:document.querySelector('.player-stage').style.getPropertyValue('--player-controls-h'),...r.toJSON(),fit:r.top>=-1 && r.left>=-1 && r.right<=innerWidth+1 && r.bottom<=innerHeight+1};});
       nodes.forEach(x=>x.focus());
       return {center:[...document.querySelectorAll('.player-center button')].filter(visible).map(x=>({width:x.getBoundingClientRect().width,label:x.getAttribute('aria-label')})),tools:[...document.querySelectorAll('.player-options button')].filter(visible).map(x=>({name:x.getAttribute('aria-label'),label:x.textContent.trim()||getComputedStyle(x,'::after').content,spill:[...x.querySelectorAll('span')].some(s=>s.scrollWidth>s.clientWidth+1)})),boxes,coarse:matchMedia('(pointer:coarse)').matches,hover:matchMedia('(hover:hover)').matches,touch:navigator.maxTouchPoints,outside,overlap,menus,actions:boxes.map(r=>r.label)};
     }'''
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=sys.argv[1],headless=True,args=['--no-sandbox'])
 for kind in ['video','audio']:
  for coarse in [False,True]:
   for width,height in [(320,640),(390,844),(844,390),(1440,900)]:
    c=b.new_context(viewport={'width':width,'height':height},has_touch=coarse,is_mobile=coarse)
    page=c.new_page();page.goto(Path(sys.argv[2],kind+'.html').as_uri())
    for resumed,padding in [(True,0),(False,0),(True,34),(False,34)]:
     page.locator('.player-stage').focus()
     page.locator('.player-resumed').evaluate('(x,hidden)=>x.hidden=hidden',not resumed)
     page.locator('.player-controls').evaluate('(x,p)=>x.style.paddingBottom=p+"px"',max(10,padding))
     page.wait_for_function("()=>document.querySelector('.player-stage').style.getPropertyValue('--player-controls-h')===document.querySelector('.player-controls').offsetHeight+'px'",timeout=10000)
     result=page.evaluate(measure)
     if not coarse:
      page.locator('.player-sound button').focus();page.wait_for_timeout(80)
      result['volumeFocused']=page.evaluate(measure)
      page.locator('.player-sound button').focus();page.keyboard.press('Tab')
      result['tabVolume']=page.locator(':focus').get_attribute('class')=='player-volume'
     results.append({'kind':kind,'width':width,'height':height,'expectedCoarse':coarse,'resumed':resumed,'safeAreaFixture':padding,**result})
    c.close()
 b.close()
print(json.dumps(results))`, chrome, dir], { encoding: 'utf8', timeout: 120000 }));
      if (process.env.D28_LAYOUT_OUT) fs.writeFileSync(process.env.D28_LAYOUT_OUT, JSON.stringify(result, null, 2));
      assert.equal(result.length, 64);
      for (const r of result) {
        const where = `${r.kind} ${r.width}x${r.height} ${r.expectedCoarse ? 'coarse' : 'fine'} resume=${r.resumed} inset=${r.safeAreaFixture}`;
        assert.equal(r.coarse, r.expectedCoarse, where + ' pointer provenance');
        assert.equal(r.hover, !r.expectedCoarse, where + ' hover provenance');
        assert.deepEqual(r.outside, [], where + ' clipped controls');
        assert.deepEqual(r.overlap, [], where + ' overlapping targets');
        assert.ok(r.menus.every(m=>m.fit), where + ' menus fit: ' + JSON.stringify(r.menus.filter(m=>!m.fit)));
        assert.equal(r.center.length, r.kind === 'video' ? 3 : 0, where + ' central video transport');
        if (r.kind === 'video') assert.equal(r.center[1].width, 76, where + ' primary Play target');
        assert.ok(r.tools.every(t => t.label && t.label !== 'none' && !t.spill), where + ' visible tool labels');
        for (const name of ['Seek', 'Back 10 seconds', 'Forward 10 seconds', 'Mute', 'Options', 'Next episode'])
          assert.ok(r.actions.includes(name), where + ' keeps ' + name);
        assert.ok(r.actions.some(n => n?.startsWith('Subtitles')), where + ' subtitles reachable');
        if (r.kind === 'video') assert.ok(r.actions.includes('Full screen'), where + ' full screen reachable');
        if (r.expectedCoarse || r.width < 768) assert.ok(!r.actions.includes('Volume'), where + ' volume quiet by default');
        else assert.ok(r.actions.includes('Volume'), where + ' desktop split bar keeps volume visible');
        assert.ok(!r.actions.includes('Playback speed 1x'), where + ' advanced actions belong in Options');
        if (!r.expectedCoarse) {
          const v = r.volumeFocused;
          assert.ok(v.actions.includes('Volume') && r.tabVolume, where + ' Sound focus then Tab reaches Volume');
          assert.deepEqual(v.outside, [], where + ' expanded Sound bounds');
          assert.deepEqual(v.overlap, [], where + ' expanded Sound intersects no primary or seek target');
          const sound = x => x.boxes.find(b=>b.label==='Mute');
          assert.ok(Math.abs(sound(v).top-sound(r).top)<1, where + ' Sound stays anchored during reveal');
        }
      }
    } finally { fs.rmSync(dir, { recursive: true, force: true }); }
  });

// Caption clearance follows the same live control height used by openPlayer's ResizeObserver. A fixed 108px
// landscape offset overlapped Seek after the Options hierarchy wrapped; this tests real browser geometry.
test('subtitles clear the actual controls, including a resume notice and safe-area padding',
  { skip: !chrome && 'no Chromium' }, async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-subtitle-clearance-'));
    try {
      const t = player({ info: { audio: [{ codec: 'aac', language: 'en' }, { codec: 'aac', language: 'fr' }] } });
      await t.open(); await t.answer();
      const controls = byClass(t, 'player-controls');
      const resume = byClass(t, 'player-resumed'); delete resume.attrs.hidden;
      const css = ['base.css', 'styles.css'].map(name => `<link rel="stylesheet" href="${path.resolve(name === 'styles.css' && process.env.D28_SUBTITLE_CSS || path.join('app/static', name))}">`).join('');
      fs.writeFileSync(path.join(dir, 'captions.html'), `<!doctype html><meta name="viewport" content="width=device-width">${css}
        <dialog class="player" open><div class="player-frame"><div class="player-stage is-active is-paused">
        <div class="player-subs"><span>A short line of dialogue.</span><span>A second line stays readable.</span></div>
        ${html(controls)}</div></div></dialog><script>
        const stage=document.querySelector('.player-stage'),controls=document.querySelector('.player-controls');
        new ResizeObserver(()=>stage.style.setProperty('--player-controls-h',controls.offsetHeight+'px')).observe(controls,{box:'border-box'});
        </script>`);
      const result = JSON.parse(execFileSync('python3', ['-B', '-c', String.raw`
import json,sys
from pathlib import Path
from playwright.sync_api import sync_playwright
out=[]
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=sys.argv[1],headless=True,args=['--no-sandbox'])
 for width,height in [(320,640),(390,844),(844,390),(1440,900)]:
  c=b.new_context(viewport={'width':width,'height':height});page=c.new_page();page.goto(Path(sys.argv[2],'captions.html').as_uri())
  for padding in [10,34]:
   page.locator('.player-controls').evaluate('(e,p)=>e.style.paddingBottom=p+"px"',padding)
   # Day 34: until the observer has the controls' height now; a fixed 250 ms lost under the suite's parallel load
   page.wait_for_function("()=>document.querySelector('.player-stage').style.getPropertyValue('--player-controls-h')===document.querySelector('.player-controls').offsetHeight+'px'",timeout=10000)
   out.append(page.evaluate('''() => {
    const s=document.querySelector('.player-subs'),r=s.getBoundingClientRect(),cs=getComputedStyle(s);
    const controls=[...document.querySelectorAll('.player-controls button,.player-controls input')].filter(e=>e.getBoundingClientRect().width && getComputedStyle(e).visibility!=='hidden').map(e=>({label:e.getAttribute('aria-label'),...e.getBoundingClientRect().toJSON()}));
    return {viewport:[innerWidth,innerHeight],height:document.querySelector('.player-stage').style.getPropertyValue('--player-controls-h'),weight:cs.fontWeight,outside:r.top<0||r.bottom>innerHeight||r.left<0||r.right>innerWidth,overlap:controls.filter(b=>Math.min(r.right,b.right)-Math.max(r.left,b.left)>1 && Math.min(r.bottom,b.bottom)-Math.max(r.top,b.top)>1).map(b=>b.label)};
   }'''))
  c.close()
 b.close()
print(json.dumps(out))`, chrome, dir], { encoding: 'utf8', timeout: 60000 }));
      assert.equal(result.length, 8);
      for (const r of result) {
        assert.match(r.height, /^[1-9]\d*px$/, 'measured controls, not a guessed caption offset');
        assert.equal(r.weight, '500', JSON.stringify(r));
        assert.equal(r.outside, false, JSON.stringify(r));
        assert.deepEqual(r.overlap, [], JSON.stringify(r));
      }
    } finally { fs.rmSync(dir, { recursive: true, force: true }); }
  });
