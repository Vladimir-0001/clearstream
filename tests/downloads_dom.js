// A small DOM for the Downloads tests (not a test file itself): elements with classes, data-*, attributes,
// hidden, text, insertBefore/remove/replaceChildren, closest/querySelector for ".class", "[data-x=y]" and
// ".class[data-x]", and focus that is lost, as in a browser, when the focused element leaves the document.
'use strict';

function makeDocument() {
  const doc = { activeElement: null, writes: 0 };
  class El {
    constructor(tag, props = {}, children = []) {
      this.tag = tag; this.nodes = []; this.parent = null; this.attrs = {}; this.style = {}; this.listeners = {};
      this.dataset = { ...(props.dataset ?? {}) }; this._class = props.class ?? ''; this._hidden = !!props.hidden;
      for (const [k, v] of Object.entries(props)) {
        if (!['class', 'dataset', 'hidden'].includes(k) && v !== null && v !== undefined && typeof v !== 'function') this.attrs[k] = String(v);
      }
      children.flat().forEach((c) => this.append(c));
    }
    get className() { return this._class; }
    set className(v) { doc.writes++; this._class = v; }
    get hidden() { return this._hidden; }
    set hidden(v) { if (this._hidden !== !!v) doc.writes++; this._hidden = !!v; }
    get children() { return this.nodes.filter((n) => typeof n !== 'string'); }
    get firstElementChild() { return this.children[0] ?? null; }
    get textContent() { return this.nodes.map((n) => (typeof n === 'string' ? n : n.textContent)).join(''); }
    set textContent(v) { doc.writes++; this.nodes.forEach((n) => typeof n !== 'string' && this._detach(n)); this.nodes = [String(v)]; }
    get isConnected() { let n = this; while (n.parent) n = n.parent; return n === doc.body; }
    append(c) {
      if (c === null || c === undefined || c === false) return;
      if (typeof c !== 'string') { if (c.parent) c.parent.removeChild(c); c.parent = this; }
      this.nodes.push(c);
    }
    _detach(n) { if (n.contains(doc.activeElement)) doc.activeElement = doc.body; n.parent = null; }
    removeChild(n) { doc.writes++; this._detach(n); this.nodes = this.nodes.filter((x) => x !== n); return n; }
    remove() { if (this.parent) this.parent.removeChild(this); }
    insertBefore(n, ref) {
      if (n.parent) n.parent.removeChild(n);
      doc.writes++; n.parent = this;
      const i = ref ? this.nodes.indexOf(ref) : -1;
      if (i < 0) this.nodes.push(n); else this.nodes.splice(i, 0, n);
      return n;
    }
    replaceChildren(...c) { doc.writes++; this.nodes.forEach((n) => typeof n !== 'string' && this._detach(n)); this.nodes = []; c.flat().forEach((x) => this.append(x)); }
    contains(n) { for (let x = n; x; x = x.parent) if (x === this) return true; return false; }
    setAttribute(k, v) { doc.writes++; this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    get href() { return this.attrs.href; }
    set href(v) { this.attrs.href = v; }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    dispatch(name, extra = {}) {
      const event = { target: this, stopPropagation() {}, ...extra };
      for (let x = this; x; x = x.parent) (x.listeners[name] ?? []).forEach((fn) => fn(event));
    }
    focus() { doc.activeElement = this; }
    matches(sel) {
      const m = /^(\w+)?(?:\.([\w-]+))?(?:\[data-([\w-]+)(?:=([\w-]+))?\])?$/.exec(sel);
      if (!m) throw new Error(`unsupported selector ${sel}`);
      const [, tag, cls, key, value] = m;
      if (tag && this.tag !== tag) return false;
      if (cls && !this._class.split(/\s+/).includes(cls)) return false;
      const prop = key?.replace(/-(\w)/g, (_, c) => c.toUpperCase());
      if (key && (value === undefined ? !(prop in this.dataset) : String(this.dataset[prop]) !== value)) return false;
      return true;
    }
    closest(sel) { for (let x = this; x; x = x.parent) if (x.matches(sel)) return x; return null; }
    querySelectorAll(sel) { const out = []; const walk = (e) => e.children.forEach((c) => { if (c.matches(sel)) out.push(c); walk(c); }); walk(this); return out; }
    querySelector(sel) { return this.querySelectorAll(sel)[0] ?? null; }
  }
  doc.body = new El('body');
  doc.activeElement = doc.body;
  const h = (tag, props, ...children) => new El(tag, props ?? {}, children);
  const $ = (sel, root = doc.body) => root.querySelector(sel);
  const $$ = (sel, root = doc.body) => root.querySelectorAll(sel);
  return { doc, h, $, $$, El };
}

module.exports = { makeDocument };
