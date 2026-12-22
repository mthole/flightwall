"""Offline regression tests for untrusted ADS-B records and poll recovery."""
import copy
import importlib.util
import json
import math
import random
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

COMPONENT = Path(__file__).resolve().parents[1] / 'custom_components' / 'flightwall'


# Load the same stdlib collector used by both Home Assistant and Docker, without HA.
# Isolate its globals from other tests and do not start its real network threads.
def load_engine():
    package = 'flightwall_poll_regression'
    spec = importlib.util.spec_from_file_location(package, COMPONENT / 'server.py',
                                                  submodule_search_locations=[str(COMPONENT)])
    engine = importlib.util.module_from_spec(spec)
    sys.modules[package] = engine
    spec.loader.exec_module(engine)
    return engine


engine = load_engine()


def aircraft(hx='ab1234', **fields):
    return {'hex': hx, 'lat': 0.1, 'lon': 0.1, 'alt_baro': 3500, 'gs': 250, 'track': 90,
            'seen_pos': 0, 'baro_rate': -500, 't': 'B738', 'category': 'A3',
            'dbFlags': 0, 'flight': 'TEST123 ', 'r': 'N123AB', 'desc': 'BOEING 737', 'ownOp': 'Test Airlines',
            **fields}


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = int(time.time())
        engine.configure((0, 0), self.tmp.name)
        engine.tracks.clear()
        engine.cooldown.clear()
        engine.routes.clear()
        engine.learned.clear()
        engine.airports.clear()
        engine.airlines.clear()
        engine.acinfo.clear()
        engine.acinfo_q.clear()
        engine.acinfo_hold.clear()
        engine.lookup_q.clear()
        engine.lookup_hold.clear()
        engine.fa.clear()
        engine.fa_q.clear()
        engine._paths['ready'] = False
        engine.flyover = None
        engine.snapshot = {'t': 0, 'ok': False, 'err': 'starting', 'ac': []}
        self.log = patch.object(engine, 'log')
        self.log.start()
        self.addCleanup(self.log.stop)
        self.errors = patch.object(engine, 'log_error')
        self.log_error = self.errors.start()
        self.addCleanup(self.errors.stop)

    def ingest(self, *records, now=None):
        engine.ingest({'ac': list(records)}, self.now if now is None else now)

    def describe(self, hx):
        described = engine.describe(engine.tracks[hx])
        json.dumps(described, allow_nan=False)  # the frontend must receive standard, finite JSON
        return described

    def test_original_regression_invalid_dbflags_does_not_poison_track(self):
        # Previously kind_of() raised after inserting a new incomplete dictionary, and expire()
        # then raised KeyError('last') indefinitely.
        self.ingest(aircraft(dbFlags='invalid'), aircraft('ab1235'))
        self.assertEqual(set(engine.tracks), {'ab1234', 'ab1235'})
        self.assertEqual(engine.tracks['ab1234']['last'], self.now)
        self.assertEqual(self.describe('ab1234')['kind'], 'large')
        self.ingest(aircraft('ab1236'), now=self.now + 3600)
        engine.expire(self.now + 3600)
        self.assertEqual(set(engine.tracks), {'ab1236'})
        self.assertEqual(len(self.pass_records()), 2)
        self.log_error.assert_not_called()

    def test_invalid_required_fields_do_not_create_tracks_or_modify_existing(self):
        self.ingest(aircraft())
        old = copy.deepcopy(engine.tracks['ab1234'])
        bad = [
            {'lat': float('nan')}, {'lat': True}, {'lat': 91}, {'lat': 10**100},
            {'lon': float('inf')}, {'lon': -181}, {'lon': '0.1'},
            {'alt_baro': float('nan')}, {'alt_baro': float('inf')},
            {'alt_baro': 10**100}, {'alt_baro': True}, {'alt_baro': -5001},
            {'alt_baro': 'ground', 'alt_geom': 3500},
            {'seen_pos': float('nan')}, {'seen_pos': float('inf')}, {'seen_pos': -1},
            {'seen_pos': True}, {'seen_pos': '1'}, {'seen_pos': 21},
        ]
        for fields in bad:
            with self.subTest(fields=fields):
                self.ingest(aircraft(**fields), aircraft('ab1235', **fields), now=self.now + 8)
                self.assertEqual(engine.tracks['ab1234'], old)
                self.assertNotIn('ab1235', engine.tracks)
        for hx in (None, [], {}, 123, 'not-hex', 'a' * 128):
            with self.subTest(hx=hx):
                self.ingest(aircraft(hx))
        self.ingest(None, 12, 'not a record', [], {})
        self.assertEqual(set(engine.tracks), {'ab1234'})
        self.log_error.assert_not_called()

    def test_bad_optional_values_are_missing_not_poisonous(self):
        self.ingest(aircraft(gs='fast', track=float('nan'), baro_rate=[], geom_rate=-250,
                             t=['B738'], category={}, dbFlags=1.25, flight=1,
                             r={}, desc='x' * 1000, ownOp=['owner']))
        t = engine.tracks['ab1234']
        self.assertIsNone(t['gs'])
        self.assertIsNone(t['trk'])
        self.assertEqual(t['vs'], -250)
        self.assertEqual((t['vx'], t['vy']), (0, 0))
        self.assertEqual([t[k] for k in ('cs', 'type', 'desc', 'op', 'cat')], [''] * 5)
        self.assertEqual(t['reg'], engine.n_number('ab1234'))
        self.assertEqual(t['kind'], 'other')
        self.describe('ab1234')
        # A subsequent good update is usable, and bad optional metadata cannot erase
        # existing type, owner or registration from the richer feed.
        self.ingest(aircraft(), now=self.now + 8)
        self.ingest(aircraft(t={}, r='x' * 100, desc=None, ownOp='\ninvalid',
                             gs=10**100, track=-2, baro_rate=float('inf'), geom_rate=True),
                    now=self.now + 16)
        t = engine.tracks['ab1234']
        self.assertEqual((t['type'], t['reg'], t['desc'], t['op']), ('B738', 'N123AB', 'BOEING 737', 'Test Airlines'))
        self.assertEqual((t['gs'], t['trk'], t['vs']), (None, None, None))
        self.describe('ab1234')
        self.log_error.assert_not_called()

    def test_receiver_metadata_enrichment_still_works(self):
        engine.acinfo['ab1234'] = {'t': self.now, 'a': {
            'r': 'N123AB', 't': 'B738', 'desc': ['malformed'], 'ownOp': 'Test Airlines'}}
        self.ingest(aircraft(t=None, r=None, desc=None, ownOp=None))
        t = engine.tracks['ab1234']
        self.assertEqual((t['reg'], t['type'], t['desc'], t['op'], t['kind']),
                         ('N123AB', 'B738', '', 'Test Airlines', 'large'))
        self.describe('ab1234')
        self.log_error.assert_not_called()

    def test_valid_feed_variants_still_work(self):
        self.ingest(aircraft('~ab1234', alt_baro=None, alt_geom=1200, seen_pos=None, gs=0, track=0,
                             baro_rate=None, geom_rate=0, dbFlags=1, flight='ABC123 '))
        t = engine.tracks['~ab1234']
        self.assertEqual((t['kind'], t['alt'], t['gs'], t['trk'], t['vs'], t['cs']),
                         ('military', 1200, 0, 0, 0, 'ABC123'))
        self.ingest(aircraft('ABCDEF', alt_baro=-100, track=360, seen_pos=20))
        self.assertEqual(engine.tracks['ABCDEF']['alt'], -100)
        self.assertEqual(engine.tracks['ABCDEF']['trk'], 360)
        self.describe('~ab1234')
        self.describe('ABCDEF')

    def test_mixed_json_field_mutations_do_not_break_snapshot_or_expiry(self):
        rng = random.Random(42)
        fields = tuple(aircraft())
        values = [None, True, False, [], {}, 1.5, -1, -10**100, 10**100, 'unexpected',
                  'x' * 1000, float('nan'), float('inf'), float('-inf')]
        for cycle in range(12):
            records = []
            for i in range(60):
                record = aircraft(f'{i + 1:06x}')
                for _ in range(rng.randint(1, 4)):
                    record[rng.choice(fields)] = rng.choice(values)
                records.append(record)
            self.ingest(*records, aircraft('ffffee'), now=self.now + cycle * 8)
            engine.expire(self.now + cycle * 8)
            self.assertIn('ffffee', engine.tracks)
            for hx in engine.tracks:
                self.describe(hx)
        engine.expire(self.now + 12 * 8 + 121)
        self.assertEqual(engine.tracks, {})
        self.log_error.assert_not_called()

    def test_unexpected_precommit_failure_does_not_mutate_shared_state(self):
        self.ingest(aircraft())
        initial = copy.deepcopy(engine.tracks['ab1234'])
        with patch.object(engine, 'kind_of', side_effect=ValueError('synthetic failure')):
            self.ingest(aircraft(gs=100), aircraft('ab1235'), now=self.now + 8)
        self.assertEqual(engine.tracks, {'ab1234': initial})
        self.assertEqual(self.log_error.call_count, 2)
        self.ingest(aircraft('ab1235'), now=self.now + 16)
        engine.expire(self.now + 16)
        self.assertEqual(set(engine.tracks), {'ab1234', 'ab1235'})

    def test_incomplete_track_is_discarded_and_can_be_recreated(self):
        engine.tracks.update({
            'ab1234': {'id': 'ab1234'},
            'ab1235': {'id': 'ab1235', 'last': self.now},
            'ab1236': None,
        })
        self.ingest(aircraft('ab1237'))
        engine.expire(self.now)
        self.assertEqual(set(engine.tracks), {'ab1237'})
        self.ingest(aircraft('ab1234'))
        self.assertEqual(set(engine.tracks), {'ab1234', 'ab1237'})
        self.describe('ab1234')

    def test_bad_pass_close_does_not_prevent_others_expiring(self):
        self.ingest(aircraft(), aircraft('ab1235'))
        engine.tracks['partial'] = {'id': 'partial'}
        with patch.object(engine, 'learn_track', side_effect=[ValueError('synthetic failure'), None]):
            engine.expire(self.now + 121)
        self.assertEqual(engine.tracks, {})
        self.assertEqual([row['hex'] for row in self.pass_records()], ['ab1235'])
        self.log_error.assert_called_once()

    def test_valid_track_history_and_pass_stats_still_recorded(self):
        for i in range(10):
            self.ingest(aircraft(lat=0.1 - i * 0.005), now=self.now + 8 * i)
        track = engine.tracks['ab1234']
        self.assertEqual(len(track['path']), 10)
        self.assertEqual(len(track['trail']), 10)
        expected_dist = math.hypot(0.055 * 60, 0.1 * 60)
        self.assertAlmostEqual(track['min_nm'], expected_dist, places=6)
        engine.expire(self.now + 72 + 121)
        self.assertEqual(len(self.pass_records()), 1)
        records = [json.loads(p.read_text()) for p in Path(self.tmp.name).glob('tracks-*.jsonl')]
        self.assertEqual(len(records), 1)
        self.assertEqual(len(records[0]['pts']), 10)
        self.assertEqual(records[0]['pts'][-1][0], 72)

    def pass_records(self):
        return [json.loads(line) for p in Path(self.tmp.name).glob('passes-*.jsonl')
                for line in p.read_text().splitlines()]

    def test_real_poll_loop_recovers_and_ends_flyover(self):
        # Poll 1 starts a flyover. Poll 2 contains the original corrupting field,
        # plus an invalid fix for the active aircraft and a healthy plane.
        # Poll 3 advances beyond expiry; the old flyover must end and fresh data must publish.
        samples = [
            {'ac': [aircraft(lat=0.001, lon=0.001)]},
            {'ac': [aircraft('ab1235', dbFlags='bad'), aircraft(lat=float('nan')), aircraft('ab1236')]},
            {'ac': [aircraft('ab1236', gs=180)]},
        ]
        moments = [self.now, self.now + 8, self.now + 130]
        snapshots = []
        events = []

        class Stop:
            i = 0

            def is_set(self):
                return self.i >= len(samples)

            def wait(self, _):
                snapshots.append(copy.deepcopy(engine.snapshot))
                self.i += 1

        stop = Stop()

        class InlineThread:
            def __init__(self, target, args, daemon):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with (patch.object(engine, 'STOP', stop),
              patch.object(engine, 'fetch', side_effect=lambda: (samples[stop.i], 'fixture')),
              patch.object(engine.time, 'time', side_effect=lambda: moments[min(stop.i, len(moments) - 1)]),
              patch.object(engine.threading, 'Thread', InlineThread),
              patch.object(engine, 'send_webhooks', side_effect=events.extend)):
            engine.poll_loop()
        self.assertEqual([s['t'] for s in snapshots], moments)
        self.assertTrue(all(s['ok'] for s in snapshots))
        self.assertIsNotNone(snapshots[0]['flyover'])
        self.assertEqual(snapshots[0]['flyover']['id'], 'ab1234')
        self.assertIsNone(snapshots[-1]['flyover'])
        self.assertEqual([p['event'] for p in events], ['start', 'end'])
        self.assertEqual([a['id'] for a in snapshots[-1]['ac']], ['ab1236'])
        json.dumps(snapshots, allow_nan=False)
        self.log_error.assert_not_called()


if __name__ == '__main__':
    unittest.main()
