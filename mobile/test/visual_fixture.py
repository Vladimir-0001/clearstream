"""Actual web renderer, synthetic APIs; screenshots exclude native chrome.
Requires Python Playwright/Chromium. Public artwork cache/output: /tmp.
No requests reach NAS; no credentials or user data used.
"""
import json, subprocess, urllib.request
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import expect, sync_playwright
mobile=Path(__file__).resolve().parents[1]
static=mobile.parent/'app/static'
out=Path('/tmp/clearview-visual');out.mkdir(exist_ok=True)
bridge=json.loads(subprocess.check_output(['node','--import','tsx','--input-type=module','-e','import {bridgeScript} from "./src/bridge.ts";import {SERVERS} from "./src/navigation.ts";console.log(JSON.stringify(bridgeScript(SERVERS.main)))'],cwd=mobile,text=True))
films=[('tt0816692','Interstellar',2014),('tt1375666','Inception',2010),('tt1160419','Dune',2021),('tt8100017','Glass Meridian',1982)]
series=[('tt8100002','Larkspur',2018),('tt8100009','Hallowmark',2022)]
for ident,_,_ in films+series:
 for kind in ['poster','background']:
  dest=out/f'{ident}-{kind}.jpg'
  if not dest.exists(): urllib.request.urlretrieve(f'https://images.metahub.space/{kind}/medium/{ident}/img',dest)
def title(t,kind):
 ident,name,year=t
 return dict(id=ident,title=name,kind=kind,year=year,rating=8.7,runtime="169 min",genres=['Sci-Fi','Drama'],poster=f'/fixture/{ident}-poster.jpg',backdrop=f'/fixture/{ident}-background.jpg',description='A team of astronauts travels beyond our galaxy to discover whether mankind has a future among the stars.')
movies=[title(t,'movie') for t in films];shows=[title(t,'series') for t in series]
playback=[dict(position=1200,duration=2400,display=dict(title=t['title'],kind='series',subtitle='S2 · E2'),media=dict(id=i+1,title=t['title'],kind='video',has_poster=False,mtime=1,size=1000,mime='video/mp4')) for i,t in enumerate(shows)]
with sync_playwright() as p:
 browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=390,height=730),device_scale_factor=2)
 empty_catalog=False
 hidden_picks=set()
 pick_cycle=0
 mutations=[]
 def route(r):
  u=urlparse(r.request.url);path=u.path
  global pick_cycle
  if r.request.method != "GET": mutations.append((r.request.method,path))
  if path=='/': r.fulfill(body=(static/'index.html').read_text(),content_type='text/html',headers={'Content-Security-Policy':"default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:"})
  elif path.startswith('/static/') and Path(path).name in ['base.css','styles.css','app.js']: r.fulfill(path=str(static/Path(path).name),content_type='text/javascript' if path.endswith('.js') else 'text/css')
  elif path.startswith('/fixture/'): r.fulfill(path=str(out/Path(path).name),content_type='image/jpeg')
  elif '/thumbnail' in path: r.fulfill(path=str(out/f'{series[int(path.split("/")[3])-1][0]}-background.jpg'),content_type='image/jpeg')
  elif path.startswith('/api/'):
   data={}
   if path=='/api/auth/session': data=dict(authenticated=True,csrf_token='fixture',username='demo',admin=False)
   elif path=='/api/entertainment/catalog': data=dict(items=[] if empty_catalog else shows if 'kind=series' in u.query else movies,total=4,errors=[],has_more=False)
   elif path.startswith('/api/entertainment/recommendations/dismiss/'):
    identity=path.rsplit('/',1)[-1]
    if r.request.method=='PUT': hidden_picks.add(identity)
    elif r.request.method=='DELETE': hidden_picks.discard(identity)
   elif path.startswith('/api/entertainment/recommendations'):
    if path.endswith('/refresh'): pick_cycle+=1
    available=[] if empty_catalog else [t for t in movies+shows if t['id'] not in hidden_picks]
    if available:
     index=pick_cycle%len(available)
     available=available[index:]+available[:index]
    data=dict(hero=available[0] if available else None,for_you=available[1:4],explore=available[4:],because=None,stale=False)
   elif path=='/api/entertainment/watchlist': data=[]
   elif path=='/api/playback': data=playback
   r.fulfill(json=data)
  else: r.abort()
 page.route('**/*',route)
 page.goto('https://fixture.invalid/#/home',wait_until='networkidle')
 page.evaluate('window.bridgeMessages=[];window.ReactNativeWebView={postMessage:(s)=>window.bridgeMessages.push(JSON.parse(s))}')
 page.evaluate(bridge.replace('https://nas.example.ts.net:8451','https://fixture.invalid'))
 page.wait_for_timeout(800)
 assert page.locator(".brand-name").inner_text()=="Clearstream"
 assert page.locator(".brand-wordmark").bounding_box()["height"]==18
 for width in [320,390,430]:
  page.set_viewport_size(dict(width=width,height=730));page.screenshot(path=str(out/f'home-{width}.png'))
  assert page.locator('.brand-wordmark').is_visible()
  assert page.locator('.hero-title').is_visible()
  assert page.locator('.hero-title').bounding_box()['y']>56
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  assert page.locator('#continue-shelf .play-overlay').first.evaluate('(e)=>getComputedStyle(e).opacity')=='1'
  assert page.locator('#home-hero .btn-primary').inner_text().strip()=='More info'
  assert page.locator('#tabbar').evaluate('(e)=>getComputedStyle(e).display')=='none'
 original=page.locator('.hero-title').inner_text()
 page.locator('#new-picks').click()
 expect(page.locator(".hero-title")).not_to_have_text(original)
 dismissed=page.locator('.hero-title').inner_text()
 page.locator('.hero-dismiss').click()
 expect(page.locator(".hero-title")).not_to_have_text(dismissed)
 page.get_by_role('button',name='Undo',exact=True).click()
 expect(page.locator(".hero-title")).to_have_text(dismissed)
 assert not hidden_picks
 for width in [320,390,430]:
  page.set_viewport_size(dict(width=width,height=730))
  for title_text in ['The Assassination of Jesse James by the Coward Robert Ford','Supercalifragilisticexpialidocious']:
   page.locator('.hero-title').evaluate('(e,t)=>e.textContent=t',title_text)
   hero=page.locator('#home-hero').bounding_box()
   title_box=page.locator('.hero-title').bounding_box()
   for button in page.locator('.hero-actions .btn').all():
    box=button.bounding_box()
    assert box['x']>=hero['x'] and box['x']+box['width']<=hero['x']+hero['width'], box
    assert box['y']>=title_box['y']+title_box['height'], box
    assert box['y']+box['height']<=hero['y']+hero['height'], box
    assert button.evaluate('(e)=>e.scrollWidth<=e.clientWidth')
 page.screenshot(path=str(out/'long-title.png'))
 page.set_viewport_size(dict(width=390,height=730))
 search=page.locator('#global-search input')
 search.fill('Dune'); search.press('Enter')
 page.wait_for_url('**/#/movies?q=Dune')
 page.locator('#browse-grid .card').first.wait_for()
 page.evaluate("window.__clearView.navigate('series')")
 page.wait_for_url('**/#/series?q=Dune')
 assert search.input_value()=='Dune'
 page.locator('#browse-grid .card').first.wait_for()
 page.evaluate("window.__clearView.navigate('movies')")
 page.wait_for_url('**/#/movies?q=Dune')
 assert search.input_value()=='Dune'
 search.focus()
 page.screenshot(path=str(out/'search-390.png'))
 assert page.locator('#global-search').bounding_box()['width']>200
 page.evaluate('history.go(-3)')
 page.wait_for_url('**/#/home')
 page.wait_for_function('window.bridgeMessages.at(-1).canBack===false')
 page.evaluate('history.forward()')
 page.wait_for_url('**/#/movies?q=Dune')
 page.wait_for_function('window.bridgeMessages.at(-1).canBack===true')
 page.evaluate("window.__clearView.navigate('library')")
 page.wait_for_url('**/#/library')
 page.reload(wait_until='networkidle')
 page.evaluate('window.bridgeMessages=[];window.ReactNativeWebView={postMessage:(s)=>window.bridgeMessages.push(JSON.parse(s))}')
 page.evaluate(bridge.replace('https://nas.example.ts.net:8451','https://fixture.invalid'))
 page.wait_for_function('window.bridgeMessages.at(-1).canBack===true')
 page.evaluate('history.back()')
 page.wait_for_url('**/#/movies?q=Dune')
 page.evaluate('window.__clearView.back()')
 page.wait_for_url('**/#/home')
 page.wait_for_function('window.bridgeMessages.at(-1).canBack===false')
 empty_catalog=True
 page.reload(wait_until='networkidle')
 page.evaluate('window.ReactNativeWebView={postMessage:()=>{}}')
 page.evaluate(bridge.replace('https://nas.example.ts.net:8451','https://fixture.invalid'))
 page.set_viewport_size(dict(width=320,height=730))
 action=page.locator('#home-hero .hero-actions .btn')
 assert action.inner_text().strip()=='Open library'
 assert action.evaluate('(e)=>e.scrollWidth<=e.clientWidth')
 assert action.bounding_box()['width']>200
 page.screenshot(path=str(out/'empty-320.png'))
 assert all(path.startswith('/api/entertainment/recommendations/') for _,path in mutations), mutations
 print(f'PASS: actual renderer, synthetic APIs, strict CSP at 390/430px. WebView screenshots: {out}')
 browser.close()
