#!/usr/bin/env python3
"""Build a copy of the time-lapse page to put on the web: a folder of static files.

  FW_HOME_LAT=.. FW_HOME_LON=.. python3 tools/make-share.py DATA_DIR OUT_DIR --center LAT,LON [--where NAME] [--marker]
  FW_HOME_LAT=.. FW_HOME_LON=.. python3 tools/make-share.py DATA_DIR OUT_DIR --show-home

DATA_DIR is Flightwall's data folder (<config>/flightwall in Home Assistant, ./data in Docker); FW_HOME_LAT/LON are
the home position it records around (Home Assistant's home location).

--show-home: the same house-centred picture as the live page, house marker included, for people who already know
where it is. ⚠️ That copy shows where the house is to within a few yards (it is the centre of the circle, on a
street map), to anyone who has the link: the page asks search engines not to index it, and the link should not be
posted anywhere public. It has to be asked for by name.

--center: the copy gives nothing away: it is centred on a public point you choose
(a downtown square, say; --where names it on the page), cut to a circle around that point which lies wholly inside the recorded area, has no house
marker (unless --marker puts one on that point, as a stand-in home), and its map is rebuilt around the same point
and cut to the same circle. Nothing in the output is centred
on, bounded by or measured from the house. (DATA_DIR/osm.json is the Overpass extract area.py saved; its own
bounding box is around home, which is why the map is cut to the circle and not just shifted.)

OUT_DIR gets index.html, history.js, history-data.json/.bin, basemap.json, the typeface and a README with the
credits the data sources ask for. Re-run to refresh it with newer days.
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, '..', 'custom_components', 'flightwall')
sys.path.insert(0, APP)
import area  # noqa: E402

args = sys.argv[1:]
data_dir, out = args[0], args[1]
osm = os.path.join(data_dir, 'osm.json.gz')
CENTER, WHERE = None, 'the centre'
if '--center' in args:
    CENTER = tuple(float(v) for v in args[args.index('--center') + 1].split(','))
if CENTER is None and '--show-home' not in args:
    sys.exit('Say where to centre the copy: --center LAT,LON (a public place, e.g. a downtown square), or --show-home '
             'for one centred on your house (it shows where you live: never post that link publicly)')
if '--where' in args:
    WHERE = args[args.index('--where') + 1]
MARKER = '--marker' in args
HOME = (float(os.environ['FW_HOME_LAT']), float(os.environ['FW_HOME_LON']))


def make_basemap(center, dest):
    with open(dest, 'w') as f:
        json.dump(area.basemap(area.load_osm(osm), center), f, separators=(',', ':'))
os.makedirs(out, exist_ok=True)
www = os.path.join(APP, 'www')


def page_files(radius, where):
    html = open(os.path.join(www, 'history.html')).read().replace('<title>', '<meta name="robots" content="noindex, nofollow">\n<title>', 1).replace('?v=__BUILD__', '')
    open(os.path.join(out, 'index.html'), 'w').write(html)
    shutil.copy(os.path.join(www, 'history.js'), os.path.join(out, 'history.js'))
    for n in os.listdir(www):
        if n.endswith('.ttf'):
            shutil.copy(os.path.join(www, n), os.path.join(out, n))
    open(os.path.join(out, '_headers'), 'w').write('/*\n  X-Robots-Tag: noindex, nofollow\n  Referrer-Policy: no-referrer\n')
    with open(os.path.join(out, 'README.md'), 'w') as f:
        f.write('''# Flight time-lapse

Every aircraft seen within %d miles of %s over a few weeks, replayed over a map: a time-lapse, a typical day,
and a long exposure.

- Aircraft positions: [adsb.fi](https://adsb.fi) open data (personal, non-commercial use).
- Map data (c) [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, ODbL.
- Weather: Iowa State University ASOS archive.
- Typeface: Barlow Condensed (SIL Open Font License).
''' % (round(radius * 1.15078), where))


if CENTER is None:
    p = subprocess.run([sys.executable, os.path.join(APP, 'history.py'), data_dir, out, '--shared'], capture_output=True, text=True)
    if p.returncode:
        sys.exit(p.stderr.strip()[-300:])
    print(p.stdout.strip())
    make_basemap(HOME, os.path.join(out, 'basemap.json'))
    page_files(22, 'home')
    print('share copy in %s: house-centred, house marked' % out)
    sys.exit(0)

radius = None
for r in (15, 14, 13, 12, 11, 10):     # the largest round radius that stays inside the recorded area
    p = subprocess.run([sys.executable, os.path.join(APP, 'history.py'), data_dir, out, '--center=%f,%f' % CENTER, '--radius', str(r), '--where', WHERE] + (['--marker'] if MARKER else []),
                       capture_output=True, text=True)
    if p.returncode == 0:
        radius = r
        print(p.stdout.strip())
        break
if radius is None:
    sys.exit('could not fit a public circle inside the recorded area: ' + p.stderr.strip()[-200:])

# the map, rebuilt around the public point, then cut to the circle
tmp = tempfile.mkdtemp()
make_basemap(CENTER, os.path.join(tmp, 'b.json'))
b = json.load(open(os.path.join(tmp, 'b.json')))
RC = (radius + 0.3) * 100.0
NG = 72
POLY = [(RC / math.cos(math.pi / NG) * math.cos(2 * math.pi * i / NG), RC / math.cos(math.pi / NG) * math.sin(2 * math.pi * i / NG)) for i in range(NG)]   # just outside the circle


def subpaths(d):
    out_, cur = [], None
    for m in re.finditer(r'([MLZ])|(-?\d+) (-?\d+)', d):
        if m.group(1) == 'M':
            cur = [[], False]; out_.append(cur)
        elif m.group(1) == 'Z':
            cur[1] = True
        elif m.group(2) is not None:
            cur[0].append((float(m.group(2)), float(m.group(3))))
    return out_


def clip_ring(pts):
    """Sutherland-Hodgman against the many-sided polygon just outside the circle."""
    for i in range(NG):
        a, c = POLY[i], POLY[(i + 1) % NG]
        ex, ey = c[0] - a[0], c[1] - a[1]
        inside = lambda q: ex * (q[1] - a[1]) - ey * (q[0] - a[0]) >= 0
        res = []
        for j in range(len(pts)):
            p1, p2 = pts[j - 1], pts[j]
            i1, i2 = inside(p1), inside(p2)
            if i1 != i2:
                dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                den = ex * dy - ey * dx
                t = (ey * (p1[0] - a[0]) - ex * (p1[1] - a[1])) / den if den else 0.0
                res.append((p1[0] + t * dx, p1[1] + t * dy))
            if i2:
                res.append(p2)
        pts = res
        if len(pts) < 3:
            return []
    return pts


def clip_line(pts):
    runs, run = [], []
    for q in pts:
        if math.hypot(q[0], q[1]) <= RC:
            run.append(q)
        elif run:
            runs.append(run); run = []
    if run:
        runs.append(run)
    return [r_ for r_ in runs if len(r_) >= 2]


def path(pts, close):
    return 'M' + 'L'.join('%d %d' % (round(x), round(y)) for x, y in pts) + ('Z' if close else '')


pub = {'unit': b['unit'].replace('home', 'the centre'), 'credit': b['credit']}
for key in ('water', 'rivers', 'motorways', 'trunks', 'runways'):
    parts = []
    for pts, closed in subpaths(b[key]):
        if closed:
            r_ = clip_ring(pts)
            if r_:
                parts.append(path(r_, True))
        else:
            parts += [path(r_, False) for r_ in clip_line(pts)]
    pub[key] = ''.join(parts)
json.dump(pub, open(os.path.join(out, 'basemap.json'), 'w'), separators=(',', ':'))
shutil.rmtree(tmp)

page_files(radius, WHERE)
print('share copy in %s: %d mile radius around %s; map %d KB' % (out, round(radius * 1.15078), WHERE, os.path.getsize(os.path.join(out, 'basemap.json')) / 1024))
