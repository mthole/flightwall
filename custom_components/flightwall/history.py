#!/usr/bin/env python3
"""Pack the recorded passes for the time-lapse page (www/history.html).

The collector runs this by itself once a night (server.py: history_loop) as a separate process, writing next to the
pass logs; by hand:

  FW_HOME_LAT=.. FW_HOME_LON=.. python3 history.py DATA_DIR DATA_DIR

Two GENERATED files (runtime data, not in git: they are centred on the house):
  history-data.json  what each pass was (time, kind, what it was doing, runway direction in use, callsign, type,
                     destination, activity airport), when the runways turned round, hourly weather, the places drawn on the map
  history-data.bin   every position: N (uint32), then x[N] and y[N] (int16, 1/100 nm east / north of home),
                     alt[N] (uint16, 25 ft steps), t[N] (uint16, seconds since the pass began); little-endian

Tracks are thinned first (points within 0.015 nm of a straight line between their neighbours are dropped, but never
more than 45 s apart): about 40% of the points survive. `--days N` keeps the last N days (default 30). Weather comes
from Iowa State's ASOS archive for the main airport (hourly reports; left out if it cannot be reached). The track
logs are read one line at a time, so a month of history needs tens of MB, not hundreds. Standard library only.
"""
import argparse
import calendar
import csv
import io
import json
import math
import os
import struct
import sys
import time
import urllib.request
from array import array

ap = argparse.ArgumentParser()
ap.add_argument('data_dir'); ap.add_argument('out_dir')
ap.add_argument('--days', type=int, default=30)
ap.add_argument('--no-weather', action='store_true')
ap.add_argument('--center', help='LAT,LON: a version to SHARE, centred on this public point instead of the house (with --radius)')
ap.add_argument('--radius', type=float, default=15.0, help='with --center: keep only what is within this many nm of it')
ap.add_argument('--shared', action='store_true', help='a copy to put on the web: the page drops its link back to the live board')
ap.add_argument('--where', default='home', help='with --center: what to call that point on the page, e.g. "downtown"')
ap.add_argument('--marker', action='store_true', help='with --center: draw the home marker on that point (a stand-in home)')
ap.add_argument('--config', help='the effective config (the collector writes it); default: defaults.json + config.json beside this file')
a = ap.parse_args()
LAT0, LON0 = float(os.environ['FW_HOME_LAT']), float(os.environ['FW_HOME_LON'])
COS = math.cos(math.radians(LAT0))
HERE = os.path.dirname(os.path.abspath(__file__))
_eff = os.path.join(a.data_dir, '.effective-config.json')     # written by the collector before each nightly run
if a.config or os.path.isfile(_eff):
    cfg = json.load(open(a.config or _eff))
else:                                                          # by hand on a fresh data folder: defaults + area
    cfg = json.load(open(os.path.join(HERE, 'defaults.json')))
    for extra in (os.path.join(a.data_dir, 'area.json'), os.path.join(HERE, 'config.json')):
        if os.path.isfile(extra):
            cfg.update(json.load(open(extra)))


def xy(lat, lon):
    return ((lon - LON0 + 180.0) % 360.0 - 180.0) * 60 * COS, (lat - LAT0) * 60


def wrap(d):
    return (d + 180.0) % 360.0 - 180.0


now = time.time()


def logs(prefix):
    """The monthly logs (prefix-YYYY-MM.jsonl, named by UTC month) that can hold the last --days, plus the month before
    them: that one is read only for which way the runways were in use when the time-lapse begins. Older months are
    never opened, so a long history costs nothing here."""
    y, m = time.gmtime(now - a.days * 86400)[:2]
    y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    first = '%s-%04d-%02d.jsonl' % (prefix, y, m)
    return sorted(n for n in os.listdir(a.data_dir) if n.startswith(prefix + '-') and n.endswith('.jsonl') and n >= first)


# A copy to share must not show where the house is. Everything is recorded relative to home, inside a circle around
# home: so the shared copy is shifted to a public point and cut to a smaller circle around THAT point which lies
# wholly inside the recorded one. Nothing in it is then centred on, or bounded by, the house.
SHIFT = None
KX = 1.0
if a.center:
    CLAT, CLON = [float(v) for v in a.center.split(',')]
    SHIFT = xy(CLAT, CLON)
    KX = math.cos(math.radians(CLAT)) / COS      # east-west scale of a map drawn around THAT point, not around home
    if math.hypot(*SHIFT) + a.radius > 22 - 0.3:
        sys.exit('that circle is not wholly inside the recorded area: use a smaller --radius or a nearer --center')
# aircraft type and size class, from the pass log (same callsign, nearest in time)
seen = {}
for name in logs('passes'):
    with open(os.path.join(a.data_dir, name)) as f:
        for line in f:
            try:
                p = json.loads(line)
            except ValueError:
                continue
            if p.get('cs'):
                seen.setdefault(p['cs'], []).append((p['t'], p.get('type') or '', p.get('kind') or ''))

airports = {ap_['id']: (*xy(ap_['lat'], ap_['lon']), ap_.get('runway_deg')) for ap_ in cfg.get('airports', [])}
main_id = next((k for k, v in airports.items() if v[2] is not None), None)
main = airports[main_id] if main_id else None


def endpoint_airport(q, large):
    # Infer an airport from a low track endpoint, not a flight-plan lookup. Use the nearest
    # eligible field so overlapping airport catchments don't always favour the main airport. Except for
    # airliners: a small field can lie just off the main runway's end (Pearson, 3 nm from PDX), nearer to
    # the last position heard than the airport they are landing at.
    if q[3] >= 2500:
        return None
    dist = {k: math.hypot(q[1] - v[0], q[2] - v[1]) for k, v in airports.items()}
    if large and main and dist[main_id] < 4.0:
        return main_id
    nearest = min(dist, key=dist.get, default=None)
    return nearest if nearest is not None and dist[nearest] < 4.0 else None

sx, sy = SHIFT or (0.0, 0.0)
R = a.radius if SHIFT else 22
# A copy to share names only the airports inside its own circle: one outside it would say more about where the house is.
named = {k for k, v in airports.items() if not SHIFT or math.hypot(v[0] - sx, v[1] - sy) <= R}

KINDS = {'large': 0, 'small': 1, 'light': 1, 'heli': 2, 'military': 3, 'other': 3, '': 3}     # airliner-size / small / helicopter / other


def thin(pts):
    """Douglas-Peucker on (x, y), then make sure no two kept points are more than 45 s apart."""
    n = len(pts)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        ax, ay, bx, by = pts[i][1], pts[i][2], pts[j][1], pts[j][2]
        dx, dy = bx - ax, by - ay
        L = math.hypot(dx, dy)
        best, bi = 0.0, -1
        for k in range(i + 1, j):
            d = abs((pts[k][1] - ax) * dy - (pts[k][2] - ay) * dx) / L if L > 1e-9 else math.hypot(pts[k][1] - ax, pts[k][2] - ay)
            if d > best:
                best, bi = d, k
        if best > 0.015:
            keep[bi] = True
            stack += [(i, bi), (bi, j)]
    out, last = [], None
    for k in range(n):
        if keep[k] or pts[k][0] - last >= 45:
            out.append(pts[k]); last = pts[k][0]
    return out


X = array('h'); Y = array('h'); A = array('H'); T = array('H')
tracks = []
changes = []
last12, cur = [], 0
raw = 0
for name in logs('tracks'):
    with open(os.path.join(a.data_dir, name)) as f:
        for line in f:                         # (on file in the order the passes ended)
            try:
                r = json.loads(line)
            except ValueError:
                continue
            pts = r.get('pts') or ()
            if len(pts) < 8:
                continue
            cs = r.get('cs') or ''
            typ = kind = ''
            c = seen.get(cs)
            tend = r['t0'] + pts[-1][0]
            if c:
                t_, typ_, kind_ = min(c, key=lambda e: abs(e[0] - tend))
                if abs(t_ - tend) < 1800:
                    typ, kind = typ_, kind_
            # runway direction in use, as paths.py does it: the majority of the last 12 landings and take-offs. Worked
            # out from a month before the first day shown too, so that day starts with the right answer.
            if main:
                for q in (pts[0], pts[-1]):
                    if q[3] < 1800 and endpoint_airport(q, kind == 'large') == main_id:
                        d = 1 if abs(wrap(q[4] - main[2])) <= 40 else 2 if abs(wrap(q[4] - main[2] - 180)) <= 40 else 0
                        if d:
                            last12 = (last12 + [d])[-12:]
                            new = 1 if last12.count(1) * 2 >= len(last12) else 2
                            if new != cur:
                                cur = new
                                changes.append([round(r['t0'] + q[0]), cur])
            if now - r['t0'] > a.days * 86400:
                continue
            raw += len(pts)
            # Keep one activity per pass (arrival wins if both endpoints match, as before).
            # 0 landing, 1 taking off, 2 local (up and back down at one field, or never above 4,000 ft), 3 passing through.
            arrival, departure = (endpoint_airport(q, kind == 'large') for q in (pts[-1], pts[0]))
            low = max(q[3] for q in pts) < 4000
            if low and arrival == departure:       # a training circuit, or a hop that came back
                arrival = departure = None
            airport_id = arrival or departure
            role = 0 if arrival else 1 if departure else 2 if low else 3
            runs = [pts]
            if SHIFT:                          # shift, cut to the public circle; a pass that leaves and comes back becomes two
                runs, run = [], []
                for q in pts:
                    x_, y_ = (q[1] - SHIFT[0]) * KX, q[2] - SHIFT[1]
                    if math.hypot(x_, y_) <= a.radius:
                        run.append((q[0], x_, y_, q[3], q[4]))
                    elif run:
                        runs.append(run); run = []
                if run:
                    runs.append(run)
                runs = [[(q[0] - rn[0][0], q[1], q[2], q[3], q[4]) for q in rn] + [rn[0][0]] for rn in runs if len(rn) >= 6]
            for rn in runs:
                start = r['t0'] + (rn.pop() if SHIFT else 0)
                th = thin(rn)
                tracks.append([start, len(X), len(th), KINDS.get(kind, 3), role, cur, cs, typ, r.get('dest') or '', airport_id if airport_id in named else None])
                for q in th:
                    X.append(max(-32000, min(32000, round(q[1] * 100)))); Y.append(max(-32000, min(32000, round(q[2] * 100))))
                    A.append(max(0, min(65535, round(q[3] / 25)))); T.append(min(65535, int(q[0])))
if not tracks:
    sys.exit('no recorded passes in the last %d days' % a.days)
tracks.sort(key=lambda t: t[0])
# keep the runway changes of the period shown, plus the one in force when it begins
old = [c for c in changes if c[0] < tracks[0][0]]
changes = old[-1:] + [c for c in changes if c[0] >= tracks[0][0]]

wx = []
if not a.no_weather and main and tracks:
    st = next(k for k, v in airports.items() if v[2] is not None)
    d1, d2 = time.gmtime(tracks[0][0] - 86400), time.gmtime(now + 86400)
    url = ('https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=%s&data=drct&data=sknt&data=gust&data=vsby&data=skyc1&data=skyl1'
           '&data=skyc2&data=skyl2&data=skyc3&data=skyl3&data=tmpf&year1=%d&month1=%d&day1=%d&year2=%d&month2=%d&day2=%d&tz=Etc%%2FUTC&format=onlycomma'
           '&latlon=no&missing=M&trace=T&direct=no&report_type=3' % (st, d1.tm_year, d1.tm_mon, d1.tm_mday, d2.tm_year, d2.tm_mon, d2.tm_mday))
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'flightwall/1.0 (personal flight display)'})
        text = urllib.request.urlopen(req, timeout=60).read().decode()
        for r in csv.DictReader(io.StringIO(text)):
            f = lambda k: None if r[k] in ('M', '', 'T') else float(r[k])
            ceil = None
            for i in (1, 2, 3):
                if r['skyc%d' % i] in ('BKN', 'OVC', 'VV') and f('skyl%d' % i) is not None:
                    ceil = f('skyl%d' % i) if ceil is None else min(ceil, f('skyl%d' % i))
            wx.append([calendar.timegm(time.strptime(r['valid'], '%Y-%m-%d %H:%M')), f('drct'), f('sknt') or 0, f('gust'), ceil, f('vsby'), f('tmpf')])
        wx.sort()
    except Exception as e:
        print('weather skipped:', str(e)[:100])
meta = {
    'generated': round(now), 'radius_nm': R, 'home': (not SHIFT) or a.marker, 'shared': bool(a.shared or SHIFT), 'where': a.where, 'runway_deg': main[2] if main else None, 'main_airport': main_id, 'units': cfg.get('units', 'imperial'), 'receiver': bool(cfg.get('receiver_url')),
    'tracks': tracks, 'flow': changes, 'wx': wx,
    'airports': [{'id': k, 'x': round((v[0] - sx) * KX, 2), 'y': round(v[1] - sy, 2)} for k, v in airports.items() if math.hypot(v[0] - sx, v[1] - sy) <= R],
    'places': [{'name': p['name'], 'x': round((xy(p['lat'], p['lon'])[0] - sx) * KX, 2), 'y': round(xy(p['lat'], p['lon'])[1] - sy, 2), 'big': bool(p.get('big'))}
               for p in cfg.get('places', []) if math.hypot(xy(p['lat'], p['lon'])[0] - sx, xy(p['lat'], p['lon'])[1] - sy) <= R],
}
os.makedirs(a.out_dir, exist_ok=True)
tmp = os.path.join(a.out_dir, '.history-data.bin')
with open(tmp, 'wb') as f:
    f.write(struct.pack('<I', len(X)))
    for arr in (X, Y, A, T):
        if sys.byteorder != 'little':
            arr.byteswap()
        f.write(arr.tobytes())
os.replace(tmp, os.path.join(a.out_dir, 'history-data.bin'))
tmp = os.path.join(a.out_dir, '.history-data.json')
with open(tmp, 'w') as f:
    json.dump(meta, f, separators=(',', ':'))
os.replace(tmp, os.path.join(a.out_dir, 'history-data.json'))
print('%d passes, %s .. %s; %d of %d points kept (%.1f MB + %.1f MB); %d runway changes; %d weather reports' % (
    len(tracks), time.strftime('%b %d', time.localtime(tracks[0][0])), time.strftime('%b %d %H:%M', time.localtime(tracks[-1][0])),
    len(X), raw, os.path.getsize(os.path.join(a.out_dir, 'history-data.bin')) / 1e6, os.path.getsize(os.path.join(a.out_dir, 'history-data.json')) / 1e6,
    len(changes), len(wx)))
