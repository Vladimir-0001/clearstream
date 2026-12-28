// Render the real sheet on a partly watched season. Only a started copy (RESUME_FROM, #298) earns a progress mark.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const id = 'tt8234657';
const episodes = Array.from({ length: 8 }, (_, i) => ({
  episode: i + 1, season: 1, title: 'On the far side of the mountain ' + (i + 1),
  overview: 'A family returns to the valley after a long winter.', released: '2020-03-01',
}));
const show = { id, title: 'The Long Way Home', kind: 'series', year: '2020', genres: ['Drama'], episodes };
const local = [750, 5, 2990, 0].map((position, i) => ({
  media: { id: 81 + i, title: episodes[i].title, kind: 'video', rel_path: 'episode' + i + '.mp4', size: 1e8, mtime: 1 },
  position, duration: 3000, season: 1, episodes: [i + 1],
}));
const answers = {
  ['/api/entertainment/title/series/' + id]: show,
  ['/api/entertainment/availability/series/' + id]: {
    partial: false, local, downloads: [], downloads_error: null,
    episodes: episodes.map((ep, i) => ({ ...ep, status: local[i] ? 'ready' : 'missing',
      media_ids: local[i] ? [local[i].media.id] : [] })),
    summary: { seasons: 1, ready: 4, downloading: 0, upcoming: 0, missing: 4, unknown: 0, total: 8 },
  },
};
for (const file of local) answers['/api/media/' + file.media.id + '/thumbnail'] =
  text('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="white"/></svg>', 'image/svg+xml');

for (const [width, height] of [[320, 568], [390, 844], [1440, 900]]) {
  test('Series at ' + width + ': only the saved episode carries its position over the still', { skip: !chrome() }, async () => {
    const b = await launch({ answers, viewport: { width, height }, mobile: width < 768 });
    try {
      await b.open('#/title/series/' + id);
      await b.waitFor(() => document.querySelectorAll('#title-dialog[open] .episode').length === 8);
      const settled = () => !document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity);
      await b.waitFor(settled);
      await b.evaluate(() => {
        const play = document.querySelector('.episode [data-ep-action]').getBoundingClientRect();
        document.querySelector('#title-dialog').scrollTop += play.top - innerHeight * .62;
      });
      await b.waitFor(() => document.querySelector('.episode .episode-thumb-img.is-loaded'));
      await b.waitFor(settled);
      const geometry = await b.evaluate(() => {
        const row = document.querySelector('.episode');
        const point = row.querySelector('.episode-thumb .episode-point');
        const fill = point.querySelector(':scope > span');
        const paint = getComputedStyle(fill);
        const rail = point.getBoundingClientRect();
        const bar = fill.getBoundingClientRect();
        const play = row.querySelector('[data-ep-action]');
        const r = play.getBoundingClientRect();
        const sheet = document.querySelector('#title-dialog');
        return {
          x: Math.round(bar.x + bar.width / 2), y: Math.round(bar.y + bar.height / 2),
          headings: ['#title-dialog-heading', '.sheet-bar-title'].map(selector => {
            const css = getComputedStyle(sheet.querySelector(selector));
            return [css.fontFamily.split(',')[0].replaceAll('"', ''), Number(css.fontWeight)];
          }),
          count: sheet.querySelectorAll('.episode-point').length,
          fraction: bar.width / rail.width, height: bar.height,
          color: paint.backgroundColor, image: paint.backgroundImage,
          name: play.getAttribute('aria-label'), hit: play.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)),
          size: Math.min(r.width, r.height), overflow: sheet.scrollWidth - sheet.clientWidth,
        };
      });
      assert.deepEqual(geometry.headings, [['Inter', 750], ['Inter', 700]]);
      assert.equal(geometry.count, 1);
      assert.ok(Math.abs(geometry.fraction - .25) < .01 && geometry.height >= 4, JSON.stringify(geometry));
      assert.match(geometry.name, /^Resume S1 E1/);
      // A background shorthand can replace the solid fill even while the bar is still the right size.
      assert.equal(geometry.image, 'none', 'the episode fill must stay solid when the Home resume gradient is present');
      assert.equal(geometry.color, 'rgb(94, 234, 212)');
      assert.ok(geometry.size >= 44 && geometry.hit && geometry.overflow === 0, JSON.stringify(geometry));
      const { data } = await b.send('Page.captureScreenshot', { format: 'png',
        clip: { x: geometry.x, y: geometry.y, width: 1, height: 1, scale: 1 } });
      const pixel = await b.evaluate(async png => {
        const image = new Image();
        image.src = 'data:image/png;base64,' + png;
        await image.decode();
        const ctx = document.createElement('canvas').getContext('2d');
        ctx.drawImage(image, 0, 0);
        return [...ctx.getImageData(0, 0, 1, 1).data];
      }, data);
      assert.deepEqual(pixel, [94, 234, 212, 255], 'progress must paint above the loaded still');
      await b.key('Escape');
      await b.waitFor(() => !document.querySelector('#title-dialog[open]'));
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

// Measure the background under opaque glyphs. A median over the heading missed the pale final word.
for (const [title, shade] of [['The Long Way Home', '#d3d3d3'],
  ['The Long Way Home Across the Mountains and Down to the Sea', 'white']]) {
  test('Desktop sheet on ' + shade + ': ' + title, { skip: !chrome() }, async t => {
    const backdrop = 'data:image/svg+xml,' + encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="' + shade + '"/></svg>');
    const b = await launch({ viewport: { width: 1440, height: 900 }, answers: { ...answers,
      ['/api/entertainment/title/series/' + id]: { ...show, title, backdrop, rating: '8.3', runtime: '50 min',
        description: 'The family sets off. They follow the river.' },
      ['/api/entertainment/availability/series/' + id]: { ...answers['/api/entertainment/availability/series/' + id],
        local: local.map((file, i) => ({ ...file, played_at: 1700000000 - i })) },
    } });
    try {
      await b.open('#/title/series/' + id);
      await b.waitFor(() => document.querySelector('#title-dialog[open] .title-art.is-loaded') &&
        document.querySelectorAll('#title-dialog .episode').length === 8);
      await b.evaluate(async () => { await document.fonts.ready; });
      await b.waitFor(() => !document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity));
      const { clip, color, line } = await b.evaluate(() => {
        const el = document.querySelector('#title-dialog-heading'), css = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return { clip: { x: Math.floor(r.x), y: Math.floor(r.y), width: Math.ceil(r.width), height: Math.ceil(r.height), scale: 1 },
          color: css.color.match(/\d+/g).slice(0, 3).map(Number), line: parseFloat(css.lineHeight) };
      });
      const shot = () => b.send('Page.captureScreenshot', { format: 'png', clip });
      const ink = await shot();
      await b.evaluate(() => {
        const heading = document.querySelector('#title-dialog-heading');
        heading.style.webkitTextFillColor = 'transparent';
        heading.style.textShadow = 'none';
      });
      const paper = await shot();
      const lines = await b.evaluate(async (ink, paper, color, line) => {
        const pixels = async data => {
          const image = new Image();
          image.src = 'data:image/png;base64,' + data;
          await image.decode();
          const canvas = document.createElement('canvas');
          canvas.width = image.width; canvas.height = image.height;
          const ctx = canvas.getContext('2d');
          ctx.drawImage(image, 0, 0);
          return ctx.getImageData(0, 0, image.width, image.height);
        };
        const a = await pixels(ink), b = await pixels(paper);
        const linear = Array.from({ length: 256 }, (_, v) => v <= 10 ? v / 3294.6 : ((v / 255 + .055) / 1.055) ** 2.4);
        const L = (p, i) => .2126 * linear[p[i]] + .7152 * linear[p[i + 1]] + .0722 * linear[p[i + 2]];
        const result = Array.from({ length: Math.round(a.height / line) }, () => ({ count: 0, min: 21 }));
        for (let i = 0; i < a.data.length; i += 4) {
          if (!color.every((v, c) => Math.abs(a.data[i + c] - v) <= 2)) continue;
          const row = result[Math.floor(i / 4 / a.width / line)];
          row.count++;
          row.min = Math.min(row.min, (L(color, 0) + .05) / (L(b.data, i) + .05));
        }
        return result;
      }, ink.data, paper.data, color, line);
      assert.ok(lines.length >= (shade === 'white' ? 2 : 1));
      for (const [i, row] of lines.entries()) {
        t.diagnostic('line ' + (i + 1) + ' ' + JSON.stringify(row));
        assert.ok(row.count > 50 && row.min >= 3, JSON.stringify(row));
      }
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}
