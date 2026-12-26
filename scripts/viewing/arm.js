'use strict';
// A port belongs to this popup and one top document. Only this extension UI
// renders results. Disconnect revokes them even when the popup stays open.
const controls = document.querySelectorAll('button');
const statusLine = document.querySelector('[role=status]');
const results = document.querySelector('#results');
let port, timer;

function clear() {
  clearTimeout(timer);
  results.replaceChildren();
  const old = port;
  port = null;
  old?.disconnect();
  for (const button of controls) button.disabled = false;
}
window.addEventListener('pagehide', clear);

function show(result) {
  const o = result.observed;
  const summary = document.createElement('p');
  summary.textContent = [
    o.frameCoverage[0] + ' of ' + o.clicks + ' starts showed advancing video.',
    o.clickToFrame.n ? 'Median for those starts was ' + o.clickToFrame.medianSeconds + ' s.' : '',
    (o.counts.lost || 0) + ' presses had no matching click.',
    o.noResponse + ' clicks had no observed response before tracking ended.',
    'This short sample may miss slow starts.'
  ].join(' ');
  const details = document.createElement('details'), label = document.createElement('summary');
  label.textContent = 'Counts, timings and simulated workloads';
  const data = document.createElement('pre');
  data.textContent = JSON.stringify(result, null, 2);
  details.append(label, data);
  results.replaceChildren(summary, details);
}

for (const [index, button] of controls.entries()) {
  button.onclick = async () => {
    clear();
    statusLine.textContent = '';
    for (const b of controls) b.disabled = true;
    const command = ['start', 'stop', 'delete'][index];
    function fail() {
      clear();
      statusLine.textContent = index === 0
        ? 'Could not start. Check the private window, sign in and close playback. Delete any earlier results first.'
        : 'No active check found. Close this private tab to discard any remaining data.';
    }
    try {
      if (!chrome.extension.inIncognitoContext) throw Error();
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      if (!tab?.incognito || !tab.active) throw Error();
      let options = { frameId: 0, name: command };
      if (command === 'start') {
        // The first shell check and its observer run in a single synchronous task.
        // Only a fresh one-use invitation can finish Start in that same document.
        const [probe] = await chrome.scripting.executeScript({
          target: { tabId: tab.id }, files: ['replay.js', 'record.js'],
        });
        if (!probe?.result || !probe.documentId) throw Error();
        options = { documentId: probe.documentId, name: probe.result };
      }
      const connection = port = chrome.tabs.connect(tab.id, options);
      timer = setTimeout(fail, 5000);
      connection.onDisconnect.addListener(() => {
        void chrome.runtime.lastError;
        if (port === connection) fail();
      });
      connection.onMessage.addListener(reply => {
        if (port !== connection) return;
        clearTimeout(timer);
        if (reply === 'ok' && command !== 'stop') {
          clear();
          window.close();
        } else if (command === 'stop' && reply?.remaining > 0) {
          timer = setTimeout(clear, reply.remaining * 1000);
          show(reply.result);
          controls[2].disabled = false;
        } else fail();
      });
      connection.postMessage(command);
    } catch { fail(); }
  };
}
