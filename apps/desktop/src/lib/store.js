'use strict';
// A small JSON file in the app's user-data folder (server address, window state). Writes go to a
// temporary file first, so a crash mid-write never leaves a broken file behind.
const fs = require('node:fs');
const path = require('node:path');

class JsonStore {
  constructor(file, defaults = {}) {
    this.file = file;
    this.data = { ...defaults };
    try { Object.assign(this.data, JSON.parse(fs.readFileSync(file, 'utf8'))); } catch { /* first run or unreadable: defaults */ }
  }
  get(key) { return this.data[key]; }
  set(key, value) {
    if (value === undefined) delete this.data[key]; else this.data[key] = value;
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    const tmp = `${this.file}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(this.data, null, 2));
    fs.renameSync(tmp, this.file);
  }
}

module.exports = { JsonStore };
