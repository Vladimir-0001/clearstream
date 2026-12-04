"""Optional real-browser CSP regression: python3 test/csp_layout.py.
Requires Python Playwright and its Chromium browser. No live requests or login.
"""
import json
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

mobile = Path(__file__).resolve().parents[1]
static = mobile.parent / 'app/static'
origin = 'https://clearstream.example:8451'  # day 31: any saved server's origin; no real one in the repository
bridge = subprocess.check_output([
    'node', '--import', 'tsx', '--input-type=module', '-e',
    'import {bridgeScript} from "./src/bridge.ts";'
    f' console.log(JSON.stringify(bridgeScript({json.dumps(origin)})));'
], cwd=mobile, text=True)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 390, 'height': 844})
    def route(request):
        path = urlparse(request.request.url).path
        if path == '/':
            request.fulfill(body=(static / 'index.html').read_text(), content_type='text/html', headers={
                'Content-Security-Policy': "default-src 'self'; style-src 'self'; script-src 'self'"
            })
        elif path.startswith('/static/') and path.endswith('.css'):
            request.fulfill(body=(static / Path(path).name).read_text(), content_type='text/css')
        else:
            request.abort()
    page.route('**/*', route)
    page.goto(origin + '/', wait_until='load')
    page.evaluate("document.getElementById('tabbar').hidden=false;document.getElementById('appbar').hidden=false;window.ReactNativeWebView={postMessage:()=>{}}")
    display = lambda selector: page.locator(selector).evaluate('(e)=>getComputedStyle(e).display')
    before = display('#tabbar')
    page.evaluate("const s=document.createElement('style');s.textContent='#tabbar {display:none!important}';document.head.append(s)")
    assert display('#tabbar') == before and before != 'none', 'Old style injection must reproduce CSP failure'
    page.evaluate(json.loads(bridge))
    for selector in ['#tabbar', '#appbar .primary-nav', '#account-menu a[href="#/downloads"]', '#account-menu .menu-status']:
        assert display(selector) == 'none', selector
    assert page.locator('#main').evaluate('(e)=>getComputedStyle(e).paddingBottom') == '16px'
    assert display('#global-search') == 'flex'
    assert page.evaluate('window.__clearViewPresentation') is True
    assert page.locator('#appbar').evaluate('(e)=>getComputedStyle(e).height') == '56px'
    assert display('#appbar .brand') == 'flex'
    assert display('#logout-btn') != 'none'
    print('PASS: 390px strict CSP reproduces old failure; CSSOM cleanup hides duplicates, keeps search/account actions.')
    browser.close()
