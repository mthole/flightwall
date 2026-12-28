// flightwall board: the flight page.
//   quiet tier   MAP (default): the area around the house from above, north up, on a pared-down map (rivers, freeways,
//                runways, a few place names: basemap.json, built by area.py) so you can tell where
//                things are in real life. Every aircraft in range is on it; the panel cycles through the nearest four.
//                ?quiet=dome swaps in the SKY DOME instead (centre = straight up, rim = horizon), which shows where
//                to look rather than where things are.
//   flyover      SPLIT-FLAP BOARD: full-screen departures-board takeover while one aircraft is really overhead
//                (the server decides: state.flyover).
// Drawn as DOM + SVG on a fixed stage scaled to the window: 1600 x 1000 with the panel beside the map, or 1000 x 1600
// with the panel under it when the window is taller than it is wide. It only changes when the data does, and the tiles
// flip only when the flight changes: frames are expensive on the wall tablet.
//   new FlightBoard(hostElement, { api, demo, tier, quiet, zoom, build, kiosk })
const MI = 1.15078, CYCLE_MS = 9000, POLL_MS = 4000, FPS = 5;
// The two stages: size, and the map circle's centre and radius. _turn() switches between them, along with the .tall styles.
const WIDE = { W: 1600, H: 1000, CX: 480, CY: 500, R: 430 }, TALL = { W: 1000, H: 1600, CX: 500, CY: 500, R: 462 };
let { W, H, CX, CY, R } = WIDE;
const DIRS = ['North', 'Northeast', 'East', 'Southeast', 'South', 'Southwest', 'West', 'Northwest'];
// Aircraft silhouettes, seen from above, nose up, centred on 0,0 (a narrow-body airliner is about 92 units long).
// Each outline is written as its right-hand half from nose to tail and mirrored, so it cannot come out lopsided;
// engines and propellers are extra boxes in the same path. The server picks the shape and a relative size from the
// aircraft's type (shape_of() in server.py).
const mir = (pts) => 'M' + pts.map((q) => q.join(' ')).join('L') + 'L' + pts.slice(1, -1).reverse().map((q) => -q[0] + ' ' + q[1]).join('L') + 'Z';
const box = (x0, y0, x1, y1) => `M${x0} ${y0}H${x1}V${y1}H${x0}Z`, both = (x0, y0, x1, y1) => box(x0, y0, x1, y1) + box(-x1, y0, -x0, y1);
export const SHAPES = {
  narrow: mir([[0, -46], [4, -42], [6, -34], [6, -9], [46, 14], [46, 21], [6, 12], [5, 32], [17, 42], [17, 47], [2, 44], [0, 46]]) + both(14.5, -12, 20.5, 0),
  wide: mir([[0, -52], [5, -47], [7.5, -38], [7.5, -13], [55, 16], [57, 24], [7.5, 13], [6, 36], [21, 47], [21, 52], [2.5, 49], [0, 52]]) + both(15.5, -20, 23.5, -5),
  jumbo: mir([[0, -54], [6, -49], [8.5, -40], [8.5, -15], [57, 17], [59, 25], [8.5, 14], [7, 38], [22, 49], [22, 54], [3, 51], [0, 54]]) + both(15, -21, 22, -7) + both(32, -11, 38, 2),
  rear: mir([[0, -44], [3.5, -40], [5, -32], [5, -2], [36, 15], [36, 20], [5, 10], [5, 17], [11, 18], [11, 31], [5, 32], [4.5, 36], [15, 40], [15, 45], [2, 43], [0, 45]]),
  turboprop: mir([[0, -42], [3.5, -38], [5, -30], [5, -9], [44, -7], [44, 1], [5, 4], [4, 30], [16, 34], [16, 40], [2, 39], [0, 42]]) + both(13, -19, 19, -6) + both(7, -22, 25, -19.5),
  single: mir([[0, -40], [3, -37], [5, -30], [5, -8], [42, -6], [42, 2], [5, 4], [4, 28], [15, 32], [15, 38], [2, 37], [0, 40]]) + box(-12, -42.5, 12, -40),
  light: mir([[0, -30], [3, -27], [4.5, -22], [4.5, -13], [38, -12], [38, -2], [4.5, -1], [3, 22], [13, 24], [13, 30], [1.5, 29], [0, 31]]) + box(-11, -33, 11, -30.5),
  fighter: mir([[0, -46], [3, -34], [5, -16], [9, -8], [32, 20], [32, 27], [10, 24], [15, 38], [15, 45], [5, 40], [0, 42]]),
  heli: mir([[0, -27], [8, -22], [11.5, -9], [9.5, 5], [3.5, 13], [3, 34], [10, 35], [10, 40], [0, 41]]) + 'M-24.5 -35.5L-22.5 -37.5L24.5 23.5L22.5 25.5Z' + 'M24.5 -35.5L22.5 -37.5L-24.5 23.5L-22.5 25.5Z',
};
const glyph = (shape) => `<path class="b" d="${SHAPES[shape] || SHAPES.narrow}"/>` + (shape === 'heli' ? '<circle class="ring" cy="-6" r="34"/>' : '');
const CITY = { 'DALLAS-FORT WORTH': 'DALLAS', 'FORT LAUDERDALE': 'FT LAUDERDALE', 'SALT LAKE CITY': 'SALT LAKE', 'MINNEAPOLIS-SAINT PAUL': 'MINNEAPOLIS',
  'SAN FRANCISCO': 'SAN FRANCISCO', 'WASHINGTON, D.C.': 'WASHINGTON', 'NEW YORK CITY': 'NEW YORK' };
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const up = (s) => String(s == null ? '' : s).toUpperCase().normalize('NFD').replace(/[̀-ͯ]/g, '');
const city = (s) => CITY[up(s)] || up(s);
const dirWord = (brg) => DIRS[Math.floor(((brg + 22.5) % 360) / 45)];
const altColor = (a) => (a.kind === 'military' ? '#ff6b6b' : a.alt < 10000 ? '#ffcf5a' : a.alt < 25000 ? '#7ee0a2' : '#7cc0ff');
const howHigh = (el) => (el >= 78 ? 'straight up' : el >= 55 ? 'nearly overhead' : el >= 30 ? 'halfway up the sky' : el >= 12 ? 'low over the trees' : 'low on the horizon');
// Units: imperial, or metric when the server says so (Home Assistant's unit system, or "units" in config.json)
let METRIC = false;
const altNum = (alt) => (METRIC ? Math.round(alt * 0.3048 / 50) * 50 : Math.round(alt / 100) * 100).toLocaleString('en-US');
const ALT_U = () => (METRIC ? ' m' : ' ft');
const DIST = () => (METRIC ? 1.852 : MI);               // display units per nautical mile
const DIST_U = () => (METRIC ? 'km' : 'mi');
const ftText = (a) => altNum(a.alt) + ALT_U() + (a.vs > 400 ? ' ↑' : a.vs < -400 ? ' ↓' : '');
const miText = (nm) => { const m = nm * DIST(); return (m < 9.5 ? String(Math.round(m * 2) / 2) : String(Math.round(m))) + ' ' + DIST_U(); };
const etaText = (m) => { if (m < 60) return Math.max(1, m) + ' min'; const r = Math.round(m / 5) * 5; return Math.floor(r / 60) + ' h ' + String(r % 60).padStart(2, '0') + ' min'; };
const kindWord = (a) => (a.kind === 'heli' ? 'Helicopter' : a.kind === 'military' ? 'Military' : a.kind === 'light' ? 'Local flight' : 'Private flight');

const CSS = `
@font-face { font-family: BC; font-weight: 500; src: url('BASEBarlowCondensed-Medium.ttf'); }
@font-face { font-family: BC; font-weight: 600; src: url('BASEBarlowCondensed-SemiBold.ttf'); }
@font-face { font-family: BC; font-weight: 800; src: url('BASEBarlowCondensed-ExtraBold.ttf'); }
.fb { position: absolute; inset: 0; overflow: hidden; background: #04060a; color: #e8eaed; font-family: BC, 'Roboto Condensed', 'Arial Narrow', sans-serif; user-select: none; -webkit-user-select: none; }
.fb .stage { position: absolute; left: 0; top: 0; width: 1600px; height: 1000px; transform-origin: 0 0; }
.fb .tier { position: absolute; inset: 0; opacity: 0; visibility: hidden; transition: opacity .35s, visibility 0s .35s; }
.fb .tier.on { opacity: 1; visibility: visible; transition: opacity .35s; }
/* sky dome */
.fb .dome { background: radial-gradient(1200px 900px at 30% 50%, #0b1220, #04060a); }
.fb .dome svg { position: absolute; inset: 0; }
.fb .dome .p { position: absolute; left: 985px; right: 50px; white-space: nowrap; }
.fb .dome .clock { top: 34px; text-align: right; font-weight: 500; font-size: 44px; color: #8793a5; letter-spacing: .04em; }
.fb .dome .air { top: 84px; font-weight: 600; font-size: 70px; letter-spacing: .05em; text-transform: uppercase; overflow: hidden; text-overflow: clip; }
.fb .dome .route { top: 172px; font-weight: 800; font-size: 158px; line-height: 1; color: #ffcf5a; }
.fb .dome .route em { font-style: normal; color: #fff; font-size: 84px; vertical-align: 24px; margin: 0 4px; }
.fb .dome .city { top: 348px; font-weight: 500; font-size: 46px; letter-spacing: .06em; text-transform: uppercase; color: #b9c3d2; overflow: hidden; }
.fb .dome .eta { top: 406px; font-weight: 600; font-size: 44px; letter-spacing: .05em; text-transform: uppercase; color: #ffcf5a; }
.fb .dome .eta b { font-weight: inherit; }
.fb .dome .look { top: 488px; font-weight: 800; font-size: 124px; line-height: 1; text-transform: uppercase; color: #7ee0a2; }
.fb .dome .look i { display: block; font-style: normal; font-weight: 500; font-size: 30px; letter-spacing: .2em; color: #8793a5; margin-bottom: 8px; }
.fb .dome .look small { display: block; font-weight: 600; font-size: 58px; color: #e8eaed; letter-spacing: .03em; margin-top: 12px; }
.fb .dome .meta { top: 802px; font-weight: 600; font-size: 64px; letter-spacing: .03em; text-transform: uppercase; }
.fb .dome .meta small { display: block; font-weight: 500; font-size: 30px; letter-spacing: .2em; color: #8793a5; }
.fb .dome .meta small i { font-style: normal; }
.fb .dome .pager { top: 936px; display: flex; gap: 14px; align-items: center; }
.fb .dome .pager b { width: 16px; height: 16px; border-radius: 50%; background: #2a3546; }
.fb .dome .pager b.on { background: #e8eaed; }
.fb .dome .pager span { margin-left: auto; font-weight: 500; font-size: 20px; letter-spacing: .1em; color: #55607a; }
.fb .dome .info { transition: opacity .22s ease, transform .22s ease; }
.fb .dome .info.out { opacity: 0; transform: translateY(14px); }
.fb .dome .spot { opacity: 0; transition: opacity .6s; }
.fb .dome .spot.on { opacity: 1; }
.fb .dome .trail { transition: opacity .25s; }
.fb .dome .trail path { fill: none; stroke: #ffcf5a; stroke-linecap: round; stroke-linejoin: round; }
.fb .dome .trail .past { stroke-width: 8; opacity: .9; }
.fb .dome .trail .ahead { stroke-width: 6; stroke-dasharray: 4 20; opacity: .8; }
.fb .dome .trail .ahead.guess { opacity: .38; }
.fb .dome .ac .sc { transform: scale(var(--ks, .4)); opacity: .55; transition: transform .5s ease, opacity .5s ease; }
.fb .dome .ac.cur .sc { transform: scale(var(--k, 1.15)); opacity: 1; }
.fb .dome .ac .b { fill: currentColor; stroke: #0a1626; stroke-width: 5; stroke-linejoin: round; paint-order: stroke; transition: fill .5s ease; }
.fb .dome .ac .ring { fill: none; stroke: currentColor; stroke-width: 3.5; opacity: .65; }
.fb .dome .ac.cur { color: #fff !important; }
.fb .dome .ac .halo { fill: #ffcf5a; opacity: 0; transition: opacity .5s ease; }
.fb .dome .ac.cur .halo { opacity: .16; }
.fb .dome .ac { transition: opacity .6s; }
.fb .dome .ac.new { opacity: 0; }
.fb .dome .quiet { top: 330px; font-weight: 800; font-size: 150px; line-height: 1.05; color: #2f3d55; text-transform: uppercase; white-space: normal; }
.fb .dome .quiet small { display: block; font-weight: 500; font-size: 46px; letter-spacing: .06em; color: #55607a; margin-top: 18px; }
/* split-flap */
.fb .flap { background: #0a0a0b; }
.fb .flap .frame { position: absolute; inset: 26px; border-radius: 26px; background: linear-gradient(#17181b, #0d0e10); box-shadow: inset 0 0 0 2px #2a2c31, inset 0 0 60px #000; }
.fb .flap .lbl { position: absolute; font-weight: 600; font-size: 26px; letter-spacing: .22em; color: #f2c230; }
.fb .flap .row { position: absolute; display: flex; gap: 6px; perspective: 600px; }
.fb .flap .t { position: relative; width: 52px; height: 82px; border-radius: 6px; font-weight: 800; font-size: 74px; line-height: 82px; text-align: center; color: #f4f1e8;
  background: linear-gradient(#2b2d32 0%, #202226 49%, #050506 49.6%, #050506 50.6%, #1d1f23 51.2%, #141518 100%); box-shadow: inset 0 1px 0 #44474e, 0 2px 0 #000; }
.fb .flap .row.y .t { color: #f2c230; }
.fb .flap .row.xl { gap: 10px; }
.fb .flap .row.xl .t { width: 202px; height: 292px; border-radius: 16px; font-size: 286px; line-height: 292px; }
.fb .flap .t svg { position: absolute; left: 14%; top: 22%; width: 72%; height: 56%; }
.fb .flap .dial { position: absolute; left: 1262px; top: 682px; width: 250px; height: 250px; }
.fb .flap [data-lbl=flight] { left: 70px; top: 52px; }    .fb .flap [data-row=flight] { left: 70px; top: 90px; }
.fb .flap [data-lbl=type] { right: 70px; top: 52px; }     .fb .flap [data-row=type] { right: 70px; top: 90px; }
.fb .flap [data-row=hero] { left: 66px; top: 200px; }
.fb .flap [data-lbl=a] { left: 70px; top: 518px; }        .fb .flap [data-row=from] { left: 70px; top: 554px; }
.fb .flap [data-lbl=b] { right: 70px; top: 518px; }       .fb .flap [data-row=to] { right: 70px; top: 554px; }
.fb .flap [data-lbl=alt] { left: 70px; top: 662px; }      .fb .flap [data-row=alt] { left: 70px; top: 698px; }
.fb .flap [data-lbl=dist] { left: 640px; top: 662px; }    .fb .flap [data-row=dist] { left: 640px; top: 698px; }
.fb .flap [data-lbl=eta] { left: 70px; top: 806px; }      .fb .flap [data-row=eta] { left: 70px; top: 842px; }
.fb .flap [data-lbl=look] { left: 640px; top: 806px; }    .fb .flap [data-row=look] { left: 640px; top: 842px; }
.fb .flap .t.go { animation: fbflip .46s both; animation-delay: calc(var(--i) * 26ms); }
@keyframes fbflip { 0% { transform: rotateX(88deg); filter: brightness(.3); } 60% { transform: rotateX(-12deg); } 100% { transform: none; filter: none; } }
/* portrait: the panel under the map, and the split-flap board as one column with the dial beside the short rows */
.fb.tall .stage { width: 1000px; height: 1600px; }
.fb.tall .dome { background: radial-gradient(500px 500px at 50% 500px, #0b1220, #04060a); }   /* (fades out inside the stage: no seam against the margins) */
.fb.tall .dome .p { left: 50px; right: 50px; }
.fb.tall .dome .clock { top: 24px; }
.fb.tall .dome .air { top: 984px; }
.fb.tall .dome .air.e { right: 330px; }
.fb.tall .dome .route { top: 1068px; font-size: 170px; }
.fb.tall .dome .city { top: 1244px; }
.fb.tall .dome .eta { top: 948px; left: auto; text-align: right; font-size: 30px; font-weight: 500; letter-spacing: .2em; color: #8793a5; }
.fb.tall .dome .eta b { display: block; font-weight: 600; font-size: 64px; line-height: 1.1; letter-spacing: .03em; color: #ffcf5a; }
.fb.tall .dome .look { top: 1332px; right: 480px; font-size: 98px; }
.fb.tall .dome .look small { font-size: 46px; margin-top: 11px; }
.fb.tall .dome .meta { top: 1332px; left: 540px; font-size: 84px; line-height: 98px; }
.fb.tall .dome .meta small { line-height: 1; margin-bottom: 8px; overflow: hidden; text-overflow: ellipsis; }
.fb.tall .dome .meta small i { display: none; }
.fb.tall .dome .meta small span { position: absolute; left: 0; top: 146px; font-weight: 600; font-size: 46px; letter-spacing: .03em; color: #e8eaed; }
.fb.tall .dome .pager { top: 1552px; }
.fb.tall .dome .quiet { top: 1090px; }
.fb.tall .flap .t { width: 57px; height: 90px; font-size: 81px; line-height: 90px; }
.fb.tall .flap .row.xl .t { width: 117px; height: 169px; border-radius: 10px; font-size: 166px; line-height: 169px; }
.fb.tall .flap .lbl, .fb.tall .flap .row { left: 60px; right: auto; }
.fb.tall .flap [data-lbl=flight] { top: 62px; }     .fb.tall .flap [data-row=flight] { top: 98px; }
.fb.tall .flap [data-lbl=type] { top: 221px; }      .fb.tall .flap [data-row=type] { top: 257px; }
.fb.tall .flap [data-row=hero] { top: 386px; }
.fb.tall .flap [data-lbl=a] { top: 594px; }         .fb.tall .flap [data-row=from] { top: 630px; }
.fb.tall .flap [data-lbl=b] { top: 753px; }         .fb.tall .flap [data-row=to] { top: 789px; }
.fb.tall .flap [data-lbl=alt] { top: 912px; }       .fb.tall .flap [data-row=alt] { top: 948px; }
.fb.tall .flap [data-lbl=dist] { top: 1071px; }     .fb.tall .flap [data-row=dist] { top: 1107px; }
.fb.tall .flap [data-lbl=eta] { top: 1230px; }      .fb.tall .flap [data-row=eta] { top: 1266px; }
.fb.tall .flap [data-lbl=look] { top: 1389px; }     .fb.tall .flap [data-row=look] { top: 1425px; }
.fb.tall .flap .dial { left: 586px; top: 1056px; width: 350px; height: 350px; }
`;

export class FlightBoard {
  constructor(host, opts = {}) {
    this.api = (opts.api || '').replace(/\/$/, ''); this.demo = opts.demo || null; this.forceTier = opts.tier || null;
    this.quiet = opts.quiet === 'dome' ? 'dome' : 'map'; this.base = null; this.statKey = ''; this.zoom = +opts.zoom || null; this.build = opts.build || null; this.kiosk = !!opts.kiosk; this.rot = []; this.lastIdx = 0;
    this.acs = new Map(); this.curId = null; this.trailId = null; this.spot = null; this.lastFrame = 0;
    this.state = null; this.got = 0; this.failed = 0; this.idx = 0; this.cycleAt = performance.now(); this.tier = null; this.flapKey = null;
    const st = document.createElement('style'); st.textContent = CSS.replace(/BASE/g, this.api ? this.api + '/' : ''); document.head.appendChild(st);
    host.innerHTML = `<div class="fb"><div class="stage">
      <div class="tier dome"><svg viewBox="0 0 1600 1000"><g class="stat"></g>
        <defs><radialGradient id="fbspot" gradientUnits="userSpaceOnUse" cx="${CX}" cy="${CY}" r="560"><stop offset="0" stop-color="#03050a" stop-opacity="0"/><stop offset=".3" stop-color="#03050a" stop-opacity="0"/><stop offset="1" stop-color="#03050a" stop-opacity=".72"/></radialGradient></defs>
        <circle class="spot" cx="${CX}" cy="${CY}" r="${R - 2}" fill="url(#fbspot)"/>
        <g class="trail" clip-path="url(#fbclip)"><path class="past"/><path class="ahead"/></g><g class="acs"></g></svg>
        <div class="panel"><div class="p clock"></div><div class="info"></div><div class="p pager"></div></div></div>
      <div class="tier flap"><div class="frame"></div>${this._flapStatic()}</div></div></div>`;
    this.root = host.firstElementChild; this.stage = this.root.firstElementChild;
    this.dome = this.stage.querySelector('.dome'); this.stat = this.dome.querySelector('.stat'); this.panel = this.dome.querySelector('.panel');
    const $ = (q) => this.dome.querySelector(q); this.el = { svg: $('svg'), acs: $('.acs'), trail: $('.trail'), past: $('.past'), ahead: $('.ahead'), spot: $('.spot'), grad: $('#fbspot'), clock: $('.clock'), info: $('.info'), pager: $('.pager') };
    if (this.quiet === 'map') this._loadBase();
    this.flap = this.stage.querySelector('.flap');
    this.tall = false;
    this._fit = () => {
      const w = this.root.clientWidth, h = this.root.clientHeight;
      if (w && h && (h > w) !== this.tall) this._turn(h > w);      // (0 x 0 while the dashboard has the card hidden: leave it)
      this.scale = Math.min(w / W, h / H); this._place();
    };
    addEventListener('resize', this._fit); this._fit();
    document.addEventListener('visibilitychange', () => { if (!document.hidden) this._poll(); });
    this.root.addEventListener('click', () => {
      // on the wall tablet (the HA card adds ?kiosk=1) there is no other way out: a tap means "back to the hub".
      // Anywhere else, phone included, a tap steps to the next aircraft.
      if (this.kiosk) { fetch(this.api + '/api/dismiss', { method: 'POST', headers: { 'X-Flightwall-Request': 'dismiss' } }).catch(() => {}); return; }
      this.idx++; this.cycleAt = performance.now(); this.draw();
    });
    this.draw(); this._poll();
    this._timer = setInterval(() => this._tick(), 1000);
    this._loop = setInterval(() => this._frame(), 1000 / FPS);       // slow, steady glide; see _frame
  }

  destroy() { clearInterval(this._timer); clearInterval(this._loop); clearTimeout(this._pollT); removeEventListener('resize', this._fit); }

  _turn(tall) {                       // portrait <-> landscape, also live when a tablet is rotated: redraw everything on the other stage
    ({ W, H, CX, CY, R } = tall ? TALL : WIDE); this.tall = tall; this.root.classList.toggle('tall', tall);
    const E = this.el; E.svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    E.spot.setAttribute('cx', CX); E.spot.setAttribute('cy', CY); E.spot.setAttribute('r', R - 2);
    this.statKey = null; this.spot = null; this.aheadOf = null; for (const o of this.acs.values()) o.x = null;      // place, don't glide
    this.draw();
  }

  _place() {                          // letterbox the stage; nudge it a few px every 3 min so nothing static burns in
    const k = Math.floor(Date.now() / 180000) % 4, dx = [0, 3, 3, 0][k], dy = [0, 0, 3, 3][k], s = this.scale;
    this.stage.style.transform = `translate(${(this.root.clientWidth - W * s) / 2 + dx}px, ${(this.root.clientHeight - H * s) / 2 + dy}px) scale(${s})`;
  }

  async _poll() {
    clearTimeout(this._pollT);
    if (document.hidden) return;
    try {
      const r = await fetch(this.api + '/api/state' + (this.demo ? '?demo=' + encodeURIComponent(this.demo) : ''), { cache: 'no-store', signal: AbortSignal.timeout ? AbortSignal.timeout(8000) : undefined });
      this.state = await r.json(); this.got = performance.now(); this.failed = 0;
      if ((this.state.units === 'metric') !== METRIC) { METRIC = this.state.units === 'metric'; this.statKey = null; }
      // The server has a newer page than the one running here (the wall tablet's browser serves cached copies whatever
      // the headers say): load it under a new address, which no cache has.
      const q = new URLSearchParams(location.search), b = this.state.build;
      if (this.build && b && b !== this.build && q.get('v') !== b) { q.set('v', b); location.replace(location.pathname + '?' + q); return; }
    } catch (e) { this.failed++; }
    this.draw();
    this._pollT = setTimeout(() => this._poll(), POLL_MS);
  }

  _tick() {
    const now = performance.now(), min = new Date().getMinutes();
    let dirty = false;
    if (now - this.cycleAt > CYCLE_MS) { this.idx++; this.cycleAt = now; dirty = true; }
    if (min !== this._min) { this._min = min; dirty = true; this._place(); }
    if (dirty && !document.hidden && this.tier === 'dome') this.draw();
  }

  draw() {
    const s = this.state;
    const stale = !s || this.failed >= 3 || s.ok === false || (performance.now() - this.got) / 1000 + (s.age || 0) > 60;
    const fly = s && !stale && s.flyover && this.forceTier !== 'scope' ?   // (never hold a takeover on old data)
      s.ac.find((a) => a.id === s.flyover.id) : null;
    const tier = fly ? 'flap' : 'dome';
    if (fly) this.drawFlap(fly, tier !== this.tier); else this.drawDome(s, stale);
    if (tier !== this.tier) { this.dome.classList.toggle('on', tier === 'dome'); this.flap.classList.toggle('on', tier === 'flap'); this.tier = tier; if (tier === 'dome') this.flapKey = null; }
  }

  // ---------------------------------------------------------------- sky dome
  // elevation -> radius. Square-root scale: most traffic is low in the sky, and a linear dome would pile it on the rim.
  _r(el) { return R * (1 - Math.sqrt(Math.max(0, Math.min(90, el)) / 90)); }
  _sky(x, y, alt) {                   // nm east/north of home + altitude -> [px, py, elevation]
    const d = Math.hypot(x, y), el = Math.atan2(Math.max(alt - ((this.state && this.state.home_elev_ft) || 0), 0) / 6076.12, Math.max(d, 0.01)) * 180 / Math.PI;
    if (this.quiet === 'map') { const k = R / this._scope(); return [CX + x * k, CY - y * k, el]; }      // plan view: where it is
    const az = Math.atan2(x, y), r = this._r(el);                                                        // dome: where to look
    return [CX + r * Math.sin(az), CY - r * Math.cos(az), el];
  }
  // how far out the view reaches (nm): the map is zoomed in (config map_nm, or ?zoom=), the dome takes everything in range
  _scope() { const s = this.state || {}; return this.quiet === 'map' ? this.zoom || s.map_nm || 12 : s.scope_nm || 20; }
  _now(a) { const dt = Math.min(20, (this.state.age || 0) + (performance.now() - this.got) / 1000) / 3600; return [a.x + a.vx * dt, a.y + a.vy * dt]; }
  _loadBase(wait = 30000) {          // the map; on a new install it is still being built, so keep asking until it is there
    fetch(this.api + '/basemap.json', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).catch(() => null).then((b) => {
      if (b) { this.base = b; this.statKey = null; this.draw(); } else setTimeout(() => this._loadBase(Math.min(wait * 2, 300000)), wait);
    });
  }
  _clock() { const d = new Date(); let h = d.getHours() % 12; if (h === 0) h = 12; return h + ':' + String(d.getMinutes()).padStart(2, '0'); }

  _skyStatic() {
    let stars = '', seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    for (let k = 0; k < 90; k++) { const a = rnd() * 6.283, r = Math.sqrt(rnd()) * R * 0.98; stars += `<circle cx="${(CX + r * Math.cos(a)).toFixed(0)}" cy="${(CY + r * Math.sin(a)).toFixed(0)}" r="${(0.8 + rnd() * 1.6).toFixed(1)}" fill="#fff" opacity="${(0.2 + rnd() * 0.45).toFixed(2)}"/>`; }
    const ring = (el) => { const r = this._r(el); return `<circle cx="${CX}" cy="${CY}" r="${r.toFixed(1)}" fill="none" stroke="#fff" stroke-opacity=".2" stroke-width="2" stroke-dasharray="6 12"/><text x="${(CX + r * 0.7071 + 8).toFixed(0)}" y="${(CY - r * 0.7071 - 6).toFixed(0)}" font-family="BC" font-weight="500" font-size="24" fill="#7f93b3">${el}°</text>`; };
    return `<defs><radialGradient id="fbsky"><stop offset="0" stop-color="#0a1a3a"/><stop offset=".75" stop-color="#16345f"/><stop offset="1" stop-color="#2c5788"/></radialGradient>
      <clipPath id="fbclip"><circle cx="${CX}" cy="${CY}" r="${R}"/></clipPath></defs>
      <circle cx="${CX}" cy="${CY}" r="${R}" fill="url(#fbsky)" stroke="#6f93c4" stroke-width="5"/>${stars}${ring(10)}${ring(30)}${ring(60)}
      <g font-family="BC" font-weight="800" font-size="50" fill="#9fb6d6" text-anchor="middle"><text x="${CX}" y="${CY - R + 62}">N</text><text x="${CX + R - 40}" y="${CY + 17}">E</text><text x="${CX}" y="${CY + R - 28}">S</text><text x="${CX - R + 40}" y="${CY + 17}">W</text></g>
      <path d="M${CX - 20} ${CY + 15} V${CY - 5} L${CX} ${CY - 24} L${CX + 20} ${CY - 5} V${CY + 15} Z" fill="#e8eaed"/>`;
  }

  _mapStatic() {
    const s = this.state || {}, k = R / this._scope(), b = this.base, halo = 'paint-order="stroke" stroke="#0a1626" stroke-width="6" stroke-linejoin="round"';
    const ring = (mi) => { const r = mi / DIST() * k; return r > R ? '' : `<circle cx="${CX}" cy="${CY}" r="${r.toFixed(1)}" fill="none" stroke="#fff" stroke-opacity=".14" stroke-width="2" stroke-dasharray="6 12"/><text x="${(CX - r * 0.7071 - 6).toFixed(0)}" y="${(CY - r * 0.7071 - 4).toFixed(0)}" text-anchor="end" font-family="BC" font-weight="500" font-size="24" fill="#8fa3c2" fill-opacity=".7" ${halo}>${mi} ${DIST_U()}</text>`; };
    const geo = b ? `<g transform="translate(${CX} ${CY}) scale(${(k / 100).toFixed(5)})" fill="none" stroke-linecap="round" stroke-linejoin="round">
        <path d="${b.water}" fill="#1f5a94" fill-rule="evenodd"/><path d="${b.rivers}" stroke="#1f5a94" stroke-opacity=".6" stroke-width="1.6" vector-effect="non-scaling-stroke"/>
        <path d="${b.motorways}" stroke="#ffcf8a" stroke-opacity=".3" stroke-width="2.2" vector-effect="non-scaling-stroke"/>
        <path d="${b.runways}" stroke="#fff" stroke-width="4.5" stroke-linecap="butt" vector-effect="non-scaling-stroke"/></g>` : '';
    // a town label sits under the town, but drops lower when an airport's code would sit on it (Vancouver and VUO)
    const clash = (p) => (s.marks || []).some((m) => Math.abs(m.y - p.y) * k < 36 && (m.x - p.x) * k > -40 && (m.x - p.x) * k < 140);
    const places = (s.places || []).filter((p) => Math.hypot(p.x, p.y) < this._scope() * 0.85).map((p) => `<text x="${(CX + p.x * k).toFixed(0)}" y="${(CY - p.y * k + (clash(p) ? 44 : 9)).toFixed(0)}" text-anchor="${p.anchor || 'middle'}" font-family="BC" font-weight="600" font-size="${p.big ? 32 : 25}" letter-spacing="3" fill="#cfdbee" fill-opacity="${p.big ? 0.7 : 0.48}" ${halo}>${esc(up(p.name))}</text>`).join('');
    const ports = (s.marks || []).filter((m) => Math.hypot(m.x, m.y) < this._scope() * 0.93).map((m) => `<text x="${(CX + m.x * k + 14).toFixed(0)}" y="${(CY - m.y * k - 10).toFixed(0)}" font-family="BC" font-weight="800" font-size="28" letter-spacing="2" fill="#fff" fill-opacity=".85" ${halo}>${esc(m.id)}</text>`).join('');
    const marks = (s.landmarks || []).map((m) => { const a = m.brg * Math.PI / 180, sx = Math.sin(a), cy = -Math.cos(a), right = sx >= 0;
      return `<path d="M${(CX + sx * (R - 3)).toFixed(0)} ${(CY + cy * (R - 3)).toFixed(0)} l${(-sx * 20 - cy * 9).toFixed(1)} ${(-cy * 20 + sx * 9).toFixed(1)} l${(cy * 18).toFixed(1)} ${(-sx * 18).toFixed(1)} Z" fill="#9fb6d6"/>
        <text x="${(CX + sx * (R - 34)).toFixed(0)}" y="${(CY + cy * (R - 34) + 9).toFixed(0)}" text-anchor="${right ? 'end' : 'start'}" font-family="BC" font-weight="600" font-size="24" letter-spacing="2" fill="#9fb6d6" ${halo}>${esc(up(m.name))}</text>`; }).join('');
    return `<defs><radialGradient id="fbland"><stop offset="0" stop-color="#12284a"/><stop offset="1" stop-color="#0c1c36"/></radialGradient>
      <radialGradient id="fbvig"><stop offset=".72" stop-color="#04060a" stop-opacity="0"/><stop offset="1" stop-color="#04060a" stop-opacity=".5"/></radialGradient>
      <clipPath id="fbclip"><circle cx="${CX}" cy="${CY}" r="${R}"/></clipPath></defs>
      <circle cx="${CX}" cy="${CY}" r="${R}" fill="url(#fbland)"/>
      <g clip-path="url(#fbclip)">${geo}<circle cx="${CX}" cy="${CY}" r="${R}" fill="url(#fbvig)"/>${(METRIC ? [5, 15, 30] : [5, 10, 20]).map(ring).join('')}${places}${ports}</g>
      <circle cx="${CX}" cy="${CY}" r="${R}" fill="none" stroke="#6f93c4" stroke-width="5"/>${marks}
      <g font-family="BC" font-weight="800" font-size="50" fill="#9fb6d6" text-anchor="middle" ${halo}><text x="${CX}" y="${CY - R + 62}">N</text><text x="${CX + R - 40}" y="${CY + 17}">E</text><text x="${CX}" y="${CY + R - 28}">S</text><text x="${CX - R + 40}" y="${CY + 17}">W</text></g>
      <circle cx="${CX}" cy="${CY}" r="13" fill="#0a1626"/><path d="M${CX - 13} ${CY + 10} V${CY - 3} L${CX} ${CY - 15} L${CX + 13} ${CY - 3} V${CY + 10} Z" fill="#fff"/>`;
  }

  // Data sync (every poll, and when the highlight moves on): which aircraft exist, which one is featured, the panel.
  // Positions are NOT set here: _frame glides them.
  drawDome(s, stale) {
    const key = this.quiet + (this.base ? 'b' : '') + this._scope() + JSON.stringify([(s && s.places) || 0, (s && s.landmarks) || 0, (s && s.marks) || 0]);
    if (key !== this.statKey) { this.statKey = key; this.stat.innerHTML = this.quiet === 'map' ? this._mapStatic() : this._skyStatic(); }
    const E = this.el, credit = `<span>${((s && s.feed) || 'adsb.fi').toUpperCase()}${s && s.aeroapi && s.aeroapi.on ? ' · FLIGHTAWARE' : ''}${this.quiet === 'map' ? ' · © OPENSTREETMAP' : ''}</span>`;
    E.clock.textContent = this._clock();
    const scope = this._scope(), list = stale ? [] : s.ac.filter((a) => a.dist <= scope);
    // Who gets the spotlight: the most interesting few (the server scores them: high in the sky, coming our way,
    // unusual), not simply the nearest. The set is sticky, so it does not reshuffle on every report: a member stays
    // while it is still in the top six, and newcomers fill the gaps.
    const ranked = list.slice().sort((a, b) => (b.score ?? -b.dist) - (a.score ?? -a.dist)), worth = ranked.filter((a) => (a.score ?? 0) >= 0);
    const pool = worth.length ? worth : ranked.slice(0, 1), top = new Set(pool.slice(0, 6).map((a) => a.id));
    this.rot = this.rot.filter((id) => top.has(id));
    for (const a of pool) { if (this.rot.length >= 4) break; if (!this.rot.includes(a.id)) this.rot.push(a.id); }
    let pick = this.curId;
    if (!this.rot.includes(pick)) pick = this.rot[0] ?? null;
    else if (this.idx !== this.lastIdx) pick = this.rot[(this.rot.indexOf(pick) + 1) % this.rot.length];
    this.lastIdx = this.idx;
    const cur = pick ? list.find((a) => a.id === pick) : null, near = this.rot.map((id) => list.find((a) => a.id === id)).filter(Boolean);
    this.list = list;

    const seen = new Set();                                   // one persistent element per aircraft, so it can glide and cross-fade
    for (const a of list) {
      seen.add(a.id); let o = this.acs.get(a.id);
      if (!o) {
        const g = document.createElementNS('http://www.w3.org/2000/svg', 'g'); g.setAttribute('class', 'ac new');
        g.innerHTML = `<circle class="halo" r="72"/><g class="sc">${glyph(a.shape)}</g>`; E.acs.appendChild(g);
        const k = a.size || 1; g.style.setProperty('--k', (1.15 * k).toFixed(2)); g.style.setProperty('--ks', Math.max(0.34, 0.42 * k).toFixed(2));
        o = { g, x: null, y: null }; this.acs.set(a.id, o);
        requestAnimationFrame(() => g.classList.remove('new'));                                       // fade in
      }
      o.a = a; o.g.style.color = altColor(a); o.g.classList.toggle('cur', a === cur);
    }
    for (const [id, o] of this.acs) if (!seen.has(id)) { o.g.remove(); this.acs.delete(id); }

    const id = cur ? cur.id : null, changed = id !== this.curId; this.curId = id;
    E.spot.classList.toggle('on', !!cur);
    if (changed) {                                            // the highlight moved on: hand over rather than jump
      E.trail.style.opacity = 0; E.info.classList.add('out');
      clearTimeout(this._swapT);
      this._swapT = setTimeout(() => { this.trailId = id; this._info(s, stale, cur, scope); E.trail.style.opacity = 1; E.info.classList.remove('out'); this._frame(); }, this.trailId === null && !E.info.innerHTML ? 0 : 230);
      this._burst(750);                                       // a short run of real frames while the spotlight slides across
    } else if (!E.info.classList.contains('out')) this._info(s, stale, cur, scope);
    E.pager.innerHTML = near.map((n) => `<b class="${n === cur ? 'on' : ''}"></b>`).join('') + credit;
    this._frame();
  }

  _info(s, stale, a, scope) {
    if (stale) { this.el.info.innerHTML = `<div class="p quiet">No data<small>waiting for the aircraft feed</small></div>`; return; }
    if (!a) { this.el.info.innerHTML = `<div class="p quiet">Quiet skies<small>nothing within ${Math.round(scope * DIST())} ${METRIC ? 'kilometres' : 'miles'}</small></div>`; return; }
    const el = a.elev;
    const route = a.route ? `${esc(up(a.route.o.iata).slice(0, 4))}<em>→</em>${esc(up(a.route.d.iata).slice(0, 4))}` : esc(up(a.code || a.cs).slice(0, 8));
    const sub = a.route ? `${esc(city(a.route.o.city))} to ${esc(city(a.route.d.city))}` : a.airline ? '' : esc(a.op || kindWord(a));   // an airliner without a trustworthy route just shows its flight number
    this.el.info.innerHTML = `<div class="p air${a.eta_min == null ? '' : ' e'}">${esc(a.airline ? a.flight : a.type_name || a.type)}</div>
      <div class="p route">${route}</div><div class="p city">${sub}</div><div class="p eta">${a.eta_min == null ? '' : `Lands in <b>${etaText(a.eta_min)}</b>`}</div>
      <div class="p look"><i>LOOK</i>${el >= 78 ? 'Up' : dirWord(a.brg)}<small>${howHigh(el)}</small></div>
      <div class="p meta"><small>${esc(a.airline ? a.type_name || a.type : a.reg || a.cs)}<i> · </i><span>${miText(a.dist)} away</span></small>${ftText(a)}</div>`;
  }

  _burst(ms) { const end = performance.now() + ms, step = () => { this._frame(); if (performance.now() < end) requestAnimationFrame(step); }; requestAnimationFrame(step); }

  // Movement. Runs at FPS (5) frames a second, plus short bursts at the screen's own rate during a hand-over.
  // Aircraft cross the map at 1-5 px a second, so 5 small steps a second already reads as a glide, and every extra frame
  // costs real CPU on the wall tablet. Each aircraft eases towards where it should be now (dead-reckoned from the last
  // report), so a fresh report corrects its course smoothly instead of making it jump.
  _frame() {
    if (this.tier !== 'dome' || document.hidden || !this.state) return;
    const now = performance.now(), dt = Math.min(0.6, (now - (this.lastFrame || now)) / 1000); this.lastFrame = now;
    const ease = (tau) => (dt <= 0 ? 0 : 1 - Math.exp(-dt / tau));
    let cur = null;
    for (const o of this.acs.values()) {
      const [nx, ny] = this._now(o.a), p = this._sky(nx, ny, o.a.alt);
      if (o.x === null || Math.hypot(p[0] - o.x, p[1] - o.y) > 90) { o.x = p[0]; o.y = p[1]; }      // new, or too far to pretend: place it
      else { const k = ease(0.45); o.x += (p[0] - o.x) * k; o.y += (p[1] - o.y) * k; }
      o.g.setAttribute('transform', `translate(${o.x.toFixed(2)} ${o.y.toFixed(2)}) rotate(${Math.round(o.a.trk || 0)})`);
      if (o.a.id === this.curId) cur = o;
    }
    const E = this.el;
    if (cur) {
      if (!this.spot) this.spot = { x: cur.x, y: cur.y };
      const k = ease(0.16); this.spot.x += (cur.x - this.spot.x) * k; this.spot.y += (cur.y - this.spot.y) * k;
      E.grad.setAttribute('cx', this.spot.x.toFixed(1)); E.grad.setAttribute('cy', this.spot.y.toFixed(1));
    }
    const tr = this.trailId && this.acs.get(this.trailId);
    if (tr) {                         // behind it: the track it really flew (about 5 minutes); ahead: straight on its present heading
      const a = tr.a, scope = this._scope(), [x0, y0] = this._now(a);
      const pts = (a.trail || []).filter((q) => Math.hypot(q[0], q[1]) <= scope * 1.5).map((q) => this._sky(q[0], q[1], a.alt));
      E.past.setAttribute('d', pts.map((q, i) => (i ? 'L' : 'M') + q[0].toFixed(1) + ' ' + q[1].toFixed(1)).join('') + (pts.length ? 'L' : 'M') + tr.x.toFixed(1) + ' ' + tr.y.toFixed(1));
      let d = 'M' + tr.x.toFixed(1) + ' ' + tr.y.toFixed(1);
      const learned = a.ahead && a.ahead.length > 0;
      if (learned) {                  // the path earlier aircraft took from here (server: paths.py), one point per 15 s
        const gone = Math.floor(((this.state.age || 0) + (performance.now() - this.got) / 1000) / 15);       // points it has already flown past
        // When the server settles on a different past track the line would jump: each point glides to its new place instead.
        if (this.aheadOf !== a.id) { this.aheadOf = a.id; this.aheadPts = new Map(); }
        const k = ease(0.7), was = this.aheadPts, now = new Map();
        a.ahead.forEach((q, i) => {
          if (i < gone || Math.hypot(q[0], q[1]) > scope * 1.5) return;
          const v = this._sky(q[0], q[1], a.alt + (a.vs || 0) * (i + 1) / 4), p = was.get(i);
          const w = p && Math.hypot(v[0] - p[0], v[1] - p[1]) < 400 ? [p[0] + (v[0] - p[0]) * k, p[1] + (v[1] - p[1]) * k] : v;
          now.set(i, w); d += 'L' + w[0].toFixed(1) + ' ' + w[1].toFixed(1);
        });
        this.aheadPts = now;
      } else for (let i = 1; i <= 20; i++) {                                                                // nothing to go on: straight ahead, drawn fainter
        const t = i * 15 / 3600, x = x0 + a.vx * t, y = y0 + a.vy * t; if (Math.hypot(x, y) > scope * 1.5) break; const q = this._sky(x, y, a.alt + (a.vs || 0) * t * 60); d += 'L' + q[0].toFixed(1) + ' ' + q[1].toFixed(1); }
      if (!learned) this.aheadOf = null;
      E.ahead.setAttribute('d', d); E.ahead.classList.toggle('guess', !learned);
    } else { E.past.setAttribute('d', ''); E.ahead.setAttribute('d', ''); }
  }

  // ---------------------------------------------------------------- split-flap takeover
  _flapStatic() {
    const lbl = (id, text) => `<div class="lbl" data-lbl="${id}">${text}</div>`, row = (id, n, cls = '') => `<div class="row ${cls}" data-row="${id}">${'<div class="t"></div>'.repeat(n)}</div>`;   // (placed by the CSS)
    const ticks = [0, 45, 90, 135, 180, 225, 270, 315].map((a) => `<path d="M0 -104 V${a % 90 ? -96 : -90}" stroke="#6b7078" stroke-width="${a % 90 ? 3 : 5}" transform="rotate(${a})"/>`).join('');
    return `${lbl('flight', 'FLIGHT')}${row('flight', 14)}${lbl('type', 'AIRCRAFT')}${row('type', 9)}
      ${row('hero', 7, 'xl')}
      ${lbl('a', 'FROM')}${row('from', 12)}${lbl('b', 'TO')}${row('to', 12)}
      ${lbl('alt', 'ALTITUDE')}${row('alt', 9, 'y')}${lbl('dist', 'DISTANCE')}${row('dist', 6, 'y')}
      ${lbl('eta', 'LANDS IN')}${row('eta', 8, 'y')}${lbl('look', 'LOOK')}${row('look', 9, 'y')}
      <svg class="dial" viewBox="-120 -120 240 240"><circle r="112" fill="#141518" stroke="#2f3238" stroke-width="3"/>${ticks}
        <text y="-66" text-anchor="middle" font-family="BC" font-weight="800" font-size="30" fill="#f2c230">N</text>
        <g class="needle"><path d="M0 -92 L30 -22 L10 -32 L10 52 L-10 52 L-10 -32 L-30 -22 Z" fill="#f2c230"/></g>
        <circle r="40" fill="#0a0a0b" stroke="#2f3238" stroke-width="3"/>
        <text class="el" y="6" text-anchor="middle" font-family="BC" font-weight="800" font-size="40" fill="#f4f1e8"></text>
        <text y="27" text-anchor="middle" font-family="BC" font-weight="600" font-size="15" letter-spacing="3" fill="#8b9099">UP</text></svg>`;
  }

  _tiles(id, text, flip, right) {     // write text into a row of tiles; only tiles whose character changed flip
    const tiles = this.flap.querySelectorAll(`[data-row="${id}"] .t`), n = tiles.length;
    let s = [...String(text)].slice(0, n); if (right) s = Array(n - s.length).fill(' ').concat(s); while (s.length < n) s.push(' ');
    tiles.forEach((t, i) => {
      const ch = s[i]; if (t.dataset.c === ch) return; t.dataset.c = ch;
      t.innerHTML = ch === '>' ? '<svg viewBox="0 0 100 80"><path d="M4 40 H78 M52 12 L84 40 L52 68" fill="none" stroke="#f2c230" stroke-width="15" stroke-linecap="square"/></svg>' : ch === ' ' ? '' : esc(ch);
      if (flip) { t.classList.remove('go'); t.style.setProperty('--i', i); void t.offsetWidth; t.classList.add('go'); }
    });
  }

  drawFlap(a, entering) {
    // tiles flip when the flight changes or its route arrives; the altitude / distance digits just tick over
    const key = a.id + '|' + (a.route ? a.route.o.iata + a.route.d.iata : a.route_pending ? '…' : '-'), flip = entering || key !== this.flapKey; this.flapKey = key;
    const el = a.elev, lbl = (k, v) => { this.flap.querySelector(`[data-lbl="${k}"]`).textContent = v; };
    this._tiles('flight', up(a.flight || a.cs), flip);
    this._tiles('type', up(a.type_name || '').length <= 9 ? up(a.type_name) : up(a.type), flip, !this.tall);     // (against the right edge, except in portrait's one column)
    if (a.route) {
      this._tiles('hero', up(a.route.o.iata).slice(0, 3).padEnd(3) + '>' + up(a.route.d.iata).slice(0, 3), flip);
      lbl('a', 'FROM'); lbl('b', 'TO'); this._tiles('from', city(a.route.o.city), flip); this._tiles('to', city(a.route.d.city), flip);
    } else {
      const id = up(a.code || a.cs).slice(0, 7), pad = Math.floor((7 - id.length) / 2);
      this._tiles('hero', ' '.repeat(pad) + id, flip);
      if (a.airline) { lbl('a', 'FROM'); lbl('b', 'TO'); this._tiles('from', a.route_pending ? '' : 'UNKNOWN', flip); this._tiles('to', a.route_pending ? '' : 'UNKNOWN', flip); }
      else { lbl('a', 'OPERATOR'); lbl('b', 'KIND'); this._tiles('from', up(a.op || 'PRIVATE'), flip); this._tiles('to', up(kindWord(a)), flip); }
    }
    this._tiles('alt', altNum(a.alt) + ALT_U().toUpperCase(), flip);
    this._tiles('dist', up(miText(a.dist)), flip);
    this._tiles('look', el >= 75 ? 'OVERHEAD' : up(dirWord(a.brg)), flip);
    // time to landing (FlightAware's estimate, or worked out from distance and speed); blank when there is no route
    const m = a.eta_min, r5 = m == null ? 0 : Math.round(m / 5) * 5;
    lbl('eta', m == null ? '' : 'LANDS IN');
    this._tiles('eta', m == null ? '' : m < 60 ? Math.max(1, m) + ' MIN' : Math.floor(r5 / 60) + 'H ' + String(r5 % 60).padStart(2, '0') + 'M', flip);   // (tiles: 8 characters, so shorter than the map panel's wording)
    // the dial: needle = which way to look (north up), number = how far above the horizon
    this.flap.querySelector('.needle').setAttribute('transform', `rotate(${Math.round(a.brg)})`);
    this.flap.querySelector('.el').textContent = Math.round(el) + '°';
  }
}
