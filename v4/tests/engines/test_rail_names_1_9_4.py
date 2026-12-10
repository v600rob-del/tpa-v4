"""rail 1.9.4 (Rob 10 Dec 2026 10:38 "yes please"): King's not King'S, Underground lines named, the operator said once."""
import importlib.util
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2] / 'engines/rail/rail_engine.py'
# the map page's own reading of the journey line (hq.js, summaryFacts)
PAGE = re.compile(r'^This is the (?:(.+) )?(\d\d:\d\d) service from (.+) to (.+)\.$')


class Names(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['TPA_RAIL_DATA_DIR'] = self.tmp.name
        try:
            spec = importlib.util.spec_from_file_location(f'rail_{time.monotonic_ns()}', ENGINE)
            self.rail = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.rail)
        finally:
            del os.environ['TPA_RAIL_DATA_DIR']

    def tearDown(self):
        self.tmp.cleanup()

    def test_place_names(self):
        for was, now in (("King'S Cross London", "King's Cross London"), ("Queen'S Park Junction", "Queen's Park Junction"),
                         ("St. Mary'S", "St. Mary's"), ("Bo'Ness", "Bo'Ness"), ("Shepherd\u2019S Bush", "Shepherd\u2019s Bush"),
                         ('South Junction', 'South Junction'), ('Hull', 'Hull'), ('', '')):
            self.assertEqual(self.rail.place_case(was), now)
        points = self.rail.load_timing_points()
        self.assertGreater(len(points), 1000)
        self.assertFalse([p[2] for p in points.values() if re.search(r"\w'S\b", p[2])])

    def test_names_saved_before_this_version(self):
        rail, now = self.rail, time.time()
        stations = {str(10000 + n): [53.0, -1.0, "King'S Cross London"] for n in range(60)}
        rail.REFERENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        rail.REFERENCE_FILE.write_text(json.dumps({'builtAt': now, 'stations': stations, 'tiplocs': {'KNGX': '10000'}}))
        rail.load_reference()
        self.assertEqual(rail.STATE['stations']['10000'], (53.0, -1.0, "King's Cross London"))
        rail.MEMORY_FILE.write_text(json.dumps({'trains': {'541A12MX10': {
            'lat': 51.5, 'lon': -0.1, 'station': "King'S Cross London", 'nname': "Queen'S Park Junction", 'nlat': 51.6, 'nlon': -0.1, 'run': 5,
            'when': now - 60, 'event': 'DEPARTURE', 'headcode': '1A12'}}}))
        self.assertEqual(rail.restore_memory(), 1)
        t = rail.STATE['trains']['541A12MX10']
        self.assertEqual((t['station'], t['nname']), ("King's Cross London", "Queen's Park Junction"))

    def box(self, toc, **more):
        rail, day = self.rail, self.rail.uk_today()
        rail.STATE['stations'] = {'10001': (51.53, -0.12, "King's Cross London"), '10002': (53.79, -1.55, 'Leeds')}
        rail.STATE['tiplocs'] = {'KNGX': '10001', 'LEEDS': '10002'}
        rail.BOOKED[day] = {'C12345': ['EMU', '800'], '#stops': {'C12345': 'KNGX,36000,36000;LEEDS,43200,43200'}}
        rail.STATE['trains']['T1'] = {'headcode': '1D07', 'uid': 'C12345', 'day': day, 'toc': toc, 'event': 'DEPARTURE', 'stanox': '10001',
                                      'station': "King's Cross London", 'when': time.time() - 60, 'variation': 'ON TIME', 'minutes': 0,
                                      'lon': -0.12, 'lat': 51.53, 'terminated': False, **more}
        out = rail.details('rail:T1')
        said = PAGE.match(out.get('summary') or '')
        return ([said.group(1)] if said and said.group(1) else []) + [r['value'] for r in out['rows'] if r['label'] == 'Operator']

    def test_operator_said_once(self):
        self.assertEqual(self.box('61'), ['LNER'])                       # in the journey line
        self.assertEqual(self.box('61', cancelled=True), ['LNER'])       # no journey line: the row stays
        self.assertEqual(self.box('61', uid='', headcode='5D07'), ['LNER'])

    def test_underground_lines(self):
        self.assertEqual([self.box(c) for c in ('90', '91', '93')], [['District line'], ['Bakerloo line'], ['District line']])
        self.assertEqual(self.box('66'), [])                             # "Unmapped" in the official list: never guessed
        self.assertEqual(self.rail.OPERATORS['92'], 'Network Rail')


if __name__ == '__main__':
    unittest.main()
