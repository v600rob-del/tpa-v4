"""rail 1.10.0 (Rob 10 Dec 2026 11:17 "Train movement sporadic and floaty between points, one at a time ish"; 11:30 "yes, it
currently would turn viewers away"): the new movement (movement.py), in preview files only.

What it must always do: never stop for want of instructions, never run backwards, never jump when a late report only says it is
a little out, speed up and slow down like a train, wait for its booked stops - and leave today's files exactly as they are."""
import importlib.util
import json
import math
import os
import re
import tempfile
import time
import unittest
from pathlib import Path

V4 = Path(__file__).resolve().parents[2]


def load(name, path, env=None):
    old = dict(os.environ)
    os.environ.update(env or {})
    try:
        spec = importlib.util.spec_from_file_location(name + str(time.monotonic_ns()), path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    finally:
        os.environ.clear()
        os.environ.update(old)


M = load('movement', V4 / 'engines/rail/movement.py')
LAT = 51.55
KX, KY = M.flat(LAT)


def east(m, north=0.0):
    return -0.1 + m / KX, LAT + north / KY


def line_plan(t0, legs, waits=(), open_=False, frm=0.0):
    """A straight line east; legs = (from m, to m, start s, end s, starts, stops), times after t0."""
    end = max(leg[1] for leg in legs)
    p = M.Plan(M.Line([east(frm), east(end)]), t0)
    p.legs = [M.Leg(a - frm, b - frm, t0 + s, t0 + e, x, y, e - s) for a, b, s, e, x, y in legs]
    p.waits = [(s - frm, t0 + t) for s, t in waits]
    p.open = open_
    return p


def at(track, t):
    if t <= track[0][0]:
        return track[0][1:]
    for a, b in zip(track, track[1:]):
        if a[0] <= t <= b[0]:
            f = (t - a[0]) / ((b[0] - a[0]) or 1)
            return a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f
    return track[-1][1:]


def metres(p):
    return (p[0] + 0.1) * KX


class Driver(unittest.TestCase):
    T = 1_000_000.0

    def run_it(self, plans, secs, every=10, read=6):
        """plans(now) -> (signature, plan) each round; a page that reads `read` seconds after every round. Metres each second."""
        mover, seen, page = M.Mover(), [], None
        latest = None
        for s in range(secs):
            now = self.T + s
            if s % every == 0:
                sig, make = plans(s)
                latest = mover.track('x', sig, make, now)
            if s % every == read or page is None:
                page = latest
            seen.append(metres(at(page, now)))
        return seen, mover

    def check_like_a_train(self, seen, top, accel=1.3):
        v = [b - a for a, b in zip(seen, seen[1:])]
        self.assertGreaterEqual(min(v), -0.8, 'ran backwards')                 # (0.8 m: points are sent to the metre)
        self.assertLessEqual(max(v), top)
        self.assertLessEqual(max(abs(b - a) for a, b in zip(v, v[3:])), 3 * accel + 1.5, 'jumped or lurched')

    def test_carries_on_through_points_without_stopping(self):
        # four stretches, one after another: the old way stood at each end waiting for the next
        legs = [(0, 900, 0, 60, True, False), (900, 1800, 60, 120, False, False), (1800, 2700, 120, 180, False, False),
                (2700, 3600, 180, 260, False, True)]
        seen, mover = self.run_it(lambda s: ('same', lambda: line_plan(self.T, legs)), 300)
        self.check_like_a_train(seen, 25)
        moving = [b - a for a, b in zip(seen, seen[1:])][20:230]
        self.assertGreater(min(moving), 5.0, 'stood between points')
        self.assertAlmostEqual(seen[-1], 3600, delta=4)
        self.assertEqual(mover.counts['jumps'], 0)

    def test_steady_in_the_middle(self):
        seen, _ = self.run_it(lambda s: ('same', lambda: line_plan(self.T, [(0, 3000, 0, 200, True, True)])), 220)
        v = [b - a for a, b in zip(seen, seen[1:])][45:150]
        self.assertLess(max(v) - min(v), 2.0, 'floats instead of holding its speed')

    def test_waits_at_a_booked_stop(self):
        legs = [(0, 1000, 0, 90, True, True), (1000, 2200, 140, 240, True, True)]
        seen, _ = self.run_it(lambda s: ('same', lambda: line_plan(self.T, legs, [(1000, 140)])), 260)
        self.check_like_a_train(seen, 25)
        self.assertGreater(sum(abs(x - 1000) < 4 for x in seen), 30)
        self.assertLess(seen[138], 1004)                                       # never off before its time
        self.assertAlmostEqual(seen[-1], 2200, delta=4)

    def test_a_late_report_is_worked_off_not_jumped(self):
        # the timetable set it off at 0; after 60 s we hear that it really left 45 s later (then: 45 s sooner)
        for real in (45, -45):
            def plans(s):
                if s < 60:
                    return 'booked', lambda: line_plan(self.T, [(0, 4000, 0, 280, True, True)])
                return 'heard', lambda: line_plan(self.T + real, [(0, 4000, 0, 280, True, True)])
            seen, mover = self.run_it(plans, 400)
            self.check_like_a_train(seen, 30)
            self.assertEqual(mover.counts['jumps'], 0)
            right = metres(east(line_plan(self.T + real, [(0, 4000, 0, 280, True, True)]).where(self.T + 225)))
            self.assertAlmostEqual(seen[225], right, delta=170)                # back in step
            self.assertAlmostEqual(seen[-1], 4000, delta=4)

    def test_reported_further_on_goes_there_along_its_line(self):
        # drawn well short of a place it has already reported passing
        def plans(s):
            if s < 50:
                return 'a', lambda: line_plan(self.T, [(0, 1500, 0, 150, True, False), (1500, 4000, 150, 330, False, True)])
            return 'b', lambda: line_plan(self.T + 45, [(1500, 4000, 0, 180, False, True)], frm=1500)
        seen, mover = self.run_it(plans, 420)
        self.check_like_a_train(seen, 30)
        self.assertEqual(mover.counts['jumps'], 0)
        self.assertAlmostEqual(seen[-1], 4000, delta=4)

    def test_somewhere_else_entirely_fades_once(self):
        def plans(s):
            if s < 50:
                return 'a', lambda: line_plan(self.T, [(0, 4000, 0, 280, True, True)])
            return 'b', lambda: line_plan(self.T, [(30000, 34000, 0, 280, True, True)], frm=30000)
        seen, mover = self.run_it(plans, 200)
        self.assertEqual(mover.counts['jumps'], 1)
        self.assertEqual(sum(abs(b - a) > 100 for a, b in zip(seen, seen[1:])), 1)
        # both sides of it are at the same moment, which the map page draws as a fade (timedJump: 0.2 s or less)
        track = mover.shown['x'].steps
        self.assertTrue(any(b[0] - a[0] <= 0.2 and abs(b[3] - a[3]) * KX > 1000 for a, b in zip(track, track[1:])) or seen[-1] > 30000)

    def test_a_new_track_agrees_with_the_last_for_the_lead_time(self):
        mover = M.Mover()
        a = mover.track('x', 'a', lambda: line_plan(self.T, [(0, 4000, 0, 280, True, True)]), self.T + 100)
        b = mover.track('x', 'b', lambda: line_plan(self.T + 40, [(0, 4000, 0, 280, True, True)]), self.T + 110)
        for s in range(110, 110 + int(M.LEAD)):
            self.assertAlmostEqual(metres(at(a, self.T + s)), metres(at(b, self.T + s)), delta=3.0)
        self.assertLessEqual(len(b), 200)                                      # the map page's limit

    def test_unchanged_is_not_worked_out_again(self):
        mover, made = M.Mover(), []

        def make():
            made.append(1)
            return line_plan(self.T, [(0, 9000, 0, 700, True, True)])
        for s in range(0, 60, 10):
            mover.track('x', 'same', make, self.T + s)
        self.assertEqual(len(made), 1)

    def test_short_doubling_back_is_cut_but_a_real_turn_is_kept(self):
        spur = M.Line([east(0), east(1000), east(1060, 6)])
        spur.join([east(1060, 6), east(1000), east(2000)])
        self.assertLess(spur.length, 2030)
        turn = M.Line([east(0), east(3000)])
        turn.join([east(3000), east(0)])
        self.assertAlmostEqual(turn.length, 6000, delta=5)
        stay = M.Line([east(0), east(3000)])
        self.assertIsNone(stay.join([east(3000), east(0)], may_turn=False))
        self.assertAlmostEqual(stay.length, 3000, delta=1)


class Published(unittest.TestCase):
    """The whole engine, on the real track between Dalston Junction and Highbury & Islington."""

    def engine(self, on):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rail = load('rail', V4 / 'engines/rail/rail_engine.py', {'TPA_RAIL_DATA_DIR': tmp.name, 'TPA_RAIL_TILES_DIR': tmp.name + '/tiles',
                                                                 'TPA_RAIL_MOVEMENT': '1' if on else '0'})
        points = rail.load_timing_points()
        calls = ['52078', '52074', '52049', '52051']                           # Haggerston, Dalston Jn, Canonbury, Highbury
        rail.STATE['stations'] = {k: points[k] for k in calls}
        rail.STATE['points'] = points
        rail.STATE['tiplocs'] = {'T' + k: k for k in calls}
        day = rail.uk_today()
        secs = int(self.now - rail.uk_midnight(day))
        stops = ';'.join(f'T{k},{secs + a},{secs + d}' for k, a, d in zip(calls, (-30, 90, 240, 390), (0, 120, 270, 390)))
        rail.BOOKED[day] = {'U00001': ['EMU', '378'], '#stops': {'U00001': stops}, '#headOf': {'U00001': '9B21|LO'}, '#uidOf': {}}
        rail.ACTIVATED['309B21XX10'] = ('U00001', day)
        rail.handle_message({'header': {'msg_type': '0003'}, 'body': {
            'train_id': '309B21XX10', 'loc_stanox': '52078', 'actual_timestamp': str(int(self.now * 1000)), 'event_type': 'DEPARTURE',
            'variation_status': 'ON TIME', 'timetable_variation': '0', 'toc_id': '30', 'next_report_stanox': '52074',
            'next_report_run_time': '2'}}, self.now)
        spec = importlib.util.spec_from_file_location('router', V4 / 'engines/rail/track_router.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rail.ROUTER = mod.TrackRouter()
        rail.STATE['trackLoaded'] = True

        class Clock:
            def time(_):
                return self.clock

            def __getattr__(_, k):
                return getattr(time, k)
        rail.time = Clock()
        return rail, Path(tmp.name) / 'tiles' / 'rail'

    @staticmethod
    def rounds(rail, n=3):
        for _ in range(n):
            r = rail.publish_round()
            while rail.PENDING:
                key = rail.PENDING.pop()
                rail.PENDING_SET.discard(key)
                p = rail.ROUTER.route((key[1], key[0]), (key[3], key[2]))
                rail.ROUTES[key] = [[x, y] for x, y in p] if p else False
        return r

    def setUp(self):
        self.now = float(int(time.time()))
        self.clock = self.now + 5

    def read(self, root, name):
        out = {}
        for f in (root / name).glob('*.json'):
            for it in json.loads(f.read_text()):
                out[it['e']['id']] = it
        return out

    def test_whole_journey_ahead_in_the_preview_files(self):
        rail, root = self.engine(True)
        r = self.rounds(rail)
        self.assertEqual(r['newMovement']['errors'], 0, r)
        self.assertEqual(json.loads((root / 'meta.json').read_text())['ahead'], 1)
        e = self.read(root, 'a')['rail:309B21XX10']['e']
        m = e['motion']
        self.assertEqual((m['mode'], len(m['points'])), ('timed', len(m['times'])))
        self.assertGreater(m['times'][-1] - self.clock, 140)                    # past Dalston Junction, its first report place
        self.assertTrue(all(b >= a for a, b in zip(m['times'], m['times'][1:])))
        self.assertLess(abs(m['points'][0][0] - e['position']['lon']) + abs(m['points'][0][1] - e['position']['lat']), 0.05)
        # it calls at Dalston Junction: stands there some time between 1.5 and 2.3 minutes after leaving
        stood = [(b - a) for a, b, p, q in zip(m['times'], m['times'][1:], m['points'], m['points'][1:]) 
                 if math.hypot((p[0] - q[0]) * KX, (p[1] - q[1]) * KY) < 4]
        self.assertTrue(stood and max(stood) >= 10, m['times'])
        self.assertEqual({k: v for k, v in e.items() if k not in ('motion', 'position', 'observedAt')},
                         {k: v for k, v in self.read(root, 's')['rail:309B21XX10']['e'].items() if k not in ('motion', 'position', 'observedAt')})

    def test_todays_files_are_exactly_as_they_were(self):
        got = []
        for on in (True, False):
            rail, root = self.engine(on)
            self.rounds(rail)
            got.append({f'{d}/{f.name}': f.read_text() for d in 'sb' for f in (root / d).glob('*.json')})
            self.assertEqual((root / 'a').exists() and any((root / 'a').iterdir()), on)
        self.assertTrue(got[0])
        self.assertEqual(got[0], got[1])

    def test_a_fault_in_one_plan_draws_that_train_as_today(self):
        rail, root = self.engine(True)
        rail.movement_plan = lambda t, now: 1 / 0
        r = self.rounds(rail)
        self.assertGreater(r['newMovement']['errors'], 0)
        self.assertEqual(self.read(root, 'a')['rail:309B21XX10']['e'], self.read(root, 's')['rail:309B21XX10']['e'])


class Start(Published):
    """1.10.1: the live server had only 580 of 2,062 trains moving over a minute after a restart - plans made before the track
    map (or the timetable) had loaded were kept until each train's next report."""

    def test_ready_as_soon_as_the_track_map_is(self):
        rail, root = self.engine(True)
        rail.STATE['trackLoaded'] = False
        self.rounds(rail)
        self.assertNotIn('motion', self.read(root, 'a')['rail:309B21XX10']['e'])
        rail.STATE['trackLoaded'] = True
        self.rounds(rail, 3)
        self.assertEqual(self.read(root, 'a')['rail:309B21XX10']['e']['motion']['mode'], 'timed')

    def test_ready_as_soon_as_the_timetable_is(self):
        rail, root = self.engine(True)
        day = rail.uk_today()
        later = rail.BOOKED.pop(day)
        self.rounds(rail)
        short = self.read(root, 'a')['rail:309B21XX10']['e']['motion']['points'][-1]
        rail.BOOKED[day] = later
        self.rounds(rail, 3)
        self.assertEqual(len(rail.stops_of('U00001')), 4)
        far = self.read(root, 'a')['rail:309B21XX10']['e']['motion']['points'][-1]
        self.assertGreater(far[1] - short[1], 0.0005)                          # on past Dalston Junction

    def test_a_station_listed_twice(self):
        # 1.10.2 (Rob's copy-back 10 Dec 12:52: 17 errors, IndexError): two places on one spot, first in the line or later on
        for where in (0, 1):
            rail, root = self.engine(True)
            day = rail.uk_today()
            stops = rail.BOOKED[day]['#stops']['U00001'].split(';')
            code, a, d = stops[where].split(',')
            stops.insert(where + 1, f'{code}X,{int(d)},{int(d) + 60}')         # the same spot again, leaving a minute later
            rail.BOOKED[day]['#stops'] = {'U00001': ';'.join(stops)}
            rail.STATE['tiplocs'][code + 'X'] = rail.STATE['tiplocs'][code]
            if where == 0:
                t = rail.STATE['trains']['309B21XX10']
                t.update(event='ARRIVAL', run=0, nstanox='')
            r = self.rounds(rail, 4)
            self.assertEqual(r['newMovement']['errors'], 0, r)
            plan = rail.movement_plan(dict(rail.STATE['trains']['309B21XX10']), self.clock)
            leaves = plan.legs[0].t0 if where == 0 else max(w[1] for w in plan.waits[:2])
            self.assertAlmostEqual(leaves, self.now + (60 if where == 0 else 180), delta=1)

    def test_stops_stay_past_midnight_until_the_new_timetable_is_in(self):
        rail, _ = self.engine(True)
        day = rail.uk_today()
        self.assertEqual(len(rail.stops_of('U00001')), 4)
        rail.BOOKED[day] = {k: v for k, v in rail.BOOKED[day].items() if k != '#stops'}
        self.assertEqual(len(rail.stops_of('U00001')), 4)
        rail.BOOKED[day] = {'#stops': {'U00001': 'T52078,1,1;T52074,2,2'}}
        self.assertEqual(len(rail.stops_of('U00001')), 2)

    test_whole_journey_ahead_in_the_preview_files = test_todays_files_are_exactly_as_they_were = None
    test_a_fault_in_one_plan_draws_that_train_as_today = None


class Page(unittest.TestCase):
    def test_normal_for_everyone_with_a_way_back(self):
        js = (V4 / 'hq/assets/hq.js').read_text()
        self.assertIn("const RAIL_AHEAD=new URLSearchParams(location.search).get('trains')!=='1'", js)
        self.assertIn("dir=ahead?'a':small?'s':'b'", js)


if __name__ == '__main__':
    unittest.main()
