// Exercise the real history module with synthetic data and a minimal DOM/canvas stub.
// Run with Node 20+: node --test tests/history.test.cjs
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');

const www = path.join(__dirname, '../custom_components/flightwall/www');
function fixture(legacy = false, noMain = false, extra = []) {
  const t0 = Date.UTC(2026, 0, 10, 12) / 1000;
  const roles = legacy ? [[0, 'SFO'], [1, 'SFO'], [2, null], [3, null]] :
    [[0, 'SFO'], [1, 'SFO'], [0, 'OAK'], [1, 'OAK'], [2, null], [3, null]];
  const rows = [...(noMain ? roles.filter(([, airport]) => airport !== 'SFO') : roles), ...extra];
  const tracks = rows.map(([role, airport, kind = 0], i) => [t0 + i * 60, 2 * i, 2, kind, role, 1, 'TEST' + i, 'B738', '', ...(legacy ? [] : [airport])]);
  const n = tracks.length * 2, bin = Buffer.alloc(4 + 8 * n);
  bin.writeUInt32LE(n, 0);
  for (let i = 0; i < n; i++) {
    bin.writeInt16LE((i % 2) * 200, 4 + 2 * i);
    bin.writeInt16LE(Math.floor(i / 2) * 100, 4 + 2 * n + 2 * i);
    bin.writeUInt16LE(100, 4 + 4 * n + 2 * i);
    bin.writeUInt16LE(i % 2 * 70, 4 + 6 * n + 2 * i);
  }
  return {
    meta: { generated: t0, radius_nm: 22, home: true, where: 'home', runway_deg: noMain ? null : 90,
      main_airport: noMain ? null : 'SFO', tracks, flow: noMain ? [] : [[t0, 1]], wx: [],
      airports: [{ id: 'SFO', x: -4, y: 0 }, { id: 'OAK', x: 4, y: 0 }], places: [] },
    bin,
  };
}

// Stub just the browser surface the page uses, leaving the actual data loading,
// category/filter logic, legend, table, playback controls and event callbacks intact.
class Element {
  constructor() {
    this.children = []; this.style = {}; this.attributes = {}; this.clientWidth = 700; this.clientHeight = 500;
    this.classList = { add() {} }; this.offsetWidth = 100; this.offsetHeight = 30;
  }
  set innerHTML(value) { this.html = value; this.children = []; }
  get innerHTML() { return this.html || ''; }
  setAttribute(key, value) { this.attributes[key] = value; }
  appendChild(el) { this.children.push(el); }
  remove() {}
  blur() {}
  getContext() {
    return new Proxy({}, { get: (_, key) => key === 'createRadialGradient' ? () => ({ addColorStop() {} }) : () => {} });
  }
}

let sequence = 0;
async function loadPage(data, embedded = false) {
  const messages = [], listeners = {}, parent = { postMessage: (msg, origin) => messages.push({ msg, origin }) };
  const origin = "https://ha.example";
  const elements = new Map(), el = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  Object.assign(globalThis, {
    document: { getElementById: el, createElement: () => new Element(), body: new Element() },
    window: { devicePixelRatio: 1, ...(embedded ? { parent, location: { origin } } : {}) }, addEventListener(type, fn) { listeners[type] = fn; }, requestAnimationFrame() {},
    innerWidth: 1100, innerHeight: 800, Path2D: class {},
    fetch: async url => url.startsWith('./history-data.json') ? { ok: true, json: async () => data.meta } :
      url.startsWith('./history-data.bin') ? { arrayBuffer: async () => Uint8Array.from(data.bin).buffer } :
      { json: async () => ({ water: '', rivers: '', motorways: '', runways: '' }) },
  });
  const src = fs.readFileSync(path.join(www, 'history.js'), 'utf8');
  await import('data:text/javascript;base64,' + Buffer.from(src).toString('base64') + '#' + sequence++);
  const view = window.historyView;
  const buttons = () => el('legend').children;
  const labels = () => buttons().map(b => b.innerHTML.replace(/<[^>]*>/g, ''));
  const click = (id, label) => el(id).children.find(b => b.textContent === label).onclick();
  const daily = () => [...el('table').innerHTML.matchAll(/<td>(.*?)<\/td>/g)].map(m => m[1]).slice(1, -1);
  return { view, el, buttons, labels, click, daily, messages, receive: (data, source = parent, from = origin) => listeners.message({ data, source, origin: from }) };
}

test('separate airport legend, daily totals, colours, filters, and hover labels', async () => {
  const { view, el, buttons, labels, click, daily } = await loadPage(fixture());
  assert.deepEqual(labels(), ['Landing at SFO1', 'Taking off from SFO1', 'Landing at OAK1', 'Taking off from OAK1', 'Local flying1', 'Passing through1']);
  assert.deepEqual(daily(), ['6', '1', '1', '1', '1', '1', '1']);
  assert.match(el('table').innerHTML, /OAK<br>Land/);
  assert.match(el('table').innerHTML, /SFO<br>Take off/);
  const colours = buttons().map(b => b.innerHTML.match(/background:(#[0-9a-f]+)/)[1]);
  assert.equal(new Set(colours).size, 6);
  click('mode', 'Long exposure');
  assert.equal(view.expo.list.length, 6);
  buttons()[2].onclick();
  assert.equal(view.expo.list.length, 5);
  assert.equal(view.expo.list.some(tr => tr.role === 0 && tr.airport === 'SFO'), true);
  assert.equal(view.expo.list.some(tr => tr.role === 0 && tr.airport === 'OAK'), false);
  assert.equal(buttons()[2].attributes['aria-pressed'], 'false');
  click('mode', 'Typical day');
  for (const colour of ['Altitude', 'Aircraft', 'Runway direction', 'Activity']) click('colour', colour);
  click('mode', 'Long exposure');
  const tr = view.expo.list.find(tr => tr.role === 0 && tr.airport === 'OAK');
  view.mode = 'replay';
  view.heads = [[50, 50, tr, 100]];
  el('labels').onpointermove({ offsetX: 50, offsetY: 50, clientX: 50, clientY: 50 });
  assert.match(el('tip').innerHTML, /Landing at OAK/);
});

test('old history data still displays the original single-airport categories', async () => {
  const { labels, daily } = await loadPage(fixture(true));
  assert.deepEqual(labels(), ['Landing at SFO1', 'Taking off from SFO1', 'Local flying1', 'Passing through1']);
  assert.deepEqual(daily(), ['4', '1', '1', '1', '1']);
});

test('airport activity works without runway metadata', async () => {
  const { el, labels } = await loadPage(fixture(false, true));
  assert.deepEqual(labels(), ['Landing at OAK1', 'Taking off from OAK1', 'Local flying1', 'Passing through1']);
  assert.equal(el('colour').children.some(b => b.textContent === 'Runway direction'), false);
});

test('airport labels from configuration are escaped in the legend and day table', async () => {
  const data = fixture(), id = '<img src=x>';
  data.meta.tracks[2][9] = id;
  data.meta.tracks[3][9] = id;
  const { el, buttons } = await loadPage(data);
  assert.ok(buttons().some(b => b.innerHTML.includes('Landing at &lt;img src=x&gt;')));
  assert.match(el('table').innerHTML, /&lt;img src=x&gt;<br>Land/);
  assert.doesNotMatch(el('table').innerHTML, /<img src=x>/);
});

test('automatic selection uses large-aircraft traffic, groups smaller airports and preserves totals', async () => {
  const data = fixture(false, false, [[0, 'HWD', 1], [1, 'HWD', 1], [0, 'HWD', 1], [1, 'SQL', 0]]);
  const { view, el, labels, click, daily } = await loadPage(data);
  assert.ok(labels().includes('Landing at other airports2'));
  assert.ok(labels().includes('Taking off from other airports1'));
  assert.ok(labels().includes('Taking off from SQL1'));
  assert.equal(labels().some(l => l.includes('HWD')), false);
  assert.equal(daily()[0], '10');
  assert.equal(daily().slice(1).reduce((n, v) => n + Number(v), 0), 10);
  click('airportchoices', 'HWD');
  assert.ok(labels().includes('Landing at HWD2'));
  assert.equal(labels().some(l => l.includes('other airports')), false);
  assert.equal(el('airportmode').textContent, 'Custom');
  click('airportchoices', 'HWD');
  click('mode', 'Long exposure');
  const tr = view.expo.list.find(tr => tr.airport === 'HWD');
  view.mode = 'replay'; view.heads = [[50, 50, tr, 100]];
  el('labels').onpointermove({ offsetX: 50, offsetY: 50, clientX: 50, clientY: 50 });
  assert.match(el('tip').innerHTML, /at HWD|from HWD/);
  el('airportreset').onclick();
  assert.equal(el('airportmode').textContent, 'Automatic');
});

test('a stray large aircraft does not feature a small field', async () => {
  const jets = Array.from({ length: 100 }, (_, i) => [i % 2, 'SFO', 0]);
  const { labels } = await loadPage(fixture(false, false, [...jets, [0, 'SQL', 0]]));
  assert.ok(labels().some(l => l.startsWith('Landing at SFO')));
  assert.equal(labels().some(l => l.includes('SQL')), false);
  assert.ok(labels().includes('Landing at other airports2'));     // SQL's one, and OAK's (1 of 105 is no airline airport either)
});

test('unnamed airports in a share copy are grouped, not given to the main airport', async () => {
  const { labels } = await loadPage(fixture(false, false, [[0, null], [1, null]]));
  assert.ok(labels().includes('Landing at SFO1'));
  assert.ok(labels().includes('Landing at other airports1'));
  assert.ok(labels().includes('Taking off from other airports1'));
});

test('authenticated parent preferences hydrate, save, reset, and ignore unrelated origins', async () => {
  const { el, labels, click, messages, receive } = await loadPage(fixture(), true);
  assert.equal(messages[0].msg.type, 'flightwall/preferences/get');
  receive({ type: 'flightwall/preferences/load', ok: true, value: [] }, {}, 'https://untrusted.example');
  assert.ok(labels().some(l => l.includes('SFO')));
  receive({ type: 'flightwall/preferences/load', ok: true, value: [] });
  assert.ok(labels().includes('Landing at other airports2'));
  click('airportchoices', 'OAK');
  assert.deepEqual(messages.at(-1).msg.value, ['OAK']);
  receive({ type: 'flightwall/preferences/saved', id: messages.at(-1).msg.id, ok: true });
  assert.equal(el('airportstatus').textContent, 'Saved to your account');
  el('airportreset').onclick();
  assert.equal(messages.at(-1).msg.value, null);
  assert.ok(labels().some(l => l.includes('SFO')));
});
