// Flight time-lapse: every recorded pass, replayed over the map. Data: history-data.json / .bin (tools/make-history.py).
// Three views: Replay (the whole record as a time-lapse), Typical day (every day folded into one 24 h loop) and
// Long exposure (all of it at once). Colours follow the dataviz palette's dark steps; identity is never colour
// alone: the legend is always there, and hovering an aircraft names it.
const $ = (id) => document.getElementById(id);
const CAT = ['#3987e5', '#d95926', '#199e70', '#898781'];             // blue, orange, aqua, "other" (muted)
const HEAD = ['#a9cdf8', '#f3a682', '#7fd9b6', '#d4d2c8'];            // the same hues, lighter: the aircraft itself
// One hue, eleven steps. On this dark surface the low end sits nearest the surface and the high end is lightest:
// dense low traffic becomes a deep blue body and the few high crossings read as bright lines above it.
const SEQ = ['#184f95', '#1c5cab', '#256abf', '#2a78d6', '#3987e5', '#5598e7', '#6da7ec', '#86b6ef', '#9ec5f4', '#b7d3f6', '#cde2fb'];   // low -> high
const MI = 1.15078;
const fmt = (n) => Math.round(n).toLocaleString('en-US');
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const hhmm = (d) => String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
const compass = (deg) => ['north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west'][Math.round(deg / 45) % 8];
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// a runway's direction in words: the nearest of N/E/S/W if within 30° of it (PDX's 119° runway is "eastbound"), else the diagonal
const bound = (deg) => { const a = ((deg % 360) + 360) % 360, c = Math.round(a / 90) % 4, off = Math.abs(((a - c * 90 + 540) % 360) - 180);
  return (off <= 30 ? ['north', 'east', 'south', 'west'][c] : ['northeast', 'southeast', 'southwest', 'northwest'][Math.floor(a / 90) % 4]) + 'bound'; };
let METRIC = false, RWY = ['one way', 'the other way'];          // set from the data: units, and the main runway's heading
const DU = () => (METRIC ? 1.852 : MI);                           // display units per nautical mile
const DU_N = () => (METRIC ? 'km' : 'mi');
const altText = (ft) => (METRIC ? fmt(Math.round(ft * 0.3048 / 50) * 50) + ' m' : fmt(Math.round(ft / 100) * 100) + ' ft');
const RINGS = () => (METRIC ? [5, 15, 30] : [5, 10, 20]);

let M, X, Y, A, T, TR = [], base = null, AIR = 'the airport';
// Activity has an airport as well as a role. Keep the original four colour slots for the
// first airport/local/through, with extra pairs for other airports. Filters are independent
// even when an area has enough airports that colours become hard to tell apart.
const EXTRA_ACTIVITY = [
  ['#a37be2', '#d2b43e'], ['#2abac1', '#dc699d'], ['#85a94d', '#bb714d'],
  ['#6479ed', '#d5a36b'], ['#4aa4ab', '#b66bb5'], ['#73b54f', '#e97c76'],
  ['#6b9be1', '#c7c160'], ['#9a87c7', '#dc9d9d'], ['#6abda9', '#b48b70'],
];
let activityAirports = [], activityItems = [], activityLabels = new Map(), activityColours = CAT.slice(), activityHeads = HEAD.slice();
let knownAirports = [], preferences = null, automaticAirports = [], edited = false, saveId = 0;

function discoverAirports() {
  const counts = new Map();
  for (const tr of TR) if (tr.role === 0 || tr.role === 1) {
    // Legacy history files attribute all arrivals and departures to the main airport. (null is not legacy: a copy
    // to share leaves out the names of airports outside its circle, and they count as "other airports".)
    if (tr.airport === undefined) tr.airport = M.main_airport || (M.airports[0] || {}).id || 'the airport';
    if (tr.airport === null) continue;
    counts.set(tr.airport, (counts.get(tr.airport) || 0) + (tr.kind === 0 ? 1 : 0));
  }
  const ids = new Set([...M.airports.map(ap => ap.id), ...counts.keys()]);
  if (M.main_airport) ids.add(M.main_airport);
  knownAirports = [...ids].sort((a, b) => (b === M.main_airport) - (a === M.main_airport) ||
    (counts.get(b) || 0) - (counts.get(a) || 0) || a.localeCompare(b));
  // Only airliner-size traffic contributes to the ranking, not training circuits,
  // helicopters or small planes, and it has to be a real share of it: the odd large
  // aircraft low near a small field doesn't make an airline airport. Always retain
  // the primary airport if known.
  const enough = [...counts.values()].reduce((a, b) => a + b, 0) * 0.02;
  automaticAirports = [...(M.main_airport ? [M.main_airport] : []),
    ...knownAirports.filter(id => id !== M.main_airport && counts.get(id) > 0 && counts.get(id) >= enough).slice(0, 2)];
}
function featuredAirports() {
  return preferences === null ? automaticAirports : knownAirports.filter(id => preferences.includes(id));
}
function activities() {
  const selected = featuredAirports();
  const ids = [...selected];
  if (TR.some(tr => (tr.role === 0 || tr.role === 1) && !selected.includes(tr.airport))) ids.push(null);
  activityAirports = ids.map((id, i) => ({ id, land: i === 0 ? 0 : 2 * i + 2, takeoff: i === 0 ? 1 : 2 * i + 3 }));
  const byId = new Map(activityAirports.map(ap => [ap.id, ap]));
  activityItems = [];
  activityColours = CAT.slice(); activityHeads = HEAD.slice();
  for (const [i, ap] of activityAirports.entries()) {
    const name = ap.id === null ? 'other airports' : ap.id;
    activityItems.push(['Landing at ' + name, ap.land], ['Taking off from ' + name, ap.takeoff]);
    if (ap.id === null || i > 0) {
      const pair = ap.id === null ? ['#8896ad', '#b6a79a'] : EXTRA_ACTIVITY[(i - 1) % EXTRA_ACTIVITY.length];
      for (const [j, k] of [ap.land, ap.takeoff].entries()) {
        activityColours[k] = pair[j]; activityHeads[k] = pair[j];
      }
    }
  }
  activityItems.push(['Local flying', 2], ['Passing through', 3]);
  activityLabels = new Map(activityItems.map(([label, k]) => [k, label]));
  for (const tr of TR) {
    const ap = byId.get(tr.airport) || byId.get(null);
    tr.activity = tr.role === 0 && ap ? ap.land : tr.role === 1 && ap ? ap.takeoff : tr.role;
  }
}
function validPreferences(value) {
  return value === null || (Array.isArray(value) && value.length <= 32 &&
    value.every(id => typeof id === 'string' && id.length <= 64));
}
function applyPreferences(value) {
  preferences = value;
  activities();
  if (S.colour === 'role') S.hidden.clear(); // category slots can change
  airportControls(); table(); restart();
}
function airportControls() {
  const selected = featuredAirports(), el = $('airportchoices');
  el.innerHTML = '';
  $('airportmode').textContent = preferences === null ? 'Automatic' : 'Custom';
  $('airportreset').disabled = preferences === null;
  $('airportreset').onclick = () => changePreferences(null);
  for (const id of knownAirports) {
    const b = document.createElement('button');
    b.textContent = id;
    b.setAttribute('aria-pressed', String(selected.includes(id)));
    b.onclick = () => changePreferences(selected.includes(id) ?
      selected.filter(x => x !== id) : [...selected, id]);
    el.appendChild(b);
  }
}
function changePreferences(value) {
  edited = true;
  applyPreferences(value);
  if (window.parent && window.parent !== window) {
    $('airportstatus').textContent = 'Saving…';
    window.parent.postMessage({ type: 'flightwall/preferences/save', value, id: ++saveId }, window.location.origin);
  } else $('airportstatus').textContent = 'For this view only';
}
function connectPreferences() {
  if (!window.parent || window.parent === window) return;
  addEventListener('message', e => {
    if (e.origin !== window.location.origin || e.source !== window.parent || !e.data) return;
    const { type, value, ok, id } = e.data;
    if (type === 'flightwall/preferences/load' && !edited) {
      if (ok && validPreferences(value)) applyPreferences(value);
      else $('airportstatus').textContent = 'Saved preferences unavailable';
    }
    if (type === 'flightwall/preferences/saved' && id === saveId) {
      $('airportstatus').textContent = ok ? 'Saved to your account' : 'Could not save preferences';
    }
  });
  window.parent.postMessage({ type: 'flightwall/preferences/get' }, window.location.origin);
}
const S = { mode: 'replay', colour: 'role', hidden: new Set(), speed: 20, playing: true, keep: true, t: 0, tod: 0, zoom: 22, expo: null, heads: [], w: 0, h: 0, dpr: 1, cx: 0, cy: 0, k: 1 };

const COLOURS = {
  role: { name: 'Activity', items: () => activityItems, of: (tr) => tr.activity },
  flow: { name: 'Runway direction', items: () => [['While ' + AIR + ' ran ' + RWY[0], 0], ['While ' + AIR + ' ran ' + RWY[1], 1]], of: (tr) => (tr.flow === 2 ? 1 : tr.flow === 1 ? 0 : 3) },
  kind: { name: 'Aircraft', items: () => [['Airliners and large jets', 0], ['Small aircraft', 1], ['Helicopters', 2], ['Other and unknown', 3]], of: (tr) => tr.kind },
  alt: { name: 'Altitude', items: () => null, of: () => 0 },
};
const band = (a25) => Math.min(10, Math.floor(a25 * 25 / 4000));          // altitude step: 4,000 ft each, 40,000+ at the top

// ---------------------------------------------------------------- data
async function load() {
  const res = await fetch('./history-data.json', { cache: 'no-store' }).catch(() => null);
  if (!res || !res.ok) {            // a new install: history.py first tries a minute after start, then every 15 minutes
    document.body.classList.add('empty');
    $('load').textContent = 'No time-lapse yet. The first one is made within about 15 minutes of the first flights being recorded, then every night.';
    setTimeout(() => location.reload(), 10 * 60 * 1000);
    return false;
  }
  M = await res.json();
  METRIC = M.units === 'metric';
  if (M.runway_deg != null) RWY = [bound(M.runway_deg), bound(M.runway_deg + 180)];
  else delete COLOURS.flow;         // no airport with a known runway: nothing to colour by
  const buf = await (await fetch('./history-data.bin?v=' + M.generated)).arrayBuffer();
  const N = new DataView(buf).getUint32(0, true);
  X = new Int16Array(buf, 4, N); Y = new Int16Array(buf, 4 + 2 * N, N); A = new Uint16Array(buf, 4 + 4 * N, N); T = new Uint16Array(buf, 4 + 6 * N, N);
  try { base = await (await fetch('./basemap.json')).json(); } catch (e) { base = null; }
  AIR = M.main_airport || (M.airports[0] || {}).id || 'the airport';
  TR = M.tracks.map((r) => {
    const d = new Date(r[0] * 1000);
    return { t0: r[0], off: r[1], n: r[2], kind: r[3], role: r[4], flow: r[5], cs: r[6], type: r[7], dest: r[8], airport: r[9], dur: T[r[1] + r[2] - 1],
      tod: d.getHours() * 3600 + d.getMinutes() * 60 + d.getSeconds() };
  });
  discoverAirports(); activities();
  const d0 = new Date(TR[0].t0 * 1000); d0.setHours(0, 0, 0, 0);
  const end = TR.reduce((m, tr) => Math.max(m, tr.t0 + tr.dur), 0);      // (the last to start is not always the last to land)
  const d1 = new Date(end * 1000); d1.setHours(24, 0, 0, 0);
  S.tA = d0 / 1000; S.tB = d1 / 1000; S.tLast = end; S.t = TR[0].t0; S.nDays = Math.round((S.tB - S.tA) / 86400);
  const f = (t) => { const d = new Date(t * 1000); return MON[d.getMonth()] + ' ' + d.getDate(); };
  S.zoom = M.radius_nm;
  $('sub').textContent = `${f(TR[0].t0)} to ${f(S.tLast)} · ${fmt(TR.length)} passes within ${Math.round(M.radius_nm * DU())} ${METRIC ? 'kilometres' : 'miles'} of ${M.where || 'home'}`;
  if (M.shared) for (const el of document.querySelectorAll('.homeonly')) el.remove();
  if (M.receiver) $('posfrom').textContent = 'a local ADS-B receiver and ';      // (adsb.fi stands in while it is down)
  $('load').remove();
}

// position of a pass `rel` seconds after it began: [x nm, y nm, altitude step, point index] or null
function at(tr, rel) {
  if (rel < 0 || rel > tr.dur) return null;
  let lo = tr.off, hi = tr.off + tr.n - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (T[m] <= rel) lo = m; else hi = m; }
  const f = T[hi] > T[lo] ? (rel - T[lo]) / (T[hi] - T[lo]) : 0;
  return [(X[lo] + (X[hi] - X[lo]) * f) / 100, (Y[lo] + (Y[hi] - Y[lo]) * f) / 100, A[lo] + (A[hi] - A[lo]) * f, lo];
}
const shown = (tr) => S.colour === 'alt' || !S.hidden.has(COLOURS[S.colour].of(tr));
const catColour = (k) => (S.colour === 'role' ? activityColours : CAT)[k];
const colourOf = (tr, a25) => (S.colour === 'alt' ? SEQ[band(a25)] : catColour(COLOURS[S.colour].of(tr)));
const headOf = (tr, a25) => (S.colour === 'alt' ? SEQ[Math.min(10, band(a25) + 3)] : (S.colour === 'role' ? activityHeads : HEAD)[COLOURS[S.colour].of(tr)]);
const px = (x, y) => [S.cx + x * S.k, S.cy - y * S.k];
function lookup(list, t) { let lo = -1, hi = list.length; while (hi - lo > 1) { const m = (lo + hi) >> 1; if (list[m][0] <= t) lo = m; else hi = m; } return lo < 0 ? null : list[lo]; }

// ---------------------------------------------------------------- canvases
const C = {}; for (const id of ['base', 'trails', 'heads', 'labels', 'tl']) C[id] = $(id).getContext('2d');
function resize() {
  const wrap = $('mapwrap'), w = wrap.clientWidth, h = wrap.clientHeight, dpr = Math.min(window.devicePixelRatio || 1, 2);
  Object.assign(S, { w, h, dpr, cx: w * dpr / 2, cy: h * dpr / 2 });
  S.R = (Math.min(w, h) / 2 - 14) * dpr; S.k = S.R / S.zoom;
  for (const id of ['base', 'trails', 'heads', 'labels']) { const c = $(id); c.width = w * dpr; c.height = h * dpr; c.style.width = w + 'px'; c.style.height = h + 'px'; }
  const tl = $('tl'), r = $('tlwrap'); tl.width = r.clientWidth * dpr; tl.height = r.clientHeight * dpr;
  drawBase(); restart();
}
function clip(c) { c.beginPath(); c.arc(S.cx, S.cy, S.R, 0, 2 * Math.PI); c.clip(); }
function drawBase() {
  const c = C.base, d = S.dpr; c.setTransform(1, 0, 0, 1, 0, 0); c.fillStyle = '#03050a'; c.fillRect(0, 0, S.w * d, S.h * d);
  c.save(); clip(c);
  const g = c.createRadialGradient(S.cx, S.cy, 0, S.cx, S.cy, S.R); g.addColorStop(0, '#0c1728'); g.addColorStop(1, '#060a12'); c.fillStyle = g; c.fillRect(0, 0, S.w * d, S.h * d);
  if (base) {
    c.save(); c.translate(S.cx, S.cy); c.scale(S.k / 100, S.k / 100); const u = 100 / S.k * d; c.lineCap = 'round'; c.lineJoin = 'round';
    c.fillStyle = '#143a63'; c.fill(new Path2D(base.water), 'evenodd');
    c.strokeStyle = 'rgba(20,58,99,.7)'; c.lineWidth = 1.2 * u; c.stroke(new Path2D(base.rivers));
    c.strokeStyle = 'rgba(255,207,138,.13)'; c.lineWidth = 1.3 * u; c.stroke(new Path2D(base.motorways));
    c.lineCap = 'butt'; c.strokeStyle = 'rgba(255,255,255,.75)'; c.lineWidth = 2.4 * u; c.stroke(new Path2D(base.runways));
    c.restore();
  }
  c.restore();
  c.strokeStyle = 'rgba(120,150,200,.55)'; c.lineWidth = 1.5 * d; c.beginPath(); c.arc(S.cx, S.cy, S.R, 0, 2 * Math.PI); c.stroke();
  // labels live on their own canvas, above the trails, so they stay readable however dense the traffic
  const L = C.labels; L.setTransform(1, 0, 0, 1, 0, 0); L.clearRect(0, 0, S.w * d, S.h * d); L.save(); clip(L);
  L.setLineDash([4 * d, 9 * d]); L.strokeStyle = 'rgba(255,255,255,.13)'; L.lineWidth = 1 * d;
  for (const mi of RINGS()) { const r = mi / DU() * S.k; if (r < S.R) { L.beginPath(); L.arc(S.cx, S.cy, r, 0, 2 * Math.PI); L.stroke(); } }
  L.setLineDash([]); L.lineJoin = 'round';
  const text = (s, x, y, size, weight, fill, align = 'center') => { L.font = `${weight} ${size * d}px BC, system-ui`; L.textAlign = align; L.lineWidth = 4 * d; L.strokeStyle = 'rgba(6,10,18,.85)'; L.strokeText(s, x, y); L.fillStyle = fill; L.fillText(s, x, y); };
  for (const mi of RINGS()) { const r = mi / DU() * S.k; if (r < S.R - 30 * d) text(mi + ' ' + DU_N().toUpperCase(), S.cx - r * 0.7071 - 5 * d, S.cy - r * 0.7071 - 3 * d, 13, 500, 'rgba(143,163,194,.8)', 'right'); }
  for (const p of M.places) { if (Math.hypot(p.x, p.y) > S.zoom * 0.9) continue; const [x, y] = px(p.x, p.y);
    const clash = M.airports.some((a) => { const [ax, ay] = px(a.x, a.y); return Math.abs(ay - y) < 22 * d && ax - x > -30 * d && ax - x < 110 * d; });   // a town under an airport code (Vancouver, VUO): drop the town a line
    text(p.name.toUpperCase(), x, y + (clash ? 26 : 5) * d, p.big ? 17 : 13, 600, p.big ? 'rgba(207,219,238,.75)' : 'rgba(207,219,238,.5)'); }
  for (const a of M.airports) { if (Math.hypot(a.x, a.y) > S.zoom * 0.94) continue; const [x, y] = px(a.x, a.y); text(a.id, x + 8 * d, y - 7 * d, 15, 800, 'rgba(255,255,255,.9)', 'left'); }
  L.restore();
  L.fillStyle = '#fff'; L.strokeStyle = 'rgba(6,10,18,.9)'; L.lineWidth = 2 * d; const s = 6 * d;          // home (not in a shared copy)
  if (M.home !== false) { L.beginPath(); L.moveTo(S.cx, S.cy - s); L.lineTo(S.cx + s, S.cy - s * 0.1); L.lineTo(S.cx + s, S.cy + s * 0.8); L.lineTo(S.cx - s, S.cy + s * 0.8); L.lineTo(S.cx - s, S.cy - s * 0.1); L.closePath(); L.stroke(); L.fill(); }
  text('N', S.cx, S.cy - S.R + 22 * d, 18, 800, 'rgba(143,163,194,.9)');
}

// one pass (or a stretch of it, between two times) as a stroke on canvas `c`
function strokeTrack(c, tr, rel0, rel1) {
  const a0 = at(tr, Math.max(0, rel0)), a1 = at(tr, Math.min(tr.dur, rel1)); if (!a0 || !a1) return;
  let [x, y] = px(a0[0], a0[1]), b = band(a0[2]); c.strokeStyle = colourOf(tr, a0[2]); c.beginPath(); c.moveTo(x, y);
  for (let i = a0[3] + 1; i <= a1[3]; i++) {
    [x, y] = px(X[i] / 100, Y[i] / 100); c.lineTo(x, y);
    if (S.colour === 'alt' && band(A[i]) !== b) { c.stroke(); b = band(A[i]); c.strokeStyle = SEQ[b]; c.beginPath(); c.moveTo(x, y); }
  }
  [x, y] = px(a1[0], a1[1]); c.lineTo(x, y); c.stroke();
}

function restart() {                       // after anything that makes what is on the trails canvas stale
  const c = C.trails; c.setTransform(1, 0, 0, 1, 0, 0); c.clearRect(0, 0, S.w * S.dpr, S.h * S.dpr); C.heads.clearRect(0, 0, S.w * S.dpr, S.h * S.dpr); S.heads = [];
  S.prev = null; S.expo = null; bins(); legend(); drawTimeline();
  if (S.mode === 'expo') {
    const list = TR.filter(shown);
    if (S.colour === 'alt') { for (const tr of list) if (tr.am === undefined) { let s = 0; for (let i = tr.off; i < tr.off + tr.n; i++) s += A[i]; tr.am = s / tr.n; } list.sort((a, b) => a.am - b.am); }   // lowest first, the high crossings on top
    else {                                 // the biggest group first, the smallest last, so a minority is not buried under the majority
      const of = COLOURS[S.colour].of, n = {}; for (const tr of list) n[of(tr)] = (n[of(tr)] || 0) + 1;
      list.sort((a, b) => (n[of(b)] - n[of(a)]) || (of(a) - of(b)) || (a.t0 - b.t0));
    }
    S.expo = { list, i: 0, per: Math.max(8, Math.ceil(list.length / 260)), alpha: Math.max(0.05, Math.min(0.5, 700 / Math.max(list.length, 1))) };
  }
}

// ---------------------------------------------------------------- the frame
let lastFrame = performance.now();
function frame(now) {
  const dt = Math.min(0.1, (now - lastFrame) / 1000); lastFrame = now; const d = S.dpr;
  if (S.mode === 'expo') {
    const e = S.expo;
    if (e && e.i < e.list.length) {
      const c = C.trails; c.save(); clip(c); c.lineWidth = 1.1 * d; c.lineJoin = 'round'; c.globalAlpha = S.colour === 'alt' ? Math.min(0.6, e.alpha * 2) : e.alpha;
      for (let n = 0; n < e.per && e.i < e.list.length; n++, e.i++) strokeTrack(c, e.list[e.i], 0, 1e9);
      c.restore(); hud(); drawTimeline();
    }
    requestAnimationFrame(frame); return;
  }
  const day = S.mode === 'day', step = S.playing ? S.speed * 60 * dt : 0;
  let cur;
  if (day) { S.tod += step; if (S.tod >= 86400) { S.tod -= 86400; S.prev = null; clearTrails(); } cur = S.tod; }
  else { S.t += step; if (S.t > S.tLast + 600) { S.t = TR[0].t0; S.prev = null; clearTrails(); } cur = S.t; }
  const prev = S.prev === null ? cur : S.prev; S.prev = cur;
  const tail = Math.min(day ? 300 : 1200, Math.max(150, S.speed * 60 * 0.8));   // seconds of flight drawn behind each aircraft
  const ct = C.trails, ch = C.heads; ch.setTransform(1, 0, 0, 1, 0, 0); ch.clearRect(0, 0, S.w * d, S.h * d); ch.save(); clip(ch); ch.lineCap = 'round'; ch.lineJoin = 'round';
  ct.save(); clip(ct); ct.lineWidth = 1.0 * d; ct.globalAlpha = day ? 0.16 : 0.10; ct.lineJoin = 'round';
  const heads = [];
  for (const tr of TR) {
    let rel = day ? cur - tr.tod : cur - tr.t0;
    if (day && rel < -tail) rel += 86400;                                  // a pass that began before midnight
    if (rel < 0 || rel > tr.dur + tail || !shown(tr)) continue;
    if (S.keep && cur > prev) strokeTrack(ct, tr, rel - (cur - prev), rel);
    const p = at(tr, Math.min(rel, tr.dur)); if (!p) continue;
    const gone = rel > tr.dur, fade = gone ? Math.max(0, 1 - (rel - tr.dur) / tail) : 1;
    ch.strokeStyle = colourOf(tr, p[2]);
    for (let s = 0; s < 5; s++) {                                          // the comet: five stretches, fading towards the tail
      const r1 = rel - tail * s / 5, r0 = rel - tail * (s + 1) / 5; if (r1 < 0 || r0 > tr.dur) continue;
      ch.globalAlpha = (0.85 - s * 0.16) * fade; ch.lineWidth = (2.2 - s * 0.28) * d; strokeTrack(ch, tr, r0, Math.min(r1, tr.dur));
    }
    if (!gone) { const [x, y] = px(p[0], p[1]); ch.globalAlpha = 1; ch.fillStyle = headOf(tr, p[2]); ch.beginPath(); ch.arc(x, y, 2.6 * d, 0, 2 * Math.PI); ch.fill(); heads.push([x / d, y / d, tr, p[2]]); }
  }
  ct.restore(); ch.restore(); S.heads = heads; hud(); drawTimeline();
  requestAnimationFrame(frame);
}
function clearTrails() { C.trails.setTransform(1, 0, 0, 1, 0, 0); C.trails.clearRect(0, 0, S.w * S.dpr, S.h * S.dpr); }

// ---------------------------------------------------------------- panel
function hud() {
  if (S.mode === 'expo') {
    const e = S.expo, f = (t) => { const d = new Date(t * 1000); return MON[d.getMonth()] + ' ' + d.getDate(); };
    $('day').textContent = f(TR[0].t0) + ' – ' + f(S.tLast) + ' · all at once'; $('clock').textContent = S.nDays + ' days';
    $('facts').innerHTML = `<span>Drawn</span><b>${fmt(e ? e.i : 0)} of ${fmt(e ? e.list.length : 0)} passes</b>`; return;
  }
  if (S.mode === 'day') {
    const h = Math.floor(S.tod / 3600), m = Math.floor(S.tod % 3600 / 60);
    $('day').textContent = `Typical day · ${S.nDays} days overlaid`; $('clock').textContent = String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0');
    $('facts').innerHTML = `<span>In the air</span><b>about ${(S.heads.length / S.nDays).toFixed(1)} at this time of day</b><span>Shown</span><b>${S.heads.length}, one for each day it happened</b>`; return;
  }
  const d = new Date(S.t * 1000), fl = lookup(M.flow, S.t), w = lookup(M.wx, S.t);
  $('day').textContent = `${DAYS[d.getDay()]} ${MON[d.getMonth()]} ${d.getDate()}`; $('clock').textContent = hhmm(d);
  let html = `<span>In the air</span><b>${S.heads.length}</b>`;
  if (fl) html += `<span>${esc(AIR)} runways</span><b>${fl[1] === 1 ? RWY[0] : RWY[1]}</b>`;
  if (w && S.t - w[0] < 3 * 3600) {
    html += `<span>Wind</span><b>${w[2] < 1 || w[1] === null ? 'calm' : 'from the ' + compass(w[1]) + ', ' + Math.round(w[2]) + ' kt' + (w[3] ? ' gusting ' + Math.round(w[3]) : '')}</b>`;
    html += `<span>Cloud</span><b>${w[4] === null ? 'no ceiling' : 'ceiling ' + altText(w[4])}${w[5] !== null && w[5] < 6 ? ', visibility ' + (METRIC ? Math.round(w[5] * 1.609 * 10) / 10 + ' km' : w[5] + ' mi') : ''}</b>`;
  }
  $('facts').innerHTML = html;
}
function seg(id, opts, get, set) {
  const el = $(id); el.innerHTML = '';
  for (const [label, val] of opts) { const b = document.createElement('button'); b.textContent = label; b.setAttribute('aria-pressed', String(get() === val)); b.onclick = () => { set(val); seg(id, opts, get, set); }; el.appendChild(b); }
}
function legend() {
  const el = $('legend'), items = COLOURS[S.colour].items(); el.innerHTML = '';
  $('leglbl').textContent = items ? 'Legend · click to hide' : 'Legend';
  if (!items) {
    el.innerHTML = `<div class="ramp">${SEQ.map((c) => `<i style="background:${c}"></i>`).join('')}</div><div class="rampl"><span>near the ground</span><span>${altText(20000)}</span><span>${altText(40000)} and up</span></div>`; return;
  }
  const counts = {}; for (const tr of TR) { const k = COLOURS[S.colour].of(tr); counts[k] = (counts[k] || 0) + 1; }
  for (const [label, k] of items) {
    const b = document.createElement('button'); b.className = 'chip' + (S.hidden.has(k) ? ' off' : ''); b.setAttribute('aria-pressed', String(!S.hidden.has(k)));
    b.innerHTML = `<i style="background:${catColour(k)}"></i>${esc(label)}<span>${fmt(counts[k] || 0)}</span>`;
    b.onclick = () => { S.hidden.has(k) ? S.hidden.delete(k) : S.hidden.add(k); restart(); }; el.appendChild(b);
  }
}
function controls() {
  seg('mode', [['Replay', 'replay'], ['Typical day', 'day'], ['Long exposure', 'expo']], () => S.mode, (v) => { S.mode = v; $('playbox').style.display = v === 'expo' ? 'none' : ''; if (v !== 'expo') { S.playing = true; $('play').textContent = 'Pause'; } restart(); });
  seg('colour', Object.entries(COLOURS).map(([k, v]) => [v.name, k]), () => S.colour, (v) => { S.colour = v; S.hidden.clear(); restart(); });
  const sp = $('speed');     // a dropdown, as six speeds don't fit on one row; it lets go of focus so Space still plays and pauses
  sp.innerHTML = [['1 min / s', 1], ['2 min / s', 2], ['5 min / s', 5], ['20 min / s', 20], ['1 h / s', 60], ['4 h / s', 240]]
    .map(([label, v]) => `<option value="${v}"${v === S.speed ? ' selected' : ''}>${label}</option>`).join('');
  sp.onchange = () => { S.speed = +sp.value; sp.blur(); };
  seg('keep', [['Leave trails', true], ['Comets only', false]], () => S.keep, (v) => { S.keep = v; clearTrails(); });
  seg('zoom', [['Whole area', M.radius_nm], ['Closer in', M.radius_nm / 2]], () => S.zoom, (v) => { S.zoom = v; resize(); });
  $('play').onclick = () => { S.playing = !S.playing; $('play').textContent = S.playing ? 'Pause' : 'Play'; };
  addEventListener('keydown', (e) => { if (e.code === 'Space' && e.target === document.body) { e.preventDefault(); $('play').click(); } });
}
function table() {
  const rows = new Map();
  for (const tr of TR) {
    const d = new Date(tr.t0 * 1000), key = d.getFullYear() * 10000 + d.getMonth() * 100 + d.getDate();
    if (!rows.has(key)) rows.set(key, { d, n: 0, r: new Map(), h: new Array(24).fill(0) });
    const r = rows.get(key); r.n++; r.r.set(tr.activity, (r.r.get(tr.activity) || 0) + 1); r.h[d.getHours()]++;
  }
  const airports = activityAirports.map((ap) => `<th>${esc(ap.id === null ? 'Other airports' : ap.id)}<br>Land</th><th>${esc(ap.id === null ? 'Other airports' : ap.id)}<br>Take off</th>`).join('');
  let html = `<table><thead><tr><th>Day</th><th>All</th>${airports}<th>Local</th><th>Through</th><th>Peak</th></tr></thead><tbody>`;
  for (const r of rows.values()) {
    const bh = r.h.indexOf(Math.max(...r.h)), counts = activityItems.map(([, k]) => `<td>${fmt(r.r.get(k) || 0)}</td>`).join('');
    html += `<tr><td>${DAYS[r.d.getDay()]} ${r.d.getDate()}</td><td>${fmt(r.n)}</td>${counts}<td>${String(bh).padStart(2, '0')}:00</td></tr>`;
  }
  $('table').innerHTML = html + '</tbody></table>';
}

// ---------------------------------------------------------------- timeline: aircraft in the air, every 10 minutes
const BIN = 600;
function bins() {
  const day = S.mode === 'day', n = day ? 144 : Math.round((S.tB - S.tA) / BIN), b = new Float32Array(n);
  for (const tr of TR) {
    if (!shown(tr)) continue;
    const a = day ? tr.tod : tr.t0 - S.tA, e = a + tr.dur;                    // the share of each 10 minutes it was in the air: bins hold "how many at once"
    for (let i = Math.floor(a / BIN); i <= Math.floor(e / BIN); i++) b[day ? i % 144 : Math.min(i, n - 1)] += (Math.min(e, (i + 1) * BIN) - Math.max(a, i * BIN)) / BIN;
  }
  if (day) for (let i = 0; i < n; i++) b[i] /= S.nDays;
  S.bins = b; S.binMax = Math.max(1, ...b);
}
const TL = { l: 46, r: 14, t: 10, b: 30 };
function tlx(t) { const c = $('tl'), d = S.dpr, a = S.mode === 'day' ? 0 : S.tA, span = S.mode === 'day' ? 86400 : S.tB - S.tA; return TL.l * d + (t - a) / span * (c.width - (TL.l + TL.r) * d); }
function tlt(xcss) { const c = $('tl'), a = S.mode === 'day' ? 0 : S.tA, span = S.mode === 'day' ? 86400 : S.tB - S.tA; return a + Math.max(0, Math.min(1, (xcss - TL.l) / (c.clientWidth - TL.l - TL.r))) * span; }
function drawTimeline() {
  const cv = $('tl'), c = C.tl, d = S.dpr, W = cv.width, H = cv.height, day = S.mode === 'day', b = S.bins; if (!b) return;
  c.setTransform(1, 0, 0, 1, 0, 0); c.clearRect(0, 0, W, H);
  const y0 = H - TL.b * d, y1 = TL.t * d, x0 = TL.l * d, x1 = W - TL.r * d, a = day ? 0 : S.tA, span = day ? 86400 : S.tB - S.tA;
  c.font = `${11 * d}px system-ui`; c.fillStyle = '#898781'; c.textAlign = 'right'; c.textBaseline = 'middle';
  c.fillText(S.binMax < 10 ? S.binMax.toFixed(1) : String(Math.round(S.binMax)), x0 - 6 * d, y1 + 4 * d); c.fillText('0', x0 - 6 * d, y0);
  c.save(); c.translate(12 * d, (y0 + y1) / 2); c.rotate(-Math.PI / 2); c.textAlign = 'center'; c.fillText('in the air', 0, 0); c.restore();
  c.beginPath(); c.moveTo(x0, y0);
  for (let i = 0; i < b.length; i++) { const x = x0 + (i + 0.5) / b.length * (x1 - x0); c.lineTo(x, y0 - b[i] / S.binMax * (y0 - y1)); }
  c.lineTo(x1, y0); c.closePath(); c.fillStyle = 'rgba(195,194,183,.28)'; c.fill();
  c.strokeStyle = '#383835'; c.lineWidth = 1 * d; c.beginPath(); c.moveTo(x0, y0 + 0.5); c.lineTo(x1, y0 + 0.5); c.stroke();
  c.textAlign = 'center'; c.textBaseline = 'top'; c.fillStyle = '#c3c2b7';
  if (day) { for (let h = 0; h <= 24; h += 3) c.fillText(String(h).padStart(2, '0') + ':00', tlx(h * 3600), y0 + 13 * d); }
  else {
    for (let t = S.tA; t < S.tB; t += 86400) {
      const dd = new Date((t + 43200) * 1000); c.fillText(`${DAYS[dd.getDay()]} ${dd.getDate()}`, tlx(t + 43200), y0 + 13 * d);
      c.strokeStyle = '#2c2c2a'; c.beginPath(); c.moveTo(tlx(t), y1); c.lineTo(tlx(t), y0); c.stroke();
    }
    // which way the runways were in use: a strip under the axis (also named in the hover and in the panel)
    for (let i = 0; i < M.flow.length; i++) {
      const s = Math.max(M.flow[i][0], S.tA), e = Math.min(i + 1 < M.flow.length ? M.flow[i + 1][0] : S.tLast, S.tB); if (e <= s) continue;
      c.fillStyle = M.flow[i][1] === 1 ? CAT[0] : CAT[1]; c.fillRect(tlx(s), y0 + 4 * d, Math.max(1, tlx(e) - tlx(s) - 2 * d), 4 * d);
    }
  }
  if (S.mode === 'expo') return;
  const x = tlx(day ? S.tod : S.t); c.strokeStyle = '#f0efec'; c.lineWidth = 2 * d; c.beginPath(); c.moveTo(x, y1 - 4 * d); c.lineTo(x, y0 + 10 * d); c.stroke();
  if (S.hoverX !== undefined) { const hx = S.hoverX * d; c.strokeStyle = 'rgba(240,239,236,.4)'; c.lineWidth = 1 * d; c.beginPath(); c.moveTo(hx, y1); c.lineTo(hx, y0); c.stroke(); }
}
function tip(html, x, y) { const el = $('tip'); if (!html) { el.style.display = 'none'; return; } el.innerHTML = html; el.style.display = 'block'; const w = el.offsetWidth, h = el.offsetHeight; el.style.left = Math.min(innerWidth - w - 8, x + 14) + 'px'; el.style.top = Math.max(8, y - h - 12) + 'px'; }
function pointer() {
  const tl = $('tl'); let drag = false;
  const scrub = (e) => { const t = tlt(e.offsetX); if (S.mode === 'day') S.tod = Math.min(86399, t); else if (S.mode === 'replay') S.t = Math.min(S.tLast, Math.max(TR[0].t0, t)); S.prev = null; clearTrails(); };
  tl.onpointerdown = (e) => { if (S.mode === 'expo') return; drag = true; tl.setPointerCapture(e.pointerId); scrub(e); };
  tl.onpointerup = () => { drag = false; };
  tl.onpointermove = (e) => {
    if (drag) scrub(e); S.hoverX = e.offsetX; const t = tlt(e.offsetX), day = S.mode === 'day', i = Math.min(S.bins.length - 1, Math.floor((day ? t : t - S.tA) / BIN));
    let html;
    if (day) html = `<b>${String(Math.floor(t / 3600)).padStart(2, '0')}:${String(Math.floor(t % 3600 / 60)).padStart(2, '0')}</b><br>${S.bins[i].toFixed(1)} aircraft in the air on average`;
    else { const d = new Date(t * 1000), fl = lookup(M.flow, t), w = lookup(M.wx, t);
      html = `<b>${DAYS[d.getDay()]} ${MON[d.getMonth()]} ${d.getDate()}, ${hhmm(d)}</b><br>about ${S.bins[i].toFixed(1)} aircraft in the air` + (fl ? `<br>${esc(AIR)} runways ${fl[1] === 1 ? RWY[0] : RWY[1]}` : '') +
        (w && t - w[0] < 3 * 3600 ? `<br>${w[2] < 1 ? 'calm' : 'wind from the ' + compass(w[1] || 0) + ', ' + Math.round(w[2]) + ' kt'}${w[4] !== null ? ', ceiling ' + altText(w[4]) : ''}` : ''); }
    tip(html, e.clientX, e.clientY); if (S.mode === 'expo') drawTimeline();
  };
  tl.onpointerleave = () => { S.hoverX = undefined; tip(null); if (S.mode === 'expo') drawTimeline(); };
  const top = $('labels'); top.style.pointerEvents = 'auto';
  top.onpointermove = (e) => {
    let best = null, bd = 18;
    for (const h of S.heads) { const dd = Math.hypot(h[0] - e.offsetX, h[1] - e.offsetY); if (dd < bd) { bd = dd; best = h; } }
    if (!best || S.mode === 'expo') { tip(null); return; }
    const tr = best[2]; tip(`<b>${esc(tr.cs) || 'No callsign'}</b>${tr.type ? ' · ' + esc(tr.type) : ''}<br>${altText(best[3] * 25)} · ${esc(tr.role === 0 ? 'Landing at ' + (tr.airport || 'another airport') : tr.role === 1 ? 'Taking off from ' + (tr.airport || 'another airport') : activityLabels.get(tr.activity))}${tr.dest && tr.role !== 0 ? '<br>to ' + esc(tr.dest) : ''}`, e.clientX, e.clientY);
  };
  top.onpointerleave = () => tip(null);
}

if (await load() !== false) {
  controls(); airportControls(); table(); pointer(); connectPreferences(); addEventListener('resize', resize);
  if (document.fonts && document.fonts.ready) await Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 1500))]);
  resize(); requestAnimationFrame(frame);
}
window.historyView = S;
