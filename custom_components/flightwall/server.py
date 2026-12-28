#!/usr/bin/env python3
"""flightwall — nearby-aircraft collector + page server.

Runs two ways, from the same code:
  * inside Home Assistant, as the `flightwall` integration (custom_components/flightwall/__init__.py calls
    configure() and start(); the page is served through Home Assistant, events go on its bus);
  * on its own (`python server.py`, or the Docker Compose file in the repo), serving the page on FW_PORT (8099) and
    telling anything else by webhook.

One process, stdlib only:
  * polls adsb.fi for aircraft around a ROUNDED query point (the exact home position never leaves the LAN;
    distances are worked out locally), or your own ADS-B receiver if you have one (receiver_url),
  * looks up routes at adsbdb and drops the ones that do not fit where the aircraft actually is
    (adsbdb is keyed by callsign and is often a different leg, or plain stale),
  * decides which aircraft is a "flyover" (tier 2) and tells Home Assistant by webhook (start / end),
  * logs every pass within 15 nm to /data/passes-YYYY-MM.jsonl so the thresholds can be tuned from real
    traffic (analyze.py),
  * serves the LED page (www/) and its JSON (/api/state). Positions in the API are relative to home (nm).

Config: defaults.json next to this file, overlaid by the user's config.json (re-read when it changes) and by
area.json, which area.py builds from OpenStreetMap the first time (places, airports, runway heading). Standalone,
private values come from the environment: FW_HOME_LAT, FW_HOME_LON, FW_WEBHOOK_URL (optional; "-start" / "-end" /
"-home" / "-beat" is appended per event), FW_AEROAPI_KEY (optional), FW_RECEIVER_URL (optional), FW_DATA,
FW_CONFIG, FW_PORT.
Data credit: adsb.fi (positions; adsb.lol when it is down), adsbdb.com (routes, airlines), FlightAware AeroAPI
(routes for flyovers).

Routes come from two places. adsbdb is free and unlimited but often wrong, so it covers the scope tier after the
plausibility check. FlightAware AeroAPI knows the flight that is actually in the air, but every lookup costs
$0.005 (the Personal tier includes $5 a month), so it is asked only about aircraft that are about to be a flyover,
at most `aeroapi.max_per_day` / `max_per_month` times; past that the display quietly falls back to adsbdb.
"""
import calendar
import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__:
    from . import paths
else:
    import paths

APP = os.path.dirname(os.path.abspath(__file__))
VERSION = '0.1.8'
UA = {'User-Agent': 'flightwall/%s (home flight display; github.com/mthole/flightwall)' % VERSION}
NM_FT = 6076.12

# Set by configure(). Standalone, from the environment (see the bottom of this file).
DATA = '/data'
CONFIG = os.path.join(APP, 'config.json')    # the user's overrides (optional)
HOME = (0.0, 0.0)
COSLAT = 1.0
QUERY = (0.0, 0.0)   # the point sent to adsb.fi: home rounded to 0.1 degree (several miles), never the house itself
WEBHOOK = ''
AERO_KEY = ''
NOTIFY = None        # inside Home Assistant: called with each event payload instead of a webhook
OVERRIDES = {}       # config values the host knows better (Home Assistant: the home elevation)
STOP = threading.Event()
_threads = []        # this run's threads, so stop() can wait for them before a reload starts new ones
_proc = {'p': None}  # the time-lapse build (history.py) while it runs
_errs = {'t': 0.0, 'n': 0}
_writable = {'ok': True}


def configure(home, data, aero_key='', webhook='', config=None, notify=None, overrides=None):
    global DATA, CONFIG, HOME, COSLAT, QUERY, WEBHOOK, AERO_KEY, NOTIFY, OVERRIDES
    HOME = (float(home[0]), float(home[1]))
    COSLAT = math.cos(math.radians(HOME[0]))
    QUERY = (round(HOME[0], 1), round(HOME[1], 1))
    DATA = data
    CONFIG = config or os.path.join(APP, 'config.json')
    AERO_KEY = (aero_key or '').strip()
    WEBHOOK = (webhook or '').strip()
    NOTIFY = notify
    OVERRIDES = dict(overrides or {})
    _cfg['mtime'] = None

lock = threading.Lock()
tracks = {}          # hex -> dict (live aircraft + pass statistics)
snapshot = {'t': 0, 'ok': False, 'err': 'starting', 'ac': []}
flyover = None       # {'id', 'reason', 'since', 'wake'...} while tier 2 is active
cooldown = {}        # hex -> time it may trigger again
routes = {}          # callsign -> {'t': ts, 'c': [candidate, ...]}; candidate = {'src': 'vrs'|'adsbdb', 'o': airport, 'd': airport}
learned = {}         # callsign -> {'t': ts, 'o': {'iata','city'}, 'd': {...}}: what FlightAware said last time (kept on disk)
airports = {}        # IATA -> [lat, lon], collected from every route answer; lets a learned route be position-checked
airlines = {}        # ICAO3 -> {'t': ts, 'a': {'name','iata'} | None}
lookup_q = []        # callsigns waiting for a route lookup
lookup_hold = {}     # callsign -> not before this time (its last lookup failed outright)
fa = {}              # callsign -> {'t': ts, 'hex': hex, 'r': route dict | None}   (FlightAware answers, memory only)
fa_q = []            # (callsign, hex, registration) waiting for a FlightAware lookup
fa_used = {'day': '', 'day_n': 0, 'month': '', 'month_n': 0}
acinfo = {}          # hex -> {'t': ts, 'a': {'r', 't', 'desc', 'ownOp'} | None}: adsbdb's record of an aircraft (kept on disk)
acinfo_q = []        # hex codes waiting for an adsbdb lookup
acinfo_hold = {}     # hex -> not before this time (its last lookup failed outright)
cache_dirty = False


def log_error(what, e):
    """Log an unexpected error with its traceback, at most once a minute (a broken feed record repeats every poll)."""
    import traceback
    _errs['n'] += 1
    if time.time() - _errs['t'] > 60:
        _errs['t'] = time.time()
        log('%s (%d since the last report): %r\n%s' % (what, _errs['n'], e, traceback.format_exc(limit=4)))
        _errs['n'] = 0


def log(*a):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), *a, flush=True)


# ---------------------------------------------------------------- config
_cfg = {'mtime': None, 'v': {}}


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0


def merge_config(defaults, area, user, overrides):
    """defaults < area (built from OpenStreetMap) < host overrides < the user's config.json. Dicts merge one level
    deep (so a config.json with just {"flyover": {"lead_s": 40}} keeps the other flyover settings); lists replace."""
    out = json.loads(json.dumps(defaults))
    for layer in (area, overrides, user):
        for k, v in (layer or {}).items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = {**out[k], **{kk: ({**out[k][kk], **vv} if isinstance(vv, dict) and isinstance(out[k].get(kk), dict) else vv)
                                       for kk, vv in v.items()}}
            elif not k.startswith('_'):
                out[k] = v
    return out


def cfg():
    files = (os.path.join(APP, 'defaults.json'), os.path.join(DATA, 'area.json'), CONFIG)
    stamp = tuple(_mtime(p) for p in files)
    if stamp != _cfg['mtime']:
        try:
            layers = []
            for p in files:
                if os.path.isfile(p):
                    with open(p) as f:
                        layers.append(json.load(f))
                else:
                    layers.append({})
            _cfg['v'] = merge_config(layers[0], layers[1], layers[2], OVERRIDES)
            _cfg['mtime'] = stamp
            set_main_airport(_cfg['v'])
            log('config loaded')
        except Exception as e:  # keep the last good config
            _cfg['mtime'] = stamp
            log('config error:', e)
    return _cfg['v']


def set_main_airport(c):
    """The airport whose runway direction sets the traffic pattern (config: "runway_deg" on one of the airports)."""
    paths.main_airport = None
    for a in c.get('airports', []):
        if a.get('runway_deg') is not None:
            paths.main_airport = (*to_xy(a['lat'], a['lon']), float(a['runway_deg']))
            break


# ---------------------------------------------------------------- geometry
def to_xy(lat, lon):
    """nm east / north of home (flat-earth is fine inside 60 nm). Longitude wraps, for homes near 180°."""
    return ((lon - HOME[1] + 180.0) % 360.0 - 180.0) * 60.0 * COSLAT, (lat - HOME[0]) * 60.0


def gc_dist(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3440.065 * math.asin(min(1.0, math.sqrt(h)))


def gc_bearing(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def elevation(dist_nm, alt_ft):
    return math.degrees(math.atan2(max(alt_ft - cfg().get('home_elev_ft', 0), 0), max(dist_nm, 0.01) * NM_FT))


COMPASS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']


def compass(deg):
    return COMPASS[int((deg + 22.5) % 360 // 45)]


# ---------------------------------------------------------------- naming
TYPES = {
    'B737': '737-700', 'B738': '737-800', 'B739': '737-900', 'B38M': '737 MAX 8', 'B39M': '737 MAX 9',
    'B3XM': '737 MAX 10', 'B37M': '737 MAX 7', 'B752': '757-200', 'B753': '757-300', 'B762': '767-200',
    'B763': '767-300', 'B764': '767-400', 'B772': '777-200', 'B77L': '777-200LR', 'B773': '777-300',
    'B77W': '777-300ER', 'B788': '787-8', 'B789': '787-9', 'B78X': '787-10', 'B744': '747-400', 'B748': '747-8',
    'A318': 'A318', 'A319': 'A319', 'A320': 'A320', 'A321': 'A321', 'A19N': 'A319neo', 'A20N': 'A320neo',
    'A21N': 'A321neo', 'A332': 'A330-200', 'A333': 'A330-300', 'A338': 'A330-800', 'A339': 'A330-900',
    'A342': 'A340-200', 'A343': 'A340-300', 'A346': 'A340-600', 'A359': 'A350-900', 'A35K': 'A350-1000',
    'A388': 'A380', 'BCS1': 'A220-100', 'BCS3': 'A220-300', 'E170': 'E170', 'E75L': 'E175', 'E75S': 'E175',
    'E190': 'E190', 'E195': 'E195', 'E290': 'E190-E2', 'E295': 'E195-E2', 'CRJ2': 'CRJ-200', 'CRJ7': 'CRJ-700',
    'CRJ9': 'CRJ-900', 'CRJX': 'CRJ-1000', 'DH8D': 'Q400', 'DH8C': 'Dash 8', 'AT72': 'ATR 72', 'AT76': 'ATR 72',
    'AT43': 'ATR 42', 'MD11': 'MD-11', 'DC10': 'DC-10', 'C172': 'Cessna 172', 'C182': 'Cessna 182',
    'C152': 'Cessna 152', 'C150': 'Cessna 150', 'C206': 'Cessna 206', 'C208': 'Caravan', 'C210': 'Cessna 210',
    'P28A': 'Piper PA-28', 'PA28': 'Piper PA-28', 'PA44': 'Seminole', 'SR20': 'Cirrus SR20', 'SR22': 'Cirrus SR22',
    'S22T': 'Cirrus SR22', 'DA40': 'Diamond DA40', 'DA42': 'Diamond DA42', 'PC12': 'Pilatus PC-12',
    'PC24': 'Pilatus PC-24', 'BE20': 'King Air 200', 'B350': 'King Air 350', 'BE36': 'Bonanza', 'BE35': 'Bonanza',
    'C25A': 'Citation CJ2', 'C25B': 'Citation CJ3', 'C25C': 'Citation CJ4', 'C525': 'Citation CJ1',
    'C560': 'Citation V', 'C56X': 'Citation XLS', 'C680': 'Sovereign', 'C68A': 'Latitude', 'C700': 'Longitude',
    'C750': 'Citation X', 'E55P': 'Phenom 300', 'E50P': 'Phenom 100', 'E545': 'Praetor 500', 'E550': 'Praetor 600',
    'CL30': 'Challenger 300', 'CL35': 'Challenger 350', 'CL60': 'Challenger 600', 'GLF4': 'Gulfstream IV',
    'GLF5': 'Gulfstream V', 'GLF6': 'Gulfstream G650', 'GLEX': 'Global Express', 'GL5T': 'Global 5000',
    'GL7T': 'Global 7500', 'F2TH': 'Falcon 2000', 'F900': 'Falcon 900', 'FA7X': 'Falcon 7X', 'FA8X': 'Falcon 8X',
    'LJ45': 'Learjet 45', 'LJ60': 'Learjet 60', 'LJ75': 'Learjet 75', 'H25B': 'Hawker 800', 'BE40': 'Beechjet 400',
    'EC35': 'EC135', 'EC45': 'EC145', 'EC30': 'EC130', 'B407': 'Bell 407', 'B429': 'Bell 429', 'B06': 'JetRanger',
    'A109': 'AW109', 'A139': 'AW139', 'A169': 'AW169', 'R44': 'Robinson R44', 'R22': 'Robinson R22',
    'R66': 'Robinson R66', 'H60': 'Black Hawk', 'S76': 'Sikorsky S-76', 'AS50': 'AStar', 'C17': 'C-17',
    'C130': 'C-130', 'C30J': 'C-130J', 'K35R': 'KC-135', 'F15': 'F-15', 'F35': 'F-35', 'P8': 'P-8 Poseidon',
}
HELI = {'EC35', 'EC45', 'EC30', 'B407', 'B429', 'B06', 'A109', 'A139', 'A169', 'R44', 'R22', 'R66', 'H60', 'S76',
        'AS50', 'B412', 'B212', 'UH1', 'H47', 'H64', 'EC55', 'EC75', 'S92', 'B505', 'MD52', 'H500', 'EXPL'}
AIRLINE_CS = re.compile(r'^([A-Z]{3})(\d[0-9A-Z]{0,4})$')
CS_LOOKUP = re.compile(r'^(?=.*\d)[A-Z0-9]{3,8}$')     # worth asking a route database about: flight numbers and tail numbers
CS_JUNK = {'VFR', 'IFR', 'TEST', 'NONE'}               # what pilots leave in the transponder's flight-id field
STRIP = re.compile(r'\s+(air\s?lines?|airways|aviation|air\s?cargo|express)$', re.I)
OP_TAIL = re.compile(r'[\s,]+(llc|inc|corp|co|ltd|lp|l\.l\.c\.|incorporated|corporation|company)\.?$', re.I)
OP_LESSOR = re.compile(r'\b(bank|trustee|trust|leasing|lease|holdings?|registration|owner)\b', re.I)


def type_name(t, desc):
    if t in TYPES:
        return TYPES[t]
    if desc:
        return ' '.join(w.capitalize() if w.isupper() and len(w) > 3 else w for w in desc.split())
    return t or ''


def kind_of(a):
    t = a.get('t') or ''
    cat = a.get('category') or ''
    if (a.get('dbFlags') or 0) & 1:
        return 'military'
    if cat == 'A7' or t in HELI:
        return 'heli'
    if cat in ('A3', 'A4', 'A5'):
        return 'large'
    if cat == 'A2':
        return 'small'
    if cat in ('A1', 'B1', 'B4'):
        return 'light'
    return 'other'


# Which silhouette the page draws, and how big relative to a 737 (1.0).
SHAPE_TYPES = {
    'jumbo': 'B741 B742 B743 B744 B748 B74S BLCF A388 A342 A343 A345 A346 IL96 A124 A225 C5M C17 B52 K35R K35E E3TF E3CF E6 R135 A400 C130 C30J P3 P8'.split(),
    'wide': 'B762 B763 B764 B772 B77L B773 B77W B778 B779 B788 B789 B78X A306 A30B A310 A332 A333 A338 A339 A359 A35K MD11 DC10 L101 IL76 K46 A3ST'.split(),
    'rear': 'CRJ1 CRJ2 CRJ7 CRJ9 CRJX E135 E145 E45X E35L B712 MD81 MD82 MD83 MD87 MD88 MD90 F70 F100 DC93 DC95'.split(),
    'biz': ('C25A C25B C25C C25M C500 C501 C510 C525 C550 C551 C55B C560 C56X C650 C680 C68A C700 C750 E50P E55P E545 E550 CL30 CL35 CL60 '
            'GLF2 GLF3 GLF4 GLF5 GLF6 GA5C GA6C G150 G280 GLEX GL5T GL7T F2TH F900 FA10 FA20 FA50 FA7X FA8X LJ31 LJ35 LJ40 LJ45 LJ55 LJ60 LJ75 '
            'H25B H25C BE40 PC24 HDJT SF50 PRM1 ASTR GALX EA50 E35L').split(),
    'turboprop': 'DH8A DH8B DH8C DH8D AT43 AT45 AT46 AT72 AT73 AT75 AT76 B190 BE20 B350 BE30 BE9L BE9T BE99 SW3 SW4 SF34 E120 D328 C441 C425 MU2 PA31 P180 AC90 DHC6 JS31 JS32 JS41 E110'.split(),
    'single': 'PC12 C208 TBM7 TBM8 TBM9 P46T PA46 M600 KODI PC6T C210 BE36 BE35 BE33 SR22 S22T'.split(),
    'fighter': 'F15 F16 F18 F18H F18S F22 F35 T38 A10 F5 EUFI HAWK'.split(),
}
SHAPE_OF = {t: sh for sh, ts in SHAPE_TYPES.items() for t in ts}
SIZE = {'jumbo': 1.25, 'wide': 1.15, 'narrow': 1.0, 'rear': 0.85, 'biz': 0.68, 'turboprop': 0.85, 'single': 0.66, 'light': 0.6, 'heli': 0.7, 'fighter': 0.7}
SMALL_AIRLINERS = 'E170 E75L E75S E190 E195 E290 E295 BCS1 BCS3 A318 B736 SU95 A148'.split()


def shape_of(typ, kind, category=''):
    """(silhouette, relative size) from the ICAO type code, falling back to the broadcast size category."""
    sh = SHAPE_OF.get(typ or '')
    if not sh:
        if kind == 'heli':
            sh = 'heli'
        elif category == 'A5':
            sh = 'wide'
        elif category in ('A3', 'A4') or kind == 'large':
            sh = 'narrow'
        elif category == 'A2':
            sh = 'biz'
        elif category in ('A1', 'B1', 'B4') or kind == 'light':
            sh = 'light'
        else:
            sh = 'narrow'
    size = 0.86 if typ in SMALL_AIRLINERS else 0.72 if typ in ('C130', 'C30J', 'P3', 'A400') else SIZE[sh]
    return ('rear' if sh == 'biz' else sh), size


def short_airline(name):
    return STRIP.sub('', name).strip()


def operator(op):
    """Registered owner, when it says something about the flight (a flight school, Life Flight) and is not a lessor."""
    if not op or OP_LESSOR.search(op):
        return ''
    return OP_TAIL.sub('', OP_TAIL.sub('', op)).strip()


# ---------------------------------------------------------------- route / airline lookups (free databases)
# Two free callsign -> route databases, neither trustworthy on its own (scored against 55 FlightAware answers on
# 2026-11-30: VRS standing data right for 34, adsbdb for 7), so every answer is only a CANDIDATE that route_for()
# accepts if it fits where the aircraft actually is.
#   * VRS standing data: crowd-sourced, CC0, rebuilt daily; read from adsb.lol's static mirror, one small file per
#     callsign. May list several stops (DCA-HOU-ABQ): each leg is a candidate.
#   * adsbdb.com: also the source of airline names.
def http_json(url, timeout=10):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def airport(iata, city, lat, lon):
    try:
        lat, lon = float(lat), float(lon)
        if iata and iata != '?':
            airports[iata] = [round(lat, 4), round(lon, 4)]
    except (TypeError, ValueError):
        lat = lon = None
    return {'iata': iata or '?', 'city': city or '', 'lat': lat, 'lon': lon}


def fetch_vrs(cs):
    try:
        j = http_json('https://vrs-standing-data.adsb.lol/routes/%s/%s.json' % (urllib.parse.quote(cs[:2]), urllib.parse.quote(cs)))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            log('vrs', cs, 'HTTP', e.code)
        return []
    except Exception as e:
        log('vrs', cs, 'error', str(e)[:80])
        return []
    aps = [airport(a.get('iata') or a.get('icao'), a.get('location') or a.get('name'), a.get('lat'), a.get('lon')) for a in j.get('_airports') or []]
    return [{'src': 'vrs', 'o': aps[i], 'd': aps[i + 1]} for i in range(len(aps) - 1)]


def fetch_adsbdb(cs, m):
    """Returns (candidates, retry_later). Also learns the airline's name."""
    now = time.time()
    try:
        fr = http_json('https://api.adsbdb.com/v0/callsign/' + urllib.parse.quote(cs))['response']['flightroute']
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):         # 400: not a callsign as far as adsbdb is concerned. Asking again cannot help.
            return [], False
        log('adsbdb', cs, 'HTTP', e.code)
        STOP.wait(20 if e.code == 429 else 2)
        return [], True
    except Exception as e:
        log('adsbdb', cs, 'error', str(e)[:80])
        return [], True
    if not isinstance(fr, dict) or not isinstance(fr.get('origin'), dict) or not isinstance(fr.get('destination'), dict):
        return [], False
    al = fr.get('airline') or {}
    with lock:
        if m and al.get('name'):
            airlines[m.group(1)] = {'t': now, 'a': {'name': al['name'], 'iata': al.get('iata') or ''}}
        ap = lambda d: airport(d.get('iata_code') or d.get('icao_code'), d.get('municipality') or d.get('name'), d.get('latitude'), d.get('longitude'))
        return [{'src': 'adsbdb', 'o': ap(fr['origin']), 'd': ap(fr['destination'])}], False


# ---------------------------------------------------------------- registration and type, by hex code
# The hosted feeds send each aircraft's registration and type with its position. A local receiver running dump1090-fa
# (PiAware) sends neither, and readsb only with its aircraft database switched on. US registrations follow from the
# hex code by the FAA's own numbering; a missing type is asked of adsbdb.com, once per aircraft.
NN_LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ'      # (no I or O)


def n_number(hx):
    """The US registration (N-number) an ICAO hex code from A00001 to ADF7C7 is issued with, or ''. The codes count
    through the N-numbers in order: N1, N1A, N1AA..N1AZ, N1B.., N10, N10A.., and so on."""
    try:
        i = int(hx, 16) - 0xA00001
    except (TypeError, ValueError):
        return ''
    if not 0 <= i < 915399:
        return ''

    def letters(o):                # 0: none; then A, AA..AZ, B, BA..BZ, ..: one letter or two
        if o == 0:
            return ''
        o -= 1
        return NN_LETTERS[o // 25] + ('' if o % 25 == 0 else NN_LETTERS[o % 25 - 1])
    out = 'N%d' % (i // 101711 + 1)
    i %= 101711
    for size in (10111, 951, 35):  # the numbers under each next digit (and the 601 letter endings before them)
        if i < 601:
            return out + letters(i)
        i -= 601
        out += str(i // size)
        i %= size
    return out + ('' if i == 0 else (NN_LETTERS + '0123456789')[i - 1])    # a fifth character: one letter or digit


def fetch_aircraft(hx):
    """adsbdb's record of one aircraft. Returns (info or None, retry_later)."""
    try:
        j = http_json('https://api.adsbdb.com/v0/aircraft/' + urllib.parse.quote(hx))
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):         # 404: an aircraft adsbdb doesn't know
            return None, False
        log('adsbdb aircraft', hx, 'HTTP', e.code)
        STOP.wait(20 if e.code == 429 else 2)
        return None, True
    except Exception as e:
        log('adsbdb aircraft', hx, 'error', str(e)[:80])
        return None, True
    r = j.get('response') if isinstance(j, dict) else None
    r = r.get('aircraft') if isinstance(r, dict) else None
    if not isinstance(r, dict):
        return None, False
    s = lambda k: str(r.get(k) or '').strip()
    return {'r': s('registration'), 't': s('icao_type'), 'desc': ' '.join(x for x in (s('manufacturer'), s('type')) if x),
            'ownOp': s('registered_owner')}, False


def with_info(a, hx, d):
    """A position record with its missing registration and type filled in, where they are known: adsbdb's answer
    (asked for if there is none yet) and the US registration the hex code was issued with. Lock held."""
    a = dict(a)
    e = acinfo.get(hx)
    if e and e['a']:
        for k, v in e['a'].items():
            if v and not a.get(k):
                a[k] = v
    elif not a.get('t'):
        want_info(hx, e, d)
    if not a.get('r'):
        a['r'] = n_number(hx)
    return a


def want_info(hx, e, d):
    """Queue an adsbdb lookup for an aircraft near enough to be shown, unless it was asked about lately. Lock held."""
    now = time.time()
    if e and now - e['t'] < 14 * 86400:  # (an aircraft adsbdb didn't know: ask again in a fortnight)
        return
    if hx.startswith('~') or acinfo_hold.get(hx, 0) > now or hx in acinfo_q or len(acinfo_q) >= 100:
        return                          # ('~': not an ICAO address, so nothing to look up)
    if d <= max(cfg().get('scope_nm', 20), 25) + 3:
        acinfo_q.append(hx)


def lookup_worker():
    global cache_dirty
    last_save = time.time()
    stop = STOP
    while not stop.is_set():
        cs = None
        with lock:
            if lookup_q:
                cs = lookup_q[0]
        if cs:
            try:
                m = AIRLINE_CS.match(cs)
                vrs = fetch_vrs(cs)          # (network calls are made WITHOUT the lock: the poll loop must never wait on them)
                stop.wait(0.4)
                adb, retry = fetch_adsbdb(cs, m)
                with lock:
                    need_al = bool(m) and m.group(1) not in airlines
                if need_al:                  # adsbdb did not know the flight: ask it about the airline alone
                    try:
                        al = (http_json('https://api.adsbdb.com/v0/airline/' + m.group(1)).get('response') or [{}])[0]
                        a = {'name': al['name'], 'iata': al.get('iata') or ''} if al.get('name') else None
                    except Exception:
                        a = None
                    with lock:
                        airlines[m.group(1)] = {'t': time.time(), 'a': a}
            except Exception as e:           # an answer in a shape nobody expected: skip this callsign for a while
                log_error('route lookup for %s failed' % cs, e)
                vrs, adb, retry = [], [], True
            if stop.is_set():                # unloaded meanwhile: the next run starts with a clean queue
                break
            with lock:
                if cs in lookup_q:
                    lookup_q.remove(cs)
                if vrs or adb or not retry:
                    routes[cs] = {'t': time.time(), 'c': vrs + adb}
                    cache_dirty = True
                else:
                    # Nothing from VRS and adsbdb failed. Without this the callsign went straight back on the queue at
                    # the next poll: on 2026-12-06 an aircraft sending the callsign "N" cost adsbdb 2,839 requests in
                    # four hours (it answers 400 to that, which used to count as "try again").
                    lookup_hold[cs] = time.time() + 600
                    for k in [k for k, v in lookup_hold.items() if v < time.time()]:
                        del lookup_hold[k]
            stop.wait(0.8)               # two small requests per new callsign; stay well under any sane rate limit
        elif acinfo_q:
            info_step()
        else:
            stop.wait(0.5)
        if cache_dirty and time.time() - last_save > 120:
            save_cache()
            last_save = time.time()


def info_step():
    """One adsbdb aircraft lookup from the queue (routes go first: they matter more)."""
    global cache_dirty
    with lock:
        hx = acinfo_q[0] if acinfo_q else None
    if not hx:
        return
    try:
        info, retry = fetch_aircraft(hx)
    except Exception as e:
        log_error('aircraft lookup for %s failed' % hx, e)
        info, retry = None, True
    with lock:
        if hx in acinfo_q:
            acinfo_q.remove(hx)
        if retry:
            acinfo_hold[hx] = time.time() + 600
            for k in [k for k, v in acinfo_hold.items() if v < time.time()]:
                del acinfo_hold[k]
        else:
            acinfo[hx] = {'t': time.time(), 'a': info}
            cache_dirty = True
    STOP.wait(0.8)


def save_cache():
    global cache_dirty
    try:
        with lock:
            now = time.time()
            body = {'routes': {k: v for k, v in routes.items() if now - v['t'] < 7 * 86400},
                    'airlines': {k: v for k, v in airlines.items() if now - v['t'] < 90 * 86400},
                    'learned': {k: v for k, v in learned.items() if now - v['t'] < 60 * 86400},
                    'aircraft': {k: v for k, v in acinfo.items() if now - v['t'] < (90 if v['a'] else 14) * 86400},
                    'airports': airports}
            body = json.loads(json.dumps(body))      # a copy made under the lock: the workers keep changing these
        tmp = os.path.join(DATA, '.cache.json.%d.new' % threading.get_ident())
        with open(tmp, 'w') as f:
            json.dump(body, f)
        os.replace(tmp, os.path.join(DATA, 'cache.json'))
        cache_dirty = False
    except Exception as e:
        log('cache save failed:', e)


def load_cache():
    try:
        with open(os.path.join(DATA, 'cache.json')) as f:
            body = json.load(f)
        for k, v in body.get('routes', {}).items():
            if 'c' in v:
                routes[k] = v            # (entries from before 2026-11-30 had another shape: just look those up again)
        airlines.update(body.get('airlines', {}))
        learned.update(body.get('learned', {}))
        airports.update(body.get('airports', {}))
        acinfo.update(body.get('aircraft', {}))
        log('cache: %d routes, %d airlines, %d learned from FlightAware, %d airports, %d aircraft'
            % (len(routes), len(airlines), len(learned), len(airports), len(acinfo)))
    except FileNotFoundError:
        pass
    except Exception as e:
        log('cache load failed:', e)


def want_route(cs):
    """Queue a lookup unless a fresh answer is cached. Called with the lock held."""
    if not CS_LOOKUP.match(cs) or lookup_hold.get(cs, 0) > time.time():
        return
    c = routes.get(cs)
    ttl = 12 * 3600 if c and c['c'] else 6 * 3600
    if (not c or time.time() - c['t'] > ttl) and cs not in lookup_q and len(lookup_q) < 50:
        lookup_q.append(cs)


# ---------------------------------------------------------------- FlightAware AeroAPI (paid per lookup, flyovers only)
FA_TTL = 90 * 60


def fa_pick(flights, reg):
    """From AeroAPI's list for one ident (past week + next days), the flight that is in the air right now."""
    air = [f for f in flights or [] if f.get('actual_off') and not f.get('actual_on') and not f.get('cancelled')]
    if not air:
        air = [f for f in flights or [] if str(f.get('status') or '').startswith('En Route')]
    mine = [f for f in air if reg and f.get('registration') == reg]
    f = (mine or air or [None])[0]
    if not f or not f.get('origin') or not f.get('destination'):
        return None

    def ap(d):
        return {'iata': d.get('code_iata') or d.get('code_lid') or d.get('code') or '?', 'city': d.get('city') or d.get('name') or '',
                'lat': None, 'lon': None}
    eta = None
    for k in ('estimated_on', 'scheduled_on', 'estimated_in'):
        try:
            eta = calendar.timegm(time.strptime(f[k], '%Y-%m-%dT%H:%M:%SZ'))
            break
        except (KeyError, TypeError, ValueError):
            pass
    return {'o': ap(f['origin']), 'd': ap(f['destination']), 'eta': eta}


def fa_budget_ok(now):
    """Roll the day / month counters and say whether another lookup fits. Lock held."""
    a = cfg().get('aeroapi', {})
    if fa_used.get('broken'):         # the counter could not be read or saved: paid lookups stop rather than guess
        return False
    day, month = time.strftime('%Y-%m-%d', time.localtime(now)), time.strftime('%Y-%m', time.localtime(now))
    if fa_used['day'] != day:
        fa_used.update(day=day, day_n=0)
    if fa_used['month'] != month:
        fa_used.update(month=month, month_n=0)
    return fa_used['day_n'] < a.get('max_per_day', 30) and fa_used['month_n'] < a.get('max_per_month', 900)


def want_fa(t, now):
    """Queue a FlightAware lookup for an aircraft that is (about to be) a flyover. Lock held."""
    cs = t.get('cs')
    a = cfg().get('aeroapi', {})
    if not AERO_KEY or not cs or not a.get('enabled', True):
        return
    hours = a.get('hours')            # e.g. ["07:00", "22:00"]: nobody is looking at night, so do not spend lookups then
    if hours and not (hours[0] <= time.strftime('%H:%M', time.localtime(now)) < hours[1]):
        return
    c = fa.get(cs)
    if (c and c['hex'] == t['id'] and now - c['t'] < FA_TTL) or any(q[0] == cs for q in fa_q):
        return
    # airliners always; anything else only if it is moving like a flight with a plan (not circuit training)
    if not (AIRLINE_CS.match(cs) or t['kind'] in ('small', 'large') or (t.get('gs') or 0) >= 150):
        return
    # FlightAware already told us this flight number's route in the last week and it still fits where the aircraft
    # is: use that (route_for does) instead of paying again. Scheduled flights repeat daily, so this is most of them.
    k = learned.get(cs)
    if k and now - k['t'] < a.get('relearn_days', 7) * 86400:
        r = route_for(t)
        if r and r['ok'] and r['src'] == 'learned':
            return
    if not fa_budget_ok(now):
        return
    fa_used['day_n'] += 1          # counted when queued, so a burst cannot overshoot the cap
    fa_used['month_n'] += 1
    fa_q.append((cs, t['id'], t.get('reg') or ''))


def save_fa_used():
    """Write the FlightAware counters (atomically). Called BEFORE each paid request, so a crash or power cut can never
    hand out a fresh allowance for lookups already made. If they cannot be written, paid lookups stop."""
    with lock:
        used = {k: v for k, v in fa_used.items() if k != 'broken'}
    try:
        tmp = os.path.join(DATA, '.aeroapi.json.new')
        with open(tmp, 'w') as f:
            json.dump(used, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(DATA, 'aeroapi.json'))
        return True
    except Exception as e:
        log('aeroapi counter save failed, so no more FlightAware lookups until restart:', e)
        with lock:
            fa_used['broken'] = True
        return False


def fa_worker():
    global cache_dirty
    stop = STOP
    while not stop.is_set():
        job = None
        with lock:
            if fa_q:
                job = fa_q[0]
        if not job:
            stop.wait(0.3)
            continue
        cs, hx, reg = job
        r = None
        if save_fa_used():               # the count is on disk before the request is made
            try:
                req = urllib.request.Request('https://aeroapi.flightaware.com/aeroapi/flights/%s?max_pages=1' % urllib.parse.quote(cs),
                                             headers={**UA, 'x-apikey': AERO_KEY})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    r = fa_pick(json.loads(resp.read()).get('flights'), reg)
                log('aeroapi %s -> %s' % (cs, ('%s-%s' % (r['o']['iata'], r['d']['iata'])) if r else 'nothing in the air'))
            except urllib.error.HTTPError as e:
                log('aeroapi %s HTTP %d' % (cs, e.code))
            except Exception as e:
                log('aeroapi %s error %s' % (cs, str(e)[:80]))
        with lock:
            if job in fa_q:
                fa_q.remove(job)
            if not stop.is_set():
                fa[cs] = {'t': time.time(), 'hex': hx, 'r': r}
                if r:                        # remember it: tomorrow's flight with this number very likely flies the same route
                    learned[cs] = {'t': time.time(), 'o': {'iata': r['o']['iata'], 'city': r['o']['city']}, 'd': {'iata': r['d']['iata'], 'city': r['d']['city']}}
                    cache_dirty = True
            for k in [k for k, v in fa.items() if time.time() - v['t'] > 2 * FA_TTL]:
                del fa[k]
        stop.wait(6.5)              # Personal tier: 10 result sets a minute


def plausible(r, lat, lon, alt, trk, vs):
    """Does this route fit an aircraft at lat/lon? Returns (ok, why)."""
    try:
        o, d = (float(r['o']['lat']), float(r['o']['lon'])), (float(r['d']['lat']), float(r['d']['lon']))
    except (TypeError, ValueError):
        return False, 'no airport position'
    p = (lat, lon)
    L, do, dd = gc_dist(o, d), gc_dist(o, p), gc_dist(p, d)
    if L < 5:
        return False, 'same airport'
    R = 3440.065
    t13, t12 = math.radians(gc_bearing(o, p)), math.radians(gc_bearing(o, d))
    xt = abs(math.asin(max(-1, min(1, math.sin(do / R) * math.sin(t13 - t12)))) * R)
    if xt > max(40, 0.2 * L):
        return False, 'off the route by %d nm' % xt
    if do + dd > L + max(60, 0.25 * L):
        return False, 'beyond the route'
    if alt < 12000:                       # climbing out or coming in: one end has to be close
        if min(do, dd) > 80:
            return False, 'low but %d nm from either airport' % min(do, dd)
        if vs is not None:
            if vs < -400 and dd > 80:
                return False, 'descending away from the destination'
            if vs > 400 and do > 80:
                return False, 'climbing far from the origin'
    elif trk is not None and dd > 40:     # cruising: should be pointed roughly at the destination
        off = abs((trk - gc_bearing(p, d) + 180) % 360 - 180)
        if off > 70:
            return False, 'heading %d deg off the destination' % off
    return True, ''


# ---------------------------------------------------------------- learned paths
# Where will this aircraft go next? paths.py answers from the recorded passes (it explains how). This side records
# every pass (data/tracks-YYYY-MM.jsonl, positions relative to home), files it with paths.add() when the aircraft
# has gone, and asks for a prediction for each aircraft near enough to be on the map.
HIST_NM = paths.HIST_NM
_paths = {'ready': False, 'pruned': 0.0, 'epoch': 0}


def _dest_bearing(iata):
    """Which way a destination lies from here (degrees), for paths.py; None when unknown or local (an arrival)."""
    p = airports.get(iata)
    if not p or gc_dist(HOME, (p[0], p[1])) < 25:
        return None
    return gc_bearing(HOME, (p[0], p[1]))


paths.bearing_of = _dest_bearing


def learn_track(t, now):
    """An aircraft has left: file its track. Lock held."""
    path = t.get('path') or []
    if len(path) < 8:
        return
    r = route_for(t)
    rec = {'t0': round(path[0][0]), 'cs': t.get('cs') or '', 'dest': r['d']['iata'] if r and r['ok'] else None,
           'pts': [(round(q[0] - path[0][0]), q[1], q[2], q[3], q[4]) for q in path]}
    if _paths['ready']:
        paths.add(rec)
        if now - _paths['pruned'] > 20 * 3600 and time.localtime(now).tm_hour == 3:
            _paths['pruned'] = now                     # once a night: forgetting old passes rebuilds the index (a few seconds)
            if paths.prune(now):
                _paths['epoch'] += 1                   # track numbers have moved: forget which one each aircraft was following
    try:
        with open(os.path.join(DATA, time.strftime('tracks-%Y-%m.jsonl', time.gmtime(now))), 'a') as f:
            f.write(json.dumps(rec, separators=(',', ':')) + '\n')
    except Exception as e:
        log('track log failed:', e)


def load_tracks():
    """Read the recorded passes back in (own thread: two weeks take several seconds, and the page works without)."""
    t = time.time()
    try:
        n = paths.load(DATA, t, lock)
        fl = [T.flow for T in paths.tracks]
        log('learned paths: %d passes, %d points loaded in %.1f s (runway direction: %d along, %d opposite, %d unknown)' % (
            n, len(paths.TS), time.time() - t, fl.count(1), fl.count(2), fl.count(0)))
    except Exception as e:
        log('learned paths: load failed:', e)
    with lock:
        _paths['ready'] = True
        _paths['pruned'] = time.time()


def predict(t, now):
    """[[x, y], ...] every 15 s for up to 5 minutes ahead, or None. Lock held."""
    trk = t.get('trk')
    if not _paths['ready'] or not isinstance(trk, (int, float)) or (t.get('gs') or 0) < 60:
        return None
    path = list(t.get('path') or ())
    if not path or now - path[-1][0] > 2:            # the path is sampled every ~8 s; the aircraft is where it is NOW
        path.append((now, t['x'], t['y'], t['alt'], trk))
    r = route_for(t)
    q = paths.state(path, t.get('cs') or '', r['d']['iata'] if r and r['ok'] else None, t.get('gs'))
    keep = t.get('_follow')
    line, ti = paths.predict(q, now, keep[1] if keep and keep[0] == _paths['epoch'] else None)
    t['_follow'] = (_paths['epoch'], ti)
    return line


def predicted(t, now):
    """predict(), recomputed at most every 6 s per aircraft and only for those near enough to be on the map."""
    if t['dist'] > cfg().get('map_nm', 12) * 1.3:
        return None
    c = t.get('_pred')
    if not c or now - c[0] > 6:
        c = t['_pred'] = (now, predict(t, now))
    return c[1]


# ---------------------------------------------------------------- polling
# Two community feeds with the same API. adsb.fi is the main one (more receivers here: 54 aircraft against 47 in a
# spot check, and it answers in 0.2 s against several). On 2026-12-01..03 it timed out 1,017 times, in runs of up to
# ten minutes, and the map simply froze: Dec 2 recorded a third of a normal day. So when it fails, the same poll asks
# adsb.lol, and adsb.fi is left alone for a minute before it is tried again.
FEEDS = [('adsb.fi', 'https://opendata.adsb.fi/api/v3/lat/%.1f/lon/%.1f/dist/%d'),
         ('adsb.lol', 'https://api.adsb.lol/v2/lat/%.1f/lon/%.1f/dist/%d')]
RECEIVER = 'local receiver'
feed = {'name': FEEDS[0][0], 'retry_main': 0, 'retry_rx': 0, 'said': None}


def receiver_url(c):
    """The address of a local receiver's aircraft.json, from receiver_url, which may also be the address of its map
    (http://host/tar1090/ for readsb, http://host:8080/ for PiAware's SkyAware) or just a host. '' if there is none."""
    u = str(c.get('receiver_url') or '').strip()
    if not u:
        return ''
    if '://' not in u:
        u = 'http://' + u
    if not urllib.parse.urlsplit(u).path.endswith('.json'):
        u = u.split('?')[0].split('#')[0].rstrip('/') + '/data/aircraft.json'
    return u


def receiver_sample(j, radius):
    """A local receiver's aircraft.json as a sample: readsb (tar1090) and dump1090-fa (PiAware) use the same fields as
    the hosted feeds, but list them under 'aircraft' rather than 'ac', and send everything they hear rather than a
    circle round home, so this keeps the aircraft within `radius` nm."""
    ac = j.get('aircraft') if isinstance(j, dict) else None
    if not isinstance(ac, list):
        raise ValueError('no aircraft list in the answer: is that the address of its aircraft.json?')
    near = []
    for a in ac:
        try:
            if isinstance(a, dict) and a.get('hex') and math.hypot(*to_xy(float(a['lat']), float(a['lon']))) <= radius:
                near.append(a)
        except (KeyError, TypeError, ValueError):
            pass                         # no position yet
    return {'ac': near}


def _using(name, errs):
    if feed['said'] != name:             # one log line per change of feed, not one per poll
        log('positions from %s%s' % (name, (' (%s)' % '; '.join(errs)) if errs else ''))
        feed['said'] = name
    feed['name'] = name


def fetch():
    """One sample of the sky. Returns (sample, feed name). Raises only when every feed failed. A local receiver comes
    first when there is one; while it doesn't answer, the hosted feeds stand in, and it is tried again every minute."""
    c = cfg()
    off = math.hypot(*to_xy(*QUERY))
    radius = int(math.ceil(max(c.get('scope_nm', 20), 25) + off + 5))
    now = time.time()
    errs = []
    url = receiver_url(c)
    if url and now >= feed['retry_rx']:
        try:
            sample = receiver_sample(http_json(url, timeout=4), math.ceil(max(c.get('scope_nm', 20), 25) + 5))
        except urllib.error.HTTPError as e:
            errs.append('%s HTTP %d' % (RECEIVER, e.code))
            feed['retry_rx'] = now + 60
        except Exception as e:
            errs.append('%s: %s' % (RECEIVER, str(e)[:100]))
            feed['retry_rx'] = now + 60
        else:
            _using(RECEIVER, errs)
            return sample, RECEIVER
    for i, (name, url) in enumerate(FEEDS):
        if i == 0 and now < feed['retry_main']:
            continue
        try:
            sample = http_json(url % (QUERY[0], QUERY[1], radius), timeout=8)
            if not isinstance(sample.get('ac'), list):
                raise ValueError('no aircraft list in the answer')
        except urllib.error.HTTPError as e:
            errs.append('%s HTTP %d' % (name, e.code))
            if i == 0:
                feed['retry_main'] = now + (300 if e.code == 429 else 60)
            continue
        except Exception as e:
            errs.append('%s: %s' % (name, str(e)[:80]))
            if i == 0:
                feed['retry_main'] = now + 60
            continue
        _using(name, errs)
        return sample, name
    raise RuntimeError('; '.join(errs) or 'no feed tried')


def ingest(sample, now):
    """Merge one sample (from whichever feed) into `tracks`. Lock held. A record that breaks the rules is skipped, never fatal."""
    for a in sample.get('ac') or []:
        try:
            _ingest_one(a, now)
        except Exception as e:
            log_error('skipped an aircraft record', e)


# Feed values are untrusted JSON. Bounds are deliberately generous enough for unusual aircraft,
# but reject non-finite values, booleans and nonsensical magnitudes before doing geometry or arithmetic.
HEX_ID = re.compile(r'~?[0-9a-fA-F]{6}')   # readsb permits "~" for non-ICAO addresses
TRACK_FIELDS = frozenset(('id', 'first', 'trail', 'path', 'min_nm', 'elev_max', 'flyover', 'cs',
                          'reg', 'type', 'desc', 'op', 'kind', 'cat', 'x', 'y', 'vx', 'vy', 'alt',
                          'vs', 'gs', 'trk', 'last', 'lat', 'lon', 'dist', 'elev'))


def _number(value, lo, hi):
    # Range comparisons also reject infinities/NaN, without overflowing on a huge JSON integer.
    return value if type(value) in (int, float) and lo <= value <= hi else None


def _text(value, limit):
    return value if isinstance(value, str) and len(value) <= limit and value.isprintable() else ''


def _complete_track(t):
    # A partial track left behind by an unexpected error must not block every future poll.
    return (isinstance(t, dict) and TRACK_FIELDS <= t.keys()
            and _number(t['last'], 0, 1e12) is not None
            and _number(t['min_nm'], 0, 1e9) is not None
            and _number(t['elev_max'], -1, 90) is not None
            and isinstance(t['trail'], list) and isinstance(t['path'], list))


def _ingest_one(a, now):
    if not isinstance(a, dict):
        return
    hx = a.get('hex')
    lat = _number(a.get('lat'), -90, 90)
    lon = _number(a.get('lon'), -180, 180)
    if not isinstance(hx, str) or len(hx) > 7 or not HEX_ID.fullmatch(hx) or lat is None or lon is None:
        return
    if a.get('alt_baro') == 'ground':
        return
    alt = _number(a.get('alt_baro'), -5000, 150000)
    if alt is None:
        alt = _number(a.get('alt_geom'), -5000, 150000)
    if alt is None:
        return
    seen = 0 if a.get('seen_pos') is None else _number(a['seen_pos'], 0, 20)
    if seen is None:
        return

    # Optional fields may be unavailable; malformed values are treated like missing values.
    gs = _number(a.get('gs'), 0, 3000)
    trk = _number(a.get('track'), 0, 360)
    vs = _number(a.get('baro_rate'), -60000, 60000)
    if vs is None:
        vs = _number(a.get('geom_rate'), -60000, 60000)
    cs = re.sub(r'[^A-Z0-9]', '', _text(a.get('flight'), 32).upper())
    if len(cs) < 3 or cs in CS_JUNK:   # "N", "0", "VFR": not a callsign. The page shows the registration instead.
        cs = ''
    reg = _text(a.get('r'), 32)
    typ = _text(a.get('t'), 16)
    desc = _text(a.get('desc'), 256)
    op = _text(a.get('ownOp'), 256)
    cat = _text(a.get('category'), 8)
    flags = a.get('dbFlags')
    flags = flags if type(flags) is int and 0 <= flags <= 0xffffffff else 0

    x, y = to_xy(lat, lon)
    vx = vy = 0.0
    if gs is not None and trk is not None:
        vx, vy = gs * math.sin(math.radians(trk)), gs * math.cos(math.radians(trk))
        x, y = x + vx * seen / 3600.0, y + vy * seen / 3600.0     # bring the fix up to "now"
    d = math.hypot(x, y)
    el = elevation(d, alt)
    old = tracks.get(hx)
    # Preserve known metadata when a receiver omits it, then enrich missing values.
    if _complete_track(old):
        reg, typ = reg or _text(old.get('reg'), 32), typ or _text(old.get('type'), 16)
        desc, op = desc or _text(old.get('desc'), 256), op or _text(old.get('op'), 256)
    # Retain upstream's local-receiver enrichment, with validated input and output.
    if not typ or not reg:
        info = with_info({'r': reg, 't': typ, 'desc': desc, 'ownOp': op}, hx, d)
        reg, typ = _text(info.get('r'), 32), _text(info.get('t'), 16)
        desc, op = _text(info.get('desc'), 256), _text(info.get('ownOp'), 256)
    kind = kind_of({'t': typ, 'category': cat, 'dbFlags': flags})

    # Prepare a complete update locally. Copy lists only when extending them, so an exception before
    # publishing this record cannot leave a new partial entry or damage an existing good track.
    if _complete_track(old):
        t = dict(old)
    else:
        t = {'id': hx, 'first': now, 'trail': [], 'path': [], 'min_nm': 1e9, 'elev_max': -1, 'flyover': None}
    t.update(cs=cs, reg=reg or _text(t.get('reg'), 32), type=typ or _text(t.get('type'), 16),
             desc=desc or _text(t.get('desc'), 256), op=op or _text(t.get('op'), 256),  # adsb.lol has no desc / ownOp
             kind=kind, cat=cat, x=x, y=y, vx=vx, vy=vy, alt=int(alt), vs=vs, gs=gs, trk=trk, last=now,
             lat=lat, lon=lon, dist=d, elev=el)
    if d < t['min_nm']:
        t.update(min_nm=d, min_alt=int(alt), min_t=now)
    if el > t['elev_max']:
        t.update(elev_max=el, elev_alt=int(alt), elev_nm=d)
    if not t['trail'] or now - t['trail'][-1][0] >= 7:
        t['trail'] = (t['trail'] + [(now, round(x, 2), round(y, 2))])[-40:]  # about 5 minutes of real track
        if trk is not None and d <= HIST_NM and len(t['path']) < 600:
            t['path'] = t['path'] + [(now, round(x, 2), round(y, 2), int(alt), int(trk))]
    tracks[hx] = t
    if cs and d <= max(cfg().get('scope_nm', 20), 25) + 3:
        want_route(cs)


def expire(now):
    """Close passes we have not heard from for 2 minutes. Lock held."""
    incomplete = 0
    for hx, t in list(tracks.items()):
        if not _complete_track(t):
            del tracks[hx]
            incomplete += 1
            continue
        if now - t['last'] <= 120:
            continue
        del tracks[hx]
        try:
            learn_track(t, now)
            if t['min_nm'] <= 15:
                r = route_for(t)
                rec = {'t': round(t.get('min_t', t['last'])), 'hex': hx, 'cs': t['cs'], 'reg': t['reg'], 'type': t['type'],
                       'kind': t['kind'], 'min_nm': round(t['min_nm'], 2), 'min_alt': t.get('min_alt'),
                       'elev_max': round(t['elev_max'], 1), 'elev_alt': t.get('elev_alt'),
                       'elev_nm': round(t.get('elev_nm', 0), 2), 'gs': t.get('gs'),
                       'route': r['text'] if r else None, 'route_ok': bool(r and r['ok']), 'route_src': r['src'] if r else None,
                       'flyover': t['flyover']}
                with open(os.path.join(DATA, time.strftime('passes-%Y-%m.jsonl', time.gmtime(now))), 'a') as f:
                    f.write(json.dumps(rec) + '\n')
        except Exception as e:
            log_error('could not close a pass', e)
    if incomplete:
        log('discarded %d incomplete aircraft track(s)' % incomplete)
    for hx in [h for h, until in cooldown.items() if until < now]:
        del cooldown[hx]


def route_for(t):
    """The route to show for this aircraft, or why none: FlightAware's live answer if we have one, otherwise the first
    candidate (FlightAware's earlier answer for this flight number, then VRS legs, then adsbdb) that fits its position."""
    cs = t.get('cs')
    if not cs:
        return None

    def out(src, o, d, ok, why, eta=None):
        dpos = airports.get(d['iata']) if d.get('lat') is None else [d['lat'], d['lon']]
        return {'ok': ok, 'why': why, 'src': src, 'text': '%s-%s' % (o['iata'], d['iata']), 'eta': eta, 'dpos': dpos,
                'o': {'iata': o['iata'], 'city': o['city']}, 'd': {'iata': d['iata'], 'city': d['city']}}
    f = fa.get(cs)
    if f and f['r'] and f['hex'] == t['id'] and time.time() - f['t'] < FA_TTL:      # the flight in the air right now
        return out('flightaware', f['r']['o'], f['r']['d'], True, '', f['r'].get('eta'))
    cands = []
    k = learned.get(cs)
    if k and k['o']['iata'] in airports and k['d']['iata'] in airports:
        cands.append({'src': 'learned', 'o': {**k['o'], 'lat': airports[k['o']['iata']][0], 'lon': airports[k['o']['iata']][1]},
                      'd': {**k['d'], 'lat': airports[k['d']['iata']][0], 'lon': airports[k['d']['iata']][1]}})
    cands += (routes.get(cs) or {}).get('c') or []
    first = None
    for c in cands:
        ok, why = plausible(c, t['lat'], t['lon'], t['alt'], t.get('trk'), t.get('vs'))
        if ok:
            return out(c['src'], c['o'], c['d'], True, '')
        first = first or out(c['src'], c['o'], c['d'], False, why)
    return first


def interest(t):
    """How much this aircraft is worth pointing out (the map features the highest few, not the nearest): how high in
    the sky it is or is about to be, whether it is coming our way, and a little for the unusual. An aircraft low over a
    far-off runway scores below zero: it is a dot on the horizon."""
    peak = t['elev']
    for dt in range(15, 181, 15):
        x, y = t['x'] + t['vx'] * dt / 3600.0, t['y'] + t['vy'] * dt / 3600.0
        peak = max(peak, 0.85 * elevation(math.hypot(x, y), t['alt'] + (t['vs'] or 0) * dt / 60.0))
    s = peak
    if t['x'] * t['vx'] + t['y'] * t['vy'] < 0:
        s += 5
    s += {'military': 15, 'heli': 6}.get(t['kind'], 0)
    if t['alt'] - cfg().get('home_elev_ft', 0) < 1500 and t['dist'] > 4:
        s -= 20
    return round(s, 1)


def eta_minutes(t, r, now):
    """Minutes until it lands: FlightAware's own estimate when we have it, otherwise distance to go at its speed
    (rough: a straight line at cruise speed plus an approach, or vectors if it is already near the airport)."""
    if not r or not r['ok']:
        return None
    if r.get('eta'):
        m = (r['eta'] - now) / 60.0
        if -2 <= m <= 20 * 60:
            return max(0, int(round(m)))
    gs = t.get('gs') or 0
    if not r.get('dpos') or gs < 100:
        return None
    rem = gc_dist((t['lat'], t['lon']), r['dpos'])
    if rem < 60 and t['alt'] < 12000:
        return int(round(rem * 1.3 / max(gs, 140) * 60 + 2))
    return int(round(rem / max(gs, 430) * 60 + 12))


def describe(t):
    """The record the page gets for one aircraft."""
    cs = t['cs']
    m = AIRLINE_CS.match(cs) if cs else None
    al = (airlines.get(m.group(1)) or {}).get('a') if m else None
    num = m.group(2).lstrip('0') or '0' if m else ''
    r = route_for(t)
    return {
        'id': t['id'], 'cs': cs or t['reg'] or t['id'].upper(), 'reg': t['reg'], 'type': t['type'],
        'type_name': type_name(t['type'], t['desc']), 'kind': t['kind'], 'op': operator(t['op']),
        'shape': shape_of(t['type'], t['kind'], t.get('cat', ''))[0], 'size': shape_of(t['type'], t['kind'], t.get('cat', ''))[1],
        'airline': short_airline(al['name']) if al else None,
        'code': ('%s %s' % (al['iata'], num)) if al and al.get('iata') else None,
        'flight': ('%s %s' % (short_airline(al['name']), num)) if al else (cs or t['reg'] or t['id'].upper()),
        'route': {'o': r['o'], 'd': r['d']} if r and r['ok'] else None,
        'route_src': r['src'] if r and r['ok'] else None,
        'route_pending': any(q[0] == cs for q in fa_q),
        'route_rejected': ('%s (%s)' % (r['text'], r['why'])) if r and not r['ok'] else None,
        'eta_min': eta_minutes(t, r, time.time()), 'score': interest(t),
        'x': round(t['x'], 3), 'y': round(t['y'], 3), 'vx': round(t['vx'], 1), 'vy': round(t['vy'], 1),
        'alt': t['alt'], 'vs': t['vs'], 'gs': t['gs'], 'trk': t['trk'],
        'dist': round(t['dist'], 2), 'brg': round(math.degrees(math.atan2(t['x'], t['y'])) % 360),
        'look': compass(math.degrees(math.atan2(t['x'], t['y'])) % 360), 'elev': round(t['elev'], 1),
        'trail': [[p[1], p[2]] for p in t['trail'][:-1]], 'ahead': predicted(t, time.time()),
    }


# ---------------------------------------------------------------- tier 2: flyover
def qualifies(x, y, alt):
    """'low' / 'high' / None. What matters is how high in the sky the aircraft APPEARS from the house (elevation
    angle): a jet 4 miles off at 6,500 ft is only 14 degrees up, behind the trees. Low traffic (you hear it) needs
    less elevation than airliners at cruise, which pass within a few miles all day."""
    f = cfg().get('flyover', {})
    d = math.hypot(x, y)
    lo, hi = f.get('low', {}), f.get('high', {})
    el = elevation(d, alt)
    if alt <= lo.get('max_alt_ft', 15000):
        return 'low' if el >= lo.get('min_elev_deg', 20) and d <= lo.get('max_nm', 4) else None
    return 'high' if el >= hi.get('min_elev_deg', 55) else None


def soon(t, lead):
    """(reason, miss distance) if the aircraft qualifies now or within `lead` seconds on its present track."""
    best = None
    for dt in (0, lead / 2.0, lead):
        x, y = t['x'] + t['vx'] * dt / 3600.0, t['y'] + t['vy'] * dt / 3600.0
        alt = t['alt'] + (t['vs'] or 0) * dt / 60.0
        why = qualifies(x, y, alt)
        if why and (best is None or math.hypot(x, y) < best[1]):
            best = (why, math.hypot(x, y))
    return best


def step_flyover(now):
    """Start / hold / end the takeover. Lock held. Returns webhook payloads to send."""
    global flyover
    f = cfg().get('flyover', {})
    out = []
    if flyover:
        t = tracks.get(flyover['id'])
        held = now - flyover['since']
        end = None
        if not t or now - t['last'] > 30:
            end = 'lost'
        elif held > f.get('max_hold_s', 240):
            end = 'max hold'
        elif held >= f.get('min_hold_s', 25) and not qualifies(t['x'], t['y'], t['alt']):
            receding = t['x'] * t['vx'] + t['y'] * t['vy'] > 0
            if flyover['reason'] == 'low':
                gone = t['elev'] < f.get('low', {}).get('exit_elev_deg', 12) or t['dist'] > f.get('low', {}).get('max_nm', 4) + 1
            else:
                gone = t['elev'] < f.get('high', {}).get('exit_elev_deg', 35)
            if receding and gone:
                end = 'passed'
        if end:
            log('flyover end  %s (%s, %ds)' % (flyover['cs'], end, held))
            cooldown[flyover['id']] = now + f.get('cooldown_s', 600)
            out.append({'event': 'end', 'id': flyover['id'], 'flight': flyover['cs'], 'why': end})
            flyover = None
    if not flyover:
        kinds = f.get('kinds')
        best = None
        for t in tracks.values():
            if now - t['last'] > 15 or t['id'] in cooldown or (kinds and t['kind'] not in kinds):
                continue
            if soon(t, f.get('lead_s', 30) + 20):       # a little ahead of the takeover, so the route is there when it opens
                want_fa(t, now)
            s = soon(t, f.get('lead_s', 30))
            if s and (best is None or s[1] < best[1][1]):
                best = (t, s)
        if best:
            t, (why, miss) = best
            t['flyover'] = why
            want_fa(t, now)
            d = describe(t)
            flyover = {'id': t['id'], 'reason': why, 'since': now, 'cs': d['cs']}
            log('flyover start %s %s (%s, %.1f nm, %d ft, elev %d)' % (d['cs'], d['type'], why, t['dist'], t['alt'], t['elev']))
            out.append({'event': 'start', 'id': t['id'], 'reason': why, 'flight': d['flight'], 'callsign': d['cs'],
                        'type': d['type_name'], 'route': ('%s-%s' % (d['route']['o']['iata'], d['route']['d']['iata'])) if d['route'] else None,
                        'alt': t['alt'], 'dist_nm': round(t['dist'], 1), 'look': d['look']})
    if len(out) == 2:
        # One flyover ended and the next began in the same cycle. Home Assistant must not get "-end" and "-start"
        # back to back: on 2026-11-29 its second run read the tablet's state before the first run's clean-up had
        # landed, and the screen stayed on for 6.5 hours. Send only the start; the takeover simply carries on.
        out = [p for p in out if p['event'] == 'start']
    return out


def send_webhooks(payloads):
    for p in payloads:
        if NOTIFY:
            try:
                NOTIFY(p)
            except Exception as e:
                log('notify failed:', str(e)[:100])
            continue
        if not WEBHOOK:
            continue
        try:
            # one HA webhook per event ("<url>-start", "-end", "-home"), so automations trigger on exactly one
            req = urllib.request.Request(WEBHOOK + '-' + p['event'], data=json.dumps(p).encode(), headers={**UA, 'Content-Type': 'application/json'})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as e:
            log('webhook failed:', str(e)[:100])


def map_notes(c):
    """Place names for the map view, and far-off landmarks as a bearing from the house (drawn on the rim)."""
    out = {'places': [], 'landmarks': []}
    for p in c.get('places', []):
        x, y = to_xy(p['lat'], p['lon'])
        out['places'].append({'name': p['name'], 'x': round(x, 2), 'y': round(y, 2), 'big': bool(p.get('big')), 'anchor': p.get('anchor')})
    for p in c.get('landmarks', []):
        out['landmarks'].append({'name': p['name'], 'brg': round(gc_bearing(HOME, (p['lat'], p['lon']))), 'dist_nm': round(gc_dist(HOME, (p['lat'], p['lon'])))})
    return out


_beat = {'t': 0}


def poll_loop():
    global snapshot
    backoff = 0
    stop = STOP
    while not stop.is_set():
        c = cfg()
        now = time.time()
        err = None
        try:
            sample, src = fetch()
            backoff = 0
        except Exception as e:
            err = str(e)[:160]
            backoff = 15
            sample = src = None
            feed['said'] = None
        close = False
        try:
            hooks = []
            with lock:
                if sample is not None:
                    ingest(sample, now)
                expire(now)
                hooks = step_flyover(now)
                scope = c.get('scope_nm', 20)
                live = [t for t in tracks.values() if now - t['last'] <= 30 and t['dist'] <= scope * 1.15]
                live.sort(key=lambda t: t['dist'])
                ok = sample is not None or (snapshot['ok'] and now - snapshot['t'] < 45)
                if sample is not None or not ok:
                    snapshot = {'t': now if sample is not None else snapshot['t'], 'ok': ok, 'err': err, 'feed': feed['name'],
                                'scope_nm': scope, 'map_nm': c.get('map_nm', 12), 'units': c.get('units', 'imperial'), 'home_elev_ft': c.get('home_elev_ft', 0), 'ac': [describe(t) for t in live],
                                'flyover': dict(flyover) if flyover else None, 'runway_dir': paths._flow['dir'],
                                'marks': [{'id': m['id'], 'x': round(to_xy(m['lat'], m['lon'])[0], 2), 'y': round(to_xy(m['lat'], m['lon'])[1], 2)}
                                          for m in c.get('airports', [])], **map_notes(c)}
                elif flyover is None and snapshot.get('flyover'):
                    snapshot = {**snapshot, 'flyover': None}
                close = bool(flyover) or any(t['dist'] < 8 for t in live)
            if err:
                log(err)
            # Heartbeat for Home Assistant's dead-man alert ('Alert: flight display'): sent every few minutes, and only
            # while the data is fresh, so both "the collector died" and "the feed went away" show up as silence.
            if (WEBHOOK or NOTIFY) and sample is not None and now - _beat['t'] > 300:
                _beat['t'] = now
                hooks = hooks + [{'event': 'beat', 'aircraft': len(live)}]
            if hooks:
                threading.Thread(target=send_webhooks, args=(hooks,), daemon=True).start()
        except Exception as e:           # never let one bad poll end the polling: the sensors would freeze
            log_error('poll failed', e)
            backoff = 5
        wait = c.get('poll_close_s', 4) if close else c.get('poll_s', 8)
        if src == RECEIVER:              # on the local network: ask as often as the receiver updates, near enough
            wait = min(wait, c.get('poll_receiver_s', 2))
        stop.wait(backoff or wait)


# ---------------------------------------------------------------- time-lapse page (www/history.html)
LOGS = re.compile(r'^(tracks|passes)-(\d{4})-(\d{2})\.jsonl$')


def prune_logs(now):
    """Delete the monthly pass and track logs more than keep_months whole months old (0: keep them all). The default,
    7, keeps everything path prediction can still use (up to 180 days) and the time-lapse's 30 days. Returns the
    names deleted."""
    keep = cfg().get('keep_months', 7)
    if not isinstance(keep, int) or isinstance(keep, bool) or keep <= 0:
        return []
    y, m = time.gmtime(now)[:2]                      # the logs are named by UTC month
    first = y * 12 + m - 1 - keep                    # the oldest month kept
    gone = []
    for n in sorted(os.listdir(DATA)):
        g = LOGS.match(n)
        if g and int(g.group(2)) * 12 + int(g.group(3)) - 1 < first:
            try:
                os.remove(os.path.join(DATA, n))
                gone.append(n)
            except OSError as e:
                log('could not delete %s: %s' % (n, e))
    if gone:
        log('deleted logs older than %d month%s: %s' % (keep, '' if keep == 1 else 's', ', '.join(gone)))
    return gone


def history_loop():
    """Rebuild the packed history the time-lapse page reads: at start-up if it is missing or a day old, then every
    night at about 03:20, after deleting logs older than keep_months (prune_logs). history.py does it in a process of
    its own (a few seconds, tens of MB), so the polling never waits on it."""
    import subprocess
    import sys
    out = os.path.join(DATA, 'history-data.json')
    stop = STOP
    stop.wait(60)
    while not stop.is_set():
        try:
            age = time.time() - os.path.getmtime(out)
        except OSError:
            age = 1e9
        lt = time.localtime()
        if age > 26 * 3600 or (age > 3600 and lt.tm_hour == 3 and lt.tm_min >= 20):
            try:
                prune_logs(time.time())
                with open(os.path.join(DATA, '.effective-config.json'), 'w') as f:
                    json.dump(cfg(), f)
                env = {**os.environ, 'FW_HOME_LAT': repr(HOME[0]), 'FW_HOME_LON': repr(HOME[1])}
                p = _proc['p'] = subprocess.Popen([sys.executable, os.path.join(APP, 'history.py'), DATA, DATA, '--config', os.path.join(DATA, '.effective-config.json')],
                                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
                try:
                    so, se = p.communicate(timeout=900)
                except subprocess.TimeoutExpired:
                    p.kill()
                    so, se = p.communicate()
                finally:
                    _proc['p'] = None
                log('time-lapse data:', (so.strip() or se.strip() or 'no output')[-200:])
            except Exception as e:
                log('time-lapse data failed:', str(e)[:120])
            # nothing recorded yet (a new install): try again in 10 minutes rather than an hour
            stop.wait(3600 if os.path.isfile(out) else 600)
        stop.wait(300)


# ---------------------------------------------------------------- demo states (page development / screenshots)
def demo(which):
    def ac(i, cs, flight, airline, typ, tn, kind, x, y, alt, vs, gs, trk, route):
        d = math.hypot(x, y)
        vx, vy = gs * math.sin(math.radians(trk)), gs * math.cos(math.radians(trk))
        brg = math.degrees(math.atan2(x, y)) % 360
        return {'id': 'demo%d' % i, 'cs': cs, 'reg': '', 'type': typ, 'type_name': tn, 'kind': kind, 'op': '',
                'shape': shape_of(typ, kind)[0], 'size': shape_of(typ, kind)[1],
                'airline': airline, 'flight': flight, 'code': None, 'route': route, 'route_rejected': None,
                'route_src': 'demo' if route else None, 'route_pending': False,
                'eta_min': {'DAL179': 7, 'ASA1660': 31, 'SKW3471': 95, 'SWA1886': 2, 'ASA595': 205, 'FDX1252': 14, 'ACA553': 118}.get(cs), 'score': round(elevation(d, alt) + (0 if alt > 3000 or d < 5 else -20), 1), 'x': x, 'y': y, 'vx': vx, 'vy': vy,
                'alt': alt, 'vs': vs, 'gs': gs, 'trk': trk, 'dist': round(d, 2), 'brg': round(brg), 'look': compass(brg),
                'elev': round(elevation(d, alt), 1),
                'trail': [[x - vx * k * 8 / 3600, y - vy * k * 8 / 3600] for k in range(6, 0, -1)], 'ahead': None}

    def rt(o, oc, d, dc):
        return {'o': {'iata': o, 'city': oc}, 'd': {'iata': d, 'city': dc}}

    def flown(corners, step, n):
        """The path through these corners, turns rounded off, as n points `step` nm apart (the 'ahead' line)."""
        pts = [corners[0]]
        for a, b, c in zip(corners, corners[1:], corners[2:]):
            for f in (0.6, 0.8):                                    # ease into the turn ...
                pts.append([b[0] + (a[0] - b[0]) * (1 - f) * 0.5, b[1] + (a[1] - b[1]) * (1 - f) * 0.5])
            for f in (0.2, 0.4):                                    # ... and out of it
                pts.append([b[0] + (c[0] - b[0]) * f * 0.5, b[1] + (c[1] - b[1]) * f * 0.5])
        pts.append(corners[-1])
        out, left, i = [], step, 0
        while i < len(pts) - 1 and len(out) < n:
            (x0, y0), (x1, y1) = pts[i], pts[i + 1]
            seg = math.hypot(x1 - x0, y1 - y0)
            if seg >= left:
                f = left / seg
                q = [x0 + (x1 - x0) * f, y0 + (y1 - y0) * f]
                out.append([round(q[0], 2), round(q[1], 2)]); pts[i] = q; left = step
            else:
                left -= seg; i += 1
        return out

    # A picture that makes sense around downtown Portland, with PDX landing west (runway 28, 299° true; the runway's
    # east end is 4.2 nm east, 3.9 nm north of downtown). The Delta from Amsterdam is on a wide downwind leg south of
    # the airport, and its line ahead is the way such arrivals go on: east past the airport, a left turn onto base,
    # and another onto final for runway 28. The Southwest is already on final, the Alaska has just taken off from
    # 28, the SkyWest is climbing out south-west, and the rest pass over or fly locally.
    fleet = [
        ac(1, 'DAL179', 'Delta 179', 'Delta', 'A339', 'A330-900', 'large', -0.94, 1.97, 8000, -800, 220, 119, rt('AMS', 'Amsterdam', 'PDX', 'Portland')),
        ac(2, 'ASA1660', 'Alaska 1660', 'Alaska', 'B738', '737-800', 'large', 9.5, 12.0, 28300, -2300, 454, 5, rt('DFW', 'Dallas-Fort Worth', 'SEA', 'Seattle')),
        ac(3, 'N18AC', 'N18AC', None, 'C172', 'Cessna 172', 'light', -9.8, 4.6, 2500, 0, 94, 250, None),
        ac(4, 'SKW3471', 'SkyWest 3471', 'SkyWest', 'E75L', 'E175', 'large', -9.0, -6.0, 12500, 2000, 290, 200, rt('PDX', 'Portland', 'SFO', 'San Francisco')),
        ac(5, 'N417LF', 'N417LF', None, 'EC35', 'EC135', 'heli', 3.2, -2.4, 1400, 300, 110, 320, None),
        ac(6, 'SWA1886', 'Southwest 1886', 'Southwest', 'B38M', '737 MAX 8', 'large', 8.75, 1.36, 1700, -750, 145, 299, rt('SJC', 'San Jose', 'PDX', 'Portland')),
        ac(7, 'ASA595', 'Alaska 595', 'Alaska', 'B739', '737-900', 'large', -1.75, 7.18, 4500, 2500, 200, 299, rt('PDX', 'Portland', 'ANC', 'Anchorage')),
        ac(8, 'FDX1252', 'FedEx 1252', 'FedEx', 'MD11', 'MD-11', 'large', -5.0, -7.0, 9000, -1500, 260, 20, rt('MEM', 'Memphis', 'PDX', 'Portland')),
        ac(9, 'ACA553', 'Air Canada 553', 'Air Canada', 'A321', 'A321', 'large', 5.0, 21.0, 37000, 0, 470, 165, rt('YVR', 'Vancouver', 'LAX', 'Los Angeles')),
        ac(10, 'N522SR', 'N522SR', None, 'SR22', 'Cirrus SR22', 'light', 10.5, 1.0, 3000, 0, 150, 80, None),
    ]
    # behind it, the five minutes a real aircraft shows (a point every 7 s): down from the north-north-west past
    # Sauvie Island, then a left turn onto the downwind leg
    fleet[0]['trail'] = flown([[-0.94, 1.97], [-3.65, 3.47], [-5.0, 6.0], [-8.0, 15.0], [-10.0, 21.0]], 0.45, 40)[::-1]
    fleet[0]['ahead'] = flown([[-0.94, 1.97], [8.31, -3.16], [10.33, 0.49], [4.2, 3.88], [3.0, 4.55]], 1.15, 20)
    c = cfg()
    marks = [{'id': m['id'], 'x': round(to_xy(m['lat'], m['lon'])[0], 2), 'y': round(to_xy(m['lat'], m['lon'])[1], 2)} for m in c.get('airports', [])]
    base = {'t': time.time(), 'ok': True, 'err': None, 'scope_nm': c.get('scope_nm', 20), 'map_nm': c.get('map_nm', 12), 'units': c.get('units', 'imperial'), 'home_elev_ft': c.get('home_elev_ft', 0),
            'marks': marks, 'flyover': None, 'demo': which, **map_notes(c)}
    if which == 'quiet':
        return {**base, 'ac': []}
    if which == 'offline':
        return {**base, 'ok': False, 'err': 'adsb.fi: demo outage', 'ac': []}
    if which == 'flyover':
        return {**base, 'ac': fleet, 'flyover': {'id': 'demo1', 'reason': 'low', 'since': time.time() - 12, 'cs': 'DAL179'}}
    if which == 'flyover-noroute':
        fleet[4].update(x=0.6, y=-0.5, dist=0.78, look='SE', op='Life Flight Network')
        return {**base, 'ac': fleet, 'flyover': {'id': 'demo5', 'reason': 'low', 'since': time.time() - 12, 'cs': 'N417LF'}}
    if which == 'flyover-airline':
        fleet[1].update(x=1.1, y=2.0, dist=2.28, look='NE', route=None, code='AS 1660', alt=33000, vs=0)
        return {**base, 'ac': fleet, 'flyover': {'id': 'demo2', 'reason': 'high', 'since': time.time() - 12, 'cs': 'ASA1660'}}
    return {**base, 'ac': sorted(fleet, key=lambda a: a['dist'])}


# ---------------------------------------------------------------- page version
_build = {'t': 0, 'v': ''}


def build_id():
    """Changes whenever anything in www/ does. The page compares it with the one it was served with and reloads
    itself under a new address if they differ: the wall tablet's browser otherwise keeps showing its cached copy."""
    now = time.time()
    if now - _build['t'] > 5:
        h = hashlib.md5()
        root = os.path.join(APP, 'www')
        for n in sorted(os.listdir(root)):
            if n.startswith('history'):          # the time-lapse page is its own thing: editing it must not reload the board
                continue
            st = os.stat(os.path.join(root, n))
            h.update(('%s:%d:%d;' % (n, st.st_size, int(st.st_mtime))).encode())
        _build.update(t=now, v=h.hexdigest()[:10])
    return _build['v']


# ---------------------------------------------------------------- http
MIME = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css', '.png': 'image/png',
        '.svg': 'image/svg+xml', '.json': 'application/json', '.ico': 'image/x-icon'}


DATA_FILES = ('history-data.json', 'history-data.bin', 'basemap.json')     # generated, so they live in DATA


def respond(method, path, query):
    """One request to the page or its API, whoever serves it (the stdlib server below, or Home Assistant's
    http/views in the integration). Returns (status, body bytes, content type)."""
    if method == 'POST':
        # the page calls this when it is tapped on a wall tablet (?kiosk=1): whoever listens puts the tablet back
        if path == '/api/dismiss':
            threading.Thread(target=send_webhooks, args=([{'event': 'home'}],), daemon=True).start()
            return 200, b'{"ok":true}', 'application/json'
        return 404, b'not found\n', 'text/plain'
    if path == '/api/state':
        if query.get('demo'):
            s = demo(query['demo'][0])
        else:
            with lock:
                s = dict(snapshot)
        s['now'] = time.time()
        s['age'] = round(s['now'] - s['t'], 2)
        s['aeroapi'] = {'on': bool(AERO_KEY), 'today': fa_used['day_n'], 'month': fa_used['month_n']}
        s['build'] = build_id()
        return 200, json.dumps(s, separators=(',', ':')).encode(), 'application/json'
    if path == '/healthz':
        with lock:
            age, ok = time.time() - snapshot['t'], snapshot['ok']
        if not _writable['ok']:
            return 503, ('cannot write to the data folder %s: check its owner\n' % DATA).encode(), 'text/plain'
        return (200 if ok and age < 90 else 503), ('ok age=%.0f\n' % age).encode(), 'text/plain'
    rel = 'index.html' if path in ('/', '') else path.lstrip('/')
    root = DATA if rel in DATA_FILES else os.path.join(APP, 'www')
    full = os.path.normpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return 404, b'not found\n', 'text/plain'
    with open(full, 'rb') as f:
        body = f.read()
    if rel == 'index.html':
        body = body.replace(b'__BUILD__', build_id().encode())
    elif rel == 'history.html':          # build_id leaves the time-lapse out, so its script goes by its own contents
        with open(os.path.join(root, 'history.js'), 'rb') as f:
            body = body.replace(b'__BUILD__', hashlib.md5(f.read()).hexdigest()[:10].encode())
    return 200, body, MIME.get(os.path.splitext(full)[1], 'application/octet-stream')


class H(BaseHTTPRequestHandler):
    server_version = 'flightwall'

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        self.send(*respond('POST', urllib.parse.urlsplit(self.path).path, {}))

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        self.send(*respond('GET', u.path, urllib.parse.parse_qs(u.query)))


def start(build_area=None):
    """Start the collector threads. build_area: a callable run once in the background when DATA/area.json is missing
    (area.py: the map and the place / airport lists, from OpenStreetMap)."""
    global STOP, flyover, snapshot
    if _threads:                         # start() without stop() (neither host does it, but it is cheap to be safe)
        stop()
    STOP = threading.Event()
    with lock:                           # what a previous run left behind (a reload keeps this module and its state)
        flyover = None
        snapshot = {'t': 0, 'ok': False, 'err': 'starting', 'ac': []}
        lookup_q.clear()
        fa_q.clear()
        fa_used.pop('broken', None)
    os.makedirs(DATA, exist_ok=True)
    try:                                 # everything worth keeping goes here: say so loudly if it cannot
        probe = os.path.join(DATA, '.write-test')
        with open(probe, 'w') as f:
            f.write('ok')
        os.remove(probe)
        _writable['ok'] = True
    except OSError as e:
        _writable['ok'] = False
        log('CANNOT WRITE TO THE DATA FOLDER %s (%s): nothing will be recorded. In Docker: make ./data owned by '
            'FW_UID:FW_GID (1000:1000 unless set), e.g. sudo chown 1000:1000 data' % (DATA, e))
    cfg()
    load_cache()
    try:
        with open(os.path.join(DATA, 'aeroapi.json')) as fh:
            fa_used.update(json.load(fh))
    except FileNotFoundError:
        pass
    except Exception as e:               # unreadable: the month's count is unknown, so spend nothing until it is fixed
        fa_used['broken'] = True
        log('aeroapi counter (aeroapi.json) unreadable, so no FlightAware lookups: fix or delete it, then reload:', e)
    log('flightwall %s, query point %.1f,%.1f, %s, aeroapi %s, receiver %s' % (
        VERSION, QUERY[0], QUERY[1], 'Home Assistant events' if NOTIFY else ('webhook set' if WEBHOOK else 'no webhook'),
        'set' if AERO_KEY else 'not set', receiver_url(cfg()) or 'none'))
    def spawn(target, *args, wait=True):
        th = threading.Thread(target=target, args=args, daemon=True, name='flightwall-' + getattr(target, '__name__', 'job'))
        if wait:
            _threads.append(th)
        th.start()
    if build_area and not os.path.isfile(os.path.join(DATA, 'area.json')):
        spawn(build_area, wait=False)    # (may sit minutes in an Overpass download; once stopped it writes nothing)
    if not _paths['ready']:
        spawn(load_tracks)
    spawn(history_loop)
    spawn(fa_worker)
    # a restart forgets any takeover that was in progress: say it is over so a tablet is not left on the page
    threading.Thread(target=send_webhooks, args=([{'event': 'end', 'id': None, 'flight': None, 'why': 'collector start'}],), daemon=True).start()
    spawn(lookup_worker)
    spawn(poll_loop)


def stop(wait=15.0):
    """Stop every loop and WAIT for them (up to `wait` seconds), so that a reload never has two sets of workers
    sharing the queues; then save what is worth keeping."""
    STOP.set()
    p = _proc['p']
    if p and p.poll() is None:
        p.terminate()
    deadline = time.time() + wait
    for th in _threads:
        th.join(max(0.0, deadline - time.time()))
    left = [th.name for th in _threads if th.is_alive()]
    if left:
        log('still finishing after %.0f s: %s' % (wait, ', '.join(left)))
    _threads.clear()
    try:
        save_cache()
    except Exception as e:
        log('cache save failed:', e)


if __name__ == '__main__':
    import sys
    sys.path.insert(0, APP)
    import area
    try:
        home = (float(os.environ['FW_HOME_LAT']), float(os.environ['FW_HOME_LON']))
    except (KeyError, ValueError):
        sys.exit('Set FW_HOME_LAT and FW_HOME_LON (your home, in decimal degrees) in .env')
    configure(home, os.environ.get('FW_DATA', '/data'),
              aero_key=os.environ.get('FW_AEROAPI_KEY', ''), webhook=os.environ.get('FW_WEBHOOK_URL', ''),
              config=os.environ.get('FW_CONFIG') or None,
              overrides={'receiver_url': os.environ['FW_RECEIVER_URL'].strip()} if os.environ.get('FW_RECEIVER_URL', '').strip() else None)
    start(build_area=lambda: area.build(HOME, DATA, log=log))
    port = int(os.environ.get('FW_PORT', '8099'))
    log('page on :%d' % port)
    ThreadingHTTPServer(('0.0.0.0', port), H).serve_forever()
