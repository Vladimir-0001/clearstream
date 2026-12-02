'use strict';
// Which windows are playing video. The display is kept awake while any of them plays.

class PlaybackTracker {
  constructor(onChange) {
    this.playing = new Set();
    this.onChange = onChange;
  }
  set(id, playing) {
    const before = this.playing.size > 0;
    if (playing) this.playing.add(id); else this.playing.delete(id);
    const after = this.playing.size > 0;
    if (before !== after) this.onChange(after);
  }
  forget(id) { this.set(id, false); }
  get active() { return this.playing.size > 0; }
}

module.exports = { PlaybackTracker };
