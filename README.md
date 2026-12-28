# Flightwall

A Home Assistant integration for a wall tablet that tells you what's flying over your house.

Between flyovers it shows a map of the sky around home, with every aircraft on it. When one is really overhead, the
screen turns into a split-flap departures board: the flight, where it's going, how high it is and which way to look.

No receiver, antenna or account needed: aircraft positions come free from the [adsb.fi](https://adsb.fi) volunteer
network, so all it needs is an internet connection and some coverage near you (most of North America and Europe).
If you run your own receiver, it can read that instead.

![The map](docs/img/map.jpg)

<p>
  <img src="docs/img/flyover.jpg" alt="Flyover board" width="49%">
  <img src="docs/img/timelapse-morning.webp" alt="Time-lapse: a typical morning, 06:00 to noon" width="49%">
</p>

*The map and the flyover board, with the built-in demo data over Portland: a Delta flight from Amsterdam coming round
to land at PDX. The solid line is where it has flown, the dotted line where it will fly next. Beside the board, six
hours of a typical morning from the [time-lapse](#time-lapse), made from 19 days of real recordings (centred on a
public stand-in for home).*

## What it does

- **Map of your area, drawn by itself.** It fetches the rivers, freeways, runways, nearby towns and airports from
  OpenStreetMap the first time it starts. You don't configure anything.
- **Aircraft you can recognise.** Nine top-down silhouettes (airliner, wide-body, regional jet, turboprop, light prop,
  helicopter, military …) sized relative to a 737, coloured by altitude.
- **Where it will go next.** The dotted line ahead of the featured aircraft is the path that earlier aircraft flew
  from the same spot, heading and height. Arrivals bend round to the runway, departures turn on course and trainers fly
  circuits, so it isn't just a straight line, and it gets better the longer it runs:
  [how it learns](#how-it-learns-where-aircraft-go).
- **The interesting aircraft first.** The panel cycles through the aircraft that are, or soon will be, high in your
  sky and coming your way, plus helicopters and military, not simply the nearest.
- **A flyover takeover.** When an aircraft is about to pass close overhead, the page becomes the split-flap board,
  and Home Assistant gets a `binary_sensor` and events. The included blueprint uses them to flip a wall tablet to the
  board and back.
- **Routes you can trust.** Free route databases are often wrong (they're keyed by flight number, which airlines
  reuse), so a route is shown only when it fits where the aircraft actually is and where it's heading. An optional
  FlightAware key confirms the route on the flyover board.
- **A time-lapse of your sky.** Each night your recordings become a replay, a typical day and a long exposure of
  everything that flew over: [see below](#time-lapse).
- **Made for a tablet on the wall**, landscape or portrait: on an upright screen the details go under the map, and the
  board is stacked to fit. It redraws only when the data changes and glides at 5 frames a second, so it
  doesn't cook an old tablet. It reloads itself when it's updated, even in kiosk browsers that cache hard.

## Install

Flightwall is a custom integration, from this repository. It needs Home Assistant 2025.1 or later.

- **Home Assistant 2026.11 and later:** Settings → Marketplace → Add from link → paste
  `https://github.com/mthole/flightwall` (the first time, you're asked to connect GitHub) → install **Flightwall**.
- **Older versions, with HACS:** HACS → ⋮ → Custom repositories → add `https://github.com/mthole/flightwall` as an
  **Integration** → install **Flightwall** → restart Home Assistant.
- **By hand:** copy `custom_components/flightwall` into your config folder's `custom_components/`, then restart.

Then go to Settings → Devices & services → Add integration → **Flightwall**. It uses your home location and
elevation from Home Assistant (set under Settings → System). Leave the FlightAware key empty unless you have one
(see [Routes](#routes)), and the receiver empty unless you run one (see [Your own receiver](#your-own-receiver)). Within a minute it is tracking aircraft, and the map arrives a minute or so later, once
OpenStreetMap has answered.

When you update Flightwall later, restart Home Assistant; open dashboards and wall tablets reload by themselves.

### The card

The card comes with the integration, so there is no dashboard resource to add. After adding the integration, reload
the page (in the mobile app, pull down from the top): until then the dashboard can't find the card, and says
`Custom element not found: flightwall-card`. Then: Edit dashboard → Add card → search for **Flightwall**. It works best as the only card in
a **Panel** view, where it fills the screen, and works in any other view too. Its options go in the card's code
editor:

```yaml
type: custom:flightwall-card
view: map
```

| Option | Default | |
|---|---|---|
| `view` | `map` | Between flyovers: `map`, `dome` (the sky view, below), or `scope` (the map, and never take over the card). |
| `zoom` | `map_nm` (12) | Map radius in nautical miles (the screen itself shows your units). Not used by `dome`. |
| `kiosk` | off; on in Kiosk Satellite | On a wall tablet: a tap fires `flightwall_dismiss` (the blueprint sends the tablet back) instead of stepping to the next aircraft. |
| `aspect_ratio` | `16/10` | Outside panel and sections views, which size the card themselves. A card taller than it is wide, such as `10/16`, gets the portrait layout. |
| `page` | | `history` for the [time-lapse](#time-lapse) page. |

<img src="docs/img/dome.jpg" alt="The sky view" width="49%">

*`view: dome`: the sky as you see it lying on your back, overhead in the middle and the horizon at the rim.*

<p>
  <img src="docs/img/portrait-map.jpg" alt="The map on a portrait screen" width="30%">
  <img src="docs/img/portrait-flyover.jpg" alt="The flyover board on a portrait screen" width="30%">
</p>

*On a portrait screen. It switches by itself when the tablet or phone is turned.*

Distances and heights follow Home Assistant's unit system (miles and feet, or kilometres and metres). The card loads
the page through Home Assistant, so it works anywhere your dashboard works (https, Nabu Casa, a VPN).

### Flip a wall tablet to the board

This is what it was built for. Our wall tablet normally shows the house: lights, doors, the weather. When you hear a
plane low overhead, by the time you look up at the tablet it has turned into the split-flap board: the Alaska flight
from Seattle, 3,200 ft, look northwest. When the plane has gone, the tablet goes back to the house on its own, and a
tap sends it back sooner. Nobody has to open anything, and the board only takes over for aircraft you could actually
see: at ours, near Portland's airport, about one every ten minutes in the day; fewer away from busy airports.

You need a tablet whose page Home Assistant can change: Kiosk Satellite (an
Android kiosk app that shows up in Home Assistant as a device), [Fully Kiosk Browser](https://www.fully-kiosk.com),
or any browser with [browser_mod](https://github.com/thomasloven/hass-browser_mod).

1. Make a dashboard view for the board: a **Panel** view with the card in it. Add `kiosk: true` to the card (Kiosk
   Satellite turns it on by itself), so that a tap on the board sends the tablet back.
2. Import the blueprint, then create an automation from it (Settings → Automations → Blueprints → **Flightwall —
   show flyovers on a wall tablet**):

   [![Open your Home Assistant instance and show the blueprint import dialog.](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fmthole%2Fflightwall%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fflightwall%2Fflyover_tablet.yaml)

3. In **Show the flight page**, add the action that opens that view on the tablet; in **Go back**, the one that opens
   your usual view. With Kiosk Satellite, select the view on its dashboard-view entity; with Fully Kiosk, use
   `fully_kiosk.load_url` with the view's URL; with browser_mod, use `browser_mod.navigate` with the tablet's
   `browser_id` and the view's `path` (without a `browser_id` it moves every browser). If your kiosk app can wake the
   screen, add that to **Show the flight page** too.

It only flips between the hours you set (07:00 to 22:00 by default), and runs in restart mode so that "back" always
has the last word. If Flightwall is reloaded mid-flyover, or its sensor becomes unavailable, the tablet goes back too.
A tap on any kiosk tablet sends back every tablet the automation controls.

### Entities and events

| | |
|---|---|
| `binary_sensor.flightwall_flyover` | On while an aircraft is overhead. Attributes: `flight`, `airline`, `aircraft`, `registration`, `origin`, `origin_city`, `destination`, `destination_city`, `altitude_ft`, `distance_mi`, `look` (which way), `elevation_deg` (how high), `latitude`, `longitude`, `reason`, `callsign`. |
| `sensor.flightwall_aircraft_nearby` | How many aircraft are in range. Its `flights` attribute lists them in the same format as the [Flightradar24 integration](https://github.com/AlexandrErohin/home-assistant-flightradar24), so cards written for that, such as [Airspace 3D Card](https://github.com/Eastyuk/airspace-3d-card), can show Flightwall's aircraft: set the card's `entity` to this sensor. The list is kept out of the recorder. |
| event `flightwall_flyover_start` | A flyover begins: `id`, `flight`, `callsign`, `type`, `route`, `alt`, `dist_nm`, `look`, `reason`. If one follows straight on from another, there's a new start without an end in between. |
| event `flightwall_flyover_end` | It's over: `id`, `flight` (the callsign) and `why`. Also sent when Flightwall starts, with `id` null, so nothing is left waiting on a flyover from before. |
| event `flightwall_dismiss` | Someone tapped the page on a kiosk tablet. |

## Time-lapse

Every pass is kept, and each night at about 03:20 Flightwall turns the last 30 days into a time-lapse of your sky.
After a week or two you can see the shape of it: the approach and departure corridors, which way the airport is
landing, the training circuits round the small fields, the helicopter routes, and the morning and evening rushes.

![Long exposure coloured by runway direction: 19 days at once](docs/img/timelapse-runways.jpg)

*Long exposure, coloured by which way PDX was landing: two different skies over the same city.*

- **Replay:** every flight on the map minute by minute, at 5 minutes to 4 hours a second, with the runway direction in
  use at the main airport (the area's biggest with a long runway) and, in the US, its wind and cloud.
- **Typical day:** all the days laid over one another on a 24-hour clock, so you see what a normal 2 pm looks like
  (the clip at the top of this page).
- **Long exposure:** everything at once.

Colour it by activity (landing at or taking off from each nearby airport, local flying, passing through), runway
direction, aircraft type or altitude; click a legend entry to hide it; zoom closer in; open the numbers by day for
airport-specific counts. The activity is inferred from the closest airport within four nautical miles of a track's
low-altitude endpoint (below 2,500 ft), not a confirmed flight plan; airliners that close to the main airport count as
its own, even with a smaller field closer by. If both endpoints match, an arrival takes precedence, so a pass is
counted only once; one that stays low and ends at the field it began at (a training circuit) is local flying. The
Featured airports control defaults to the primary airport and up to two others with a real share (2%) of the recorded
airliner-size traffic. Choose individual airports or reset to automatic; all other arrivals and departures are
grouped, not discarded. The Home Assistant history card saves the choice per signed-in user, while a standalone
history page keeps the choice for that view only. Runway direction and weather still refer to the main airport.
Existing recordings are reclassified on the next nightly rebuild without needing to collect new data.

To open it, add a view with the card in time-lapse mode (a **Panel** view fills the screen):

```yaml
type: custom:flightwall-card
page: history
```

The first version appears within about 15 minutes of the first flights being recorded; after that it's rebuilt each
night, so today's flights show up tomorrow. To put a copy on the web, see `make-share.py` under [Tools](#tools).

*Pictures: a shared copy of real recordings, centred on a public stand-in for home (St. Vincent hospital,
Portland), which is what `make-share.py --center … --marker` makes.*

## How it learns where aircraft go

Aircraft don't fly straight on. Arrivals are turned onto the runway, departures turn on course, and trainers fly
circuits, but around any one home they follow the same few corridors over and over. So Flightwall predicts from what
earlier aircraft did, not from a model of flying:

1. **It records every pass** within 22 nautical miles, point by point (`tracks-YYYY-MM.jsonl` in its data folder),
   and keeps the last 30 days in memory. Passes from the runway direction the main airport uses least are kept for up
   to six months, so a once-a-month wind change still has history to draw on.
2. **For the featured aircraft, it finds passes that went through the same spot** (within 1 nautical mile), on the
   same heading (within 25°) and at the same height (within 3,500 ft), and scores them on how well they match what
   this aircraft is doing: its speed above all (an arrival slowing down and a departure speeding up share the same
   sky), then whether its destination lies the same way, how closely position, heading and height match, how it is
   turning and climbing, where it was one and three minutes ago, and whether the same flight number flew here before
   (scheduled flights repeat daily).
3. **It draws a path somebody really flew:** the most typical of the five best matches, not an average that no
   aircraft flew. That path's next five minutes are moved sideways onto the aircraft and stretched to its speed.

On a new install there is nothing to match, so the line is a fainter straight guess along the present heading. Real
paths start to appear within a day, and they keep improving for weeks. On a week of Portland passes it was still
getting better when the week ran out. Measured against the paths aircraft then really flew, this matching put the
line 17% closer than a simpler nearest-match version, 37% closer for climbing departures, and found a path 99% of the
time instead of 86%. `tools/paths-backtest.py` scores it on your own recordings. All of this happens on your own
machine: the recordings never leave it.

## Data sources

| What | From | Cost |
|---|---|---|
| Aircraft positions, every 4 to 8 s | [adsb.fi](https://adsb.fi) open data, falling back to [adsb.lol](https://adsb.lol) when it's down | Free, no account. Personal, non-commercial use. |
| Aircraft positions, every 2 s (optional) | [Your own receiver](#your-own-receiver) | Free |
| Registration and type, where a receiver doesn't send them | [adsbdb](https://www.adsbdb.com), once per aircraft; US registrations are worked out from the hex code | Free |
| Routes and airline names | [VRS standing data](https://github.com/vradarserver/standing-data) (CC0) and [adsbdb](https://www.adsbdb.com) | Free |
| Confirmed routes on the flyover board (optional) | [FlightAware AeroAPI](https://www.flightaware.com/aeroapi/portal/) | $0.005 a lookup; the Personal tier includes $5 a month |
| Map, towns, airports | [OpenStreetMap](https://www.openstreetmap.org/copyright) via Overpass, once | Free (ODbL; the page shows the credit) |
| Weather on the time-lapse | Iowa State University's ASOS archive, for the main airport (US airports) | Free |

### Routes

Without a key, routes come from the free databases and are shown only when they fit the aircraft's position, height
and track. Otherwise the board shows the flight number alone. With a FlightAware key, Flightwall asks FlightAware
only about aircraft about to fly over: airliners and jets, about 50 s ahead, between 07:00 and 22:00. It remembers
each answer for a week, so tomorrow's flight with the same number usually needs no new lookup. It stops at 30
lookups a day and 900 a month, which stays inside the free $5; the limits are `aeroapi.*` in
[docs/configuration.md](docs/configuration.md). Add or change the key under Settings → Devices & services →
Flightwall → Configure (in Docker, `FW_AEROAPI_KEY` in `.env`).

### Your own receiver

If you run an ADS-B receiver, Flightwall can read it instead of adsb.fi. Give its address under Settings → Devices &
services → Flightwall → Configure (in Docker, `FW_RECEIVER_URL` in `.env`): the address of its map, such as
`http://<host>/tar1090/` for readsb or `http://<host>:8080/` for PiAware, or of its `data/aircraft.json`. Flightwall
then reads it every 2 seconds. If it stops answering, adsb.fi stands in, and the receiver is tried again every minute.

PiAware (dump1090-fa) doesn't send each aircraft's registration and type, and readsb sends them only with its aircraft
database on. Flightwall works out US registrations from the aircraft's hex code and looks up the type at adsbdb, once
per aircraft. It has been tested with sample files from both, not yet with a live receiver: if yours doesn't work,
please open an issue.

## Privacy

- The aircraft feeds and OpenStreetMap are only ever asked about **your home rounded to 0.1°**, a point a few miles
  away. Distances are worked out on your own machine. With your own receiver, positions stay on your network; route
  and aircraft lookups still name the flights they ask about.
- The card's page requires a short-lived session issued through Home Assistant's authenticated API. The session is
  carried by an HttpOnly cookie (Secure over HTTPS), not an address that can leak in logs or copied links. Sessions
  expire after 10 minutes, with signed-in cards renewing them every 2 minutes without restarting playback. Logging
  out/revoking the originating HA login invalidates its sessions; reloading the integration or choosing **Revoke page
  sessions** in Configure also invalidates them. Old secret page links no longer work. After upgrading, a dashboard
  that was left open reloads itself once, within 5 minutes, to get the new card. Previously downloaded flight data and
  pictures of your map may still reveal your location, so don't share those.
- Everything it records stays in your config folder, under `flightwall/`, and is in your Home Assistant backups.
  It's about 3 MB a day; logs more than seven months old are deleted each night, so it levels off at around 700 MB
  (`keep_months` in [docs/configuration.md](docs/configuration.md); `0` keeps everything).
- Without Home Assistant, the page has no login: anyone who can reach the port sees it, so keep it on your home
  network.

## Settings

Nothing needs setting. To change something, create `flightwall/config.json` in your Home Assistant config folder
(with the File editor or Studio Code Server add-on, or over Samba), with just the keys you want to change. It is
re-read within seconds, with no restart. All the keys are in [docs/configuration.md](docs/configuration.md). For
example:

```json
{
  "map_nm": 15,
  "flyover": { "lead_s": 40 },
  "landmarks": [{ "name": "Mt Hood", "lat": 45.3736, "lon": -121.696 }]
}
```

To redraw the map (for new roads, say), delete `flightwall/area.json` and reload the integration (Settings → Devices &
services → Flightwall → ⋮ → Reload). Moving house is different: the recorded tracks are measured from the old home,
so rename the old `flightwall/` folder and restart Home Assistant.

## Without Home Assistant

The same code runs on its own in Docker and serves the page on port 8099:

```bash
git clone https://github.com/mthole/flightwall && cd flightwall
cp .env.example .env
mkdir -p data               # before the first start, or Docker makes it owned by root
```

Edit `.env` before starting: your home's latitude and longitude in decimal degrees, your time zone in the POSIX form
the file shows (the image has no time-zone database, so `Europe/London` doesn't work), and `FW_UID`/`FW_GID` if
`data/` isn't owned by user 1000 (`id -u` tells you yours). Then:

```bash
docker compose up -d
```

Open `http://<that machine>:8099`; `/healthz` says whether it can record. There's no login, so keep it on your home
network. Settings go in `data/config.json`; set `home_elev_ft` there, since there's no Home Assistant to supply it,
and `"units": "metric"` if you want it. The card's options are address parameters here: `?quiet=dome`,
`?tier=scope`, `?zoom=15`, and `?kiosk=1` on a wall tablet.

To drive a tablet, set `FW_WEBHOOK_URL` in `.env`: flyovers are POSTed to it with `-start`, `-end` or `-beat` (a
heartbeat every 5 minutes) added to the end, and with `?kiosk=1` a tap sends `-home`. Home Assistant webhook
triggers work there, one per suffix. `?demo=flyover` (also `scope`, `quiet`, `flyover-noroute`, `flyover-airline`,
`offline`) shows canned aircraft, still drawn on your own map.

## Tools

`tools/` (in this repository, not installed with the integration) holds what's used to tune it on recorded data.
They need Python 3, a copy of the data folder (`<config>/flightwall`, or `data/` in Docker), and your home's
coordinates:

```bash
export FW_HOME_LAT=… FW_HOME_LON=…
python3 tools/analyze.py DATA                       # pass statistics, for the flyover thresholds
python3 tools/paths-backtest.py DATA eval           # how good the path prediction is (also: fit, steady)
python3 tools/make-share.py DATA OUT --center LAT,LON --where "Pioneer Square" --marker
```

`make-share.py` makes a static copy of the time-lapse to put on the web, centred on a public place you choose
(`--marker` draws the home marker there), so it doesn't show where you live. It must be within about 13 miles of home,
and the radius it picks gives away roughly how far. Don't publish copies centred on two different places: together they
narrow down where home is. A copy centred on your house needs `--show-home`, and shows where you live to anyone with
the link.

## Similar projects

- [Flightradar24 integration](https://github.com/AlexandrErohin/home-assistant-flightradar24): sensors for the flights near you, from Flightradar24, for automations and dashboards.
- [Airspace 3D Card](https://github.com/Eastyuk/airspace-3d-card): those flights in a 3D view of your sky. It also works with Flightwall's `sensor.flightwall_aircraft_nearby`.
- [tar1090](https://github.com/wiedehopf/tar1090): the usual live map if you run your own ADS-B receiver. Flightwall can [read the same receiver](#your-own-receiver).

## Licence

MIT. The typeface is [Barlow Condensed](https://github.com/jpt/barlow) under the SIL Open Font License
(`custom_components/flightwall/www/OFL.txt`).
