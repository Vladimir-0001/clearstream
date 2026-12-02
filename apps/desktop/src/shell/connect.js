'use strict';
// The app's own page: first-run server address, "Change server", and "Can't reach your server".
const params = new URLSearchParams(location.search);
const mode = params.get('mode') || 'connect';
const current = params.get('server');
const api = window.clearstreamConnect;
const $ = (id) => document.getElementById(id);

function showConnect() {
  $('offline').hidden = true;
  $('connect').hidden = false;
  if (current) {
    $('address').value = current;
    $('cancel-btn').hidden = false;
  }
  $('address').focus();
  $('address').select();
}

$('connect-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const btn = $('connect-btn'), err = $('connect-error');
  err.hidden = true;
  btn.disabled = true;
  btn.textContent = 'Connecting…';
  const result = await api.test($('address').value).catch(() => ({ ok: false, message: 'Something went wrong. Try again.' }));
  if (result.ok) {
    btn.textContent = 'Connected';
    await api.save(result.origin);
    return;
  }
  err.textContent = result.message;
  err.hidden = false;
  btn.disabled = false;
  btn.textContent = 'Connect';
  $('address').focus();
});
$('cancel-btn').addEventListener('click', () => api.retry());

function showOffline() {
  $('connect').hidden = true;
  $('offline').hidden = false;
  $('offline-text').textContent = current ? `${current} didn’t answer.` : 'Clearstream didn’t answer.';
  let left = 10;
  const tick = () => {
    $('countdown').textContent = `in ${left} s`;
    if (left-- <= 0) api.retry();
    else setTimeout(tick, 1000);
  };
  tick();
  $('retry-btn').addEventListener('click', () => api.retry());
  $('change-btn').addEventListener('click', showConnect);
  $('retry-btn').focus();
}

if (mode === 'offline') showOffline(); else showConnect();
