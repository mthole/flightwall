const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const src = fs.readFileSync(path.join(__dirname, '../custom_components/flightwall/frontend/flightwall-card.js'), 'utf8');
function setup() {
  let Card;
  const origin = 'https://ha.example', calls = [], replies = [];
  const source = { postMessage: (value, target) => replies.push({ value, target }) };
  vm.runInNewContext(src, {
    HTMLElement: class {}, customElements: { get() {}, define(_, c) { Card = c; } },
    window: { location: { origin } }, console: { info() {} }, clearTimeout() {}
  });
  const card = new Card();
  card.isConnected = true;
  card._c = { page: 'history' };
  card.shadowRoot = { querySelector: () => ({ contentWindow: source }) };
  card._hass = { connection: { sendMessagePromise: async msg => {
    calls.push(msg); return { value: ['SFO'] };
  } } };
  const send = (data, from = source, target = origin) => card._handlePreferences({ data, source: from, origin: target });
  return { card, send, calls, replies, source, origin };
}
test('only the authenticated card reads and writes the namespaced user preference', async () => {
  const x = setup();
  await x.send({ type: 'flightwall/preferences/get' });
  assert.equal(x.calls[0].type, 'frontend/get_user_data');
  assert.equal(x.calls[0].key, 'flightwall.history_preferences');
  assert.deepEqual(x.replies[0].value.value, ['SFO']);
  assert.equal(x.replies[0].target, x.origin);
  await x.send({ type: 'flightwall/preferences/save', value: ['OAK', 'OAK'], id: 1 });
  assert.equal(x.calls[1].type, 'frontend/set_user_data');
  assert.equal(JSON.stringify(x.calls[1].value), '["OAK"]');
  assert.equal(x.replies[1].value.ok, true);
  await x.send({ type: 'flightwall/preferences/save', value: null, id: 2 });
  assert.equal(x.calls[2].value, null);
});
test('rejects foreign frame, foreign origin, invalid payloads, and non-history cards', async () => {
  const x = setup();
  await x.send({ type: 'flightwall/preferences/get' }, {});
  await x.send({ type: 'flightwall/preferences/get' }, x.source, 'https://evil.example');
  await x.send({ type: 'flightwall/preferences/save', value: { malicious: true }, id: 1 });
  x.card._c.page = 'map';
  await x.send({ type: 'flightwall/preferences/get' });
  assert.equal(x.calls.length, 0);
  assert.equal(x.replies.length, 0);
});
test('serializes edits and reports failed saves', async () => {
  const x = setup();
  let resolve;
  x.card._hass.connection.sendMessagePromise = msg => {
    x.calls.push(msg);
    return msg.value[0] === 'SFO' ? new Promise(r => { resolve = r; }) : Promise.reject(new Error('failed'));
  };
  const first = x.send({ type: 'flightwall/preferences/save', value: ['SFO'], id: 1 });
  const second = x.send({ type: 'flightwall/preferences/save', value: ['OAK'], id: 2 });
  await Promise.resolve();
  assert.equal(x.calls.length, 1);
  resolve();
  await Promise.all([first, second]);
  assert.equal(x.calls.length, 2);
  assert.equal(x.replies[0].value.ok, true);
  assert.equal(x.replies[1].value.ok, false);
});
