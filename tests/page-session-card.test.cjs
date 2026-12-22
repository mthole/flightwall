// Exercise the card's real renewal and iframe logic using a small DOM/HA stub.
// node --test tests/page-session-card.test.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const src = fs.readFileSync(path.join(__dirname, '../custom_components/flightwall/frontend/flightwall-card.js'), 'utf8');

function setup(config = {}) {
  let Card, now = 10000, nextTimer = 0, result = { ok: true, status: 204 };
  const timers = new Map(), calls = [], loads = [], classes = new Set();
  const message = {};
  const iframe = { set src(value) { loads.push(value); } };
  const element = {
    classList: { add: cls => classes.add(cls), remove: cls => classes.delete(cls) },
    querySelector: () => message,
  };
  vm.runInNewContext(src, {
    HTMLElement: class {},
    customElements: { get: () => undefined, define: (_, ctor) => { Card = ctor; } },
    window: {},
    console: { info() {} },
    URLSearchParams,
    Date: { now: () => now },
    setTimeout: (fn, delay) => { timers.set(++nextTimer, { fn, delay }); return nextTimer; },
    clearTimeout: id => timers.delete(id),
  });
  const card = new Card();
  card.isConnected = true;
  card._c = config;
  card._card = element;
  card.shadowRoot = { querySelector: () => iframe };
  card._hass = {
    fetchWithAuth: async (url, options) => {
      calls.push({ url, ...options });
      if (result instanceof Error) throw result;
      return result;
    }
  };
  return { card, calls, loads, timers, classes, message, setNow: n => { now = n; }, setResult: r => { result = r; } };
}

test('authenticated session is obtained before loading a credential-free history iframe', async () => {
  const x = setup({ page: 'history', view: 'dome', kiosk: true, zoom: 12 });
  await x.card._load();
  assert.deepEqual(x.calls, [{ url: '/api/flightwall/session', method: 'POST', credentials: 'same-origin', cache: 'no-store' }]);
  assert.deepEqual(x.loads, ['/flightwall/history.html?quiet=dome&zoom=12&kiosk=1']);
  assert.equal([...x.timers.values()][0].delay, 120000);
  assert.equal(x.classes.has('off'), false);
});

test('regular renewals preserve the iframe, while an expired/suspended session recovers', async () => {
  const x = setup();
  await x.card._load();
  x.setNow(130000);
  await x.card._load();
  assert.equal(x.calls.length, 2);
  assert.deepEqual(x.loads, ['/flightwall/']);
  assert.equal(x.timers.size, 1);
  x.setNow(730001);
  await x.card._load();
  assert.deepEqual(x.loads, ['/flightwall/', '/flightwall/']);
});

test('failed authentication hides the view, does not load a page, and retries safely', async () => {
  const x = setup();
  x.setResult(new Error('<img src=x>'));
  await x.card._load();
  assert.deepEqual(x.loads, []);
  assert.equal(x.classes.has('off'), true);
  assert.equal(x.message.textContent, 'Flightwall · <img src=x>');
  assert.equal([...x.timers.values()][0].delay, 30000);
  x.setResult({ ok: true, status: 204 });
  await x.card._load();
  assert.deepEqual(x.loads, ['/flightwall/']);
  assert.equal(x.classes.has('off'), false);
});

test('disconnected cards stop renewing even when a pending load completes', async () => {
  const x = setup();
  let resolve;
  x.card._hass.fetchWithAuth = () => new Promise(r => { resolve = r; });
  const pending = x.card._load();
  x.card.isConnected = false;
  x.card.disconnectedCallback();
  resolve({ ok: true, status: 204 });
  await pending;
  assert.equal(x.timers.size, 0);
  assert.deepEqual(x.loads, []);
  await x.card._load();
  assert.equal(x.timers.size, 0);
});
