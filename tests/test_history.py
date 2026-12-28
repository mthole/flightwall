"""Offline tests for the history packer, using synthetic tracks (no Home Assistant or network)."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HISTORY = Path(__file__).resolve().parents[1] / 'custom_components' / 'flightwall' / 'history.py'

# Synthetic airports 3 nm apart, with overlapping 4 nm catchments.
MAIN = {'id': 'AAA', 'lat': 0, 'lon': 0, 'runway_deg': 90}
OTHER = {'id': 'BBB', 'lat': 0, 'lon': 0.05}
FAR = (10, 8, 6000)
LOW_FAR = (10, 8, 1000)
AT_MAIN = (0, 0, 1000)
AT_OTHER = (3, 0, 1000)


def track(cs, first, last, heading=90):
    points = [[i * 10, *(a + (b - a) * i / 7 for a, b in zip(first, last)), heading] for i in range(8)]
    return {'cs': cs, 'pts': points, 'dest': 'CCC'}


class HistoryTest(unittest.TestCase):
    def pack(self, airports, tracks, *args, kinds=None):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            (directory / 'config.json').write_text(json.dumps({'airports': airports}))
            now = int(time.time())
            for i, tr in enumerate(tracks):
                tr['t0'] = now - 1200 + i * 80
            for tr in tracks:      # the pass log is where a track's kind comes from
                name = time.strftime('passes-%Y-%m.jsonl', time.gmtime(tr['t0']))
                with (directory / name).open('a') as f:
                    f.write(json.dumps({'t': tr['t0'] + 70, 'cs': tr['cs'], 'type': '', 'kind': (kinds or {}).get(tr['cs'], '')}) + '\n')
            # Keep all records in the month corresponding to the track timestamps.
            for tr in tracks:
                name = time.strftime('tracks-%Y-%m.jsonl', time.gmtime(tr['t0']))
                with (directory / name).open('a') as f:
                    f.write(json.dumps(tr) + '\n')
            subprocess.run([sys.executable, str(HISTORY), d, d, '--config', str(directory / 'config.json'), '--no-weather', *args],
                           env={**os.environ, 'FW_HOME_LAT': '0', 'FW_HOME_LON': '0'},
                           check=True, capture_output=True, text=True)
            meta = json.loads((directory / 'history-data.json').read_text())
            buf = (directory / 'history-data.bin').read_bytes()
            n = struct.unpack_from('<I', buf)[0]
            self.assertEqual(len(buf), 4 + n * 8)
            self.assertEqual(n, sum(r[2] for r in meta['tracks']))
            return meta

    def roles(self, meta):
        return {r[6]: (r[4], r[9]) for r in meta['tracks']}

    def test_two_airports_and_overlapping_catchments(self):
        meta = self.pack([MAIN, OTHER], [
            track('main-in', FAR, AT_MAIN),
            track('main-out', AT_MAIN, FAR),
            track('other-in', FAR, (2.9, 0, 1000), 270),
            track('other-out', AT_OTHER, FAR, 270),
            track('local', LOW_FAR, (11, 8, 3000)),
            track('through', FAR, (3, 0, 6000)),
            track('both', AT_MAIN, AT_OTHER, 270),
            track('threshold', FAR, (3, 0, 2500)),
        ])
        self.assertEqual(self.roles(meta), {
            'main-in': (0, 'AAA'), 'main-out': (1, 'AAA'),
            'other-in': (0, 'BBB'), 'other-out': (1, 'BBB'),
            'local': (2, None), 'through': (3, None),
            'both': (0, 'BBB'), 'threshold': (3, None),
        })
        self.assertEqual(meta['main_airport'], 'AAA')
        self.assertEqual(meta['runway_deg'], 90)
        # Secondary traffic going the opposite direction must not change the main airport flow.
        self.assertTrue(meta['flow'])
        self.assertTrue(all(change[1] == 1 for change in meta['flow']))

    def test_secondary_tracks_do_not_change_primary_runway_flow(self):
        meta = self.pack([MAIN, OTHER], [track('main-in', FAR, AT_MAIN)] +
                         [track('other-%d' % i, FAR, AT_OTHER, 270) for i in range(8)])
        self.assertEqual([c[1] for c in meta['flow']], [1])

    def test_airliners_near_the_main_airport_are_its_own(self):
        # Both end 2.9 nm along the line to the small field, so nearer to it than to the main airport.
        near_other = (2.9, 0, 1000)
        meta = self.pack([MAIN, OTHER], [
            track('jet-in', FAR, near_other), track('jet-out', near_other, FAR), track('cub-in', FAR, near_other),
            track('jet-far', FAR, (6, 0, 1000)),
        ], kinds={'jet-in': 'large', 'jet-out': 'large', 'jet-far': 'large', 'cub-in': 'light'})
        self.assertEqual(self.roles(meta), {
            'jet-in': (0, 'AAA'), 'jet-out': (1, 'AAA'), 'cub-in': (0, 'BBB'),
            'jet-far': (0, 'BBB'),      # beyond the main airport's 4 nm: the nearest field after all
        })

    def test_circuits_at_one_field_are_local_flying(self):
        meta = self.pack([MAIN, OTHER], [
            track('circuit', AT_OTHER, (3.5, 0, 900)),
            track('hop', AT_MAIN, AT_OTHER),
        ])
        self.assertEqual(self.roles(meta), {'circuit': (2, None), 'hop': (0, 'BBB')})

    def test_share_copy_does_not_name_airports_outside_its_circle(self):
        # Shared circle: 10 nm around a point 5 nm west of home. BBB (10 nm east of home) is outside it.
        away = {'id': 'BBB', 'lat': 0, 'lon': 10 / 60}
        low, high = (10, 0, 1000), (-10, 0, 6000)
        meta = self.pack([MAIN, away], [track('in', low, high), track('main', (-10, 0, 6000), AT_MAIN)],
                         '--center=0,%f' % (-5 / 60), '--radius', '10')
        self.assertEqual([a['id'] for a in meta['airports']], ['AAA'])
        self.assertNotIn('BBB', json.dumps(meta))
        self.assertEqual({(r[4], r[9]) for r in meta['tracks']}, {(1, None), (0, 'AAA')})

    def test_single_airport(self):
        meta = self.pack([MAIN], [track('in', FAR, AT_MAIN), track('out', AT_MAIN, FAR)])
        self.assertEqual(self.roles(meta), {'in': (0, 'AAA'), 'out': (1, 'AAA')})

    def test_airports_without_runway_heading(self):
        meta = self.pack([OTHER], [track('in', FAR, AT_OTHER), track('out', AT_OTHER, FAR)])
        self.assertEqual(self.roles(meta), {'in': (0, 'BBB'), 'out': (1, 'BBB')})
        self.assertIsNone(meta['main_airport'])
        self.assertEqual(meta['flow'], [])

    def test_no_airports(self):
        meta = self.pack([], [track('local', AT_MAIN, LOW_FAR), track('through', FAR, AT_MAIN)])
        self.assertEqual(self.roles(meta), {'local': (2, None), 'through': (3, None)})
        self.assertEqual(meta['flow'], [])


if __name__ == '__main__':
    unittest.main()
