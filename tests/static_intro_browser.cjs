'use strict';
// Record the actual canvas while Home starts, even if the page finishes loading after the intro.
const test = require('node:test');
const assert = require('node:assert/strict');
const {launch, chrome} = require('./sheet_browser.js');

for (const width of [390, 1920]) {
  test('cold launch renders the mark above Home at ' + width, {skip: !chrome()}, async () => {
    const b = await launch({viewport:{width, height:width === 390 ? 844 : 1080}, mobile:width === 390,
      answers:{'/api/library':{items:[], total:0, page:1, page_size:100},
        '/api/entertainment/recommendations':{hero:null, for_you:[], explore:[]}}});
    try {
      await b.send('Emulation.setEmulatedMedia', {features:[{name:'prefers-reduced-motion', value:'no-preference'}]});
      await b.send('Page.addScriptToEvaluateOnNewDocument', {source: `(() => {
        // Observe the browser's real resize sequence without triggering extra layout.
        window.signalSizes = [];
        addEventListener('resize', () => {
          const canvas = document.querySelector('body > canvas[aria-hidden="true"]');
          if (canvas && canvas.style.zIndex === '2147483646') {
            window.signalSizes.push([innerWidth, innerHeight, canvas.width, canvas.height]);
          }
        });
        const fill = CanvasRenderingContext2D.prototype.fill;
        CanvasRenderingContext2D.prototype.fill = function(...args) {
          const result = fill.apply(this, args);
          const canvas = this.canvas;
          if (args[0] instanceof Path2D && canvas.isConnected && canvas.style.zIndex === '2147483646' && !window.signalPaint) {
            const {width:w, height:h} = canvas;
            const pixels = this.getImageData(0, Math.floor(h/2)-1, w, 2).data;
            if (pixels.some((v, i) => i%4 === 0 && v > 190)) {
              window.signalPaint = {pointer:getComputedStyle(canvas).pointerEvents, width:w};
              window.signalCanvas = canvas;
            }
          }
          return result;
        };
      })()`});
      await b.open();
      await b.waitFor(() => window.signalPaint && !window.signalCanvas.isConnected, {what:'painted intro dismissed'});
      assert.deepEqual(await b.evaluate(() => window.signalPaint), {pointer:'none', width:Math.min(width, 1536)});
      const sizes = await b.evaluate(() => window.signalSizes);
      if (sizes.length) console.log('Launch viewport and canvas sizes during resize', sizes);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}
