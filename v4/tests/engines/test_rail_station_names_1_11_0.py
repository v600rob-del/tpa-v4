"""rail 1.11.0 + HQ 4.135.0 (Rob 10 Dec 2026 13:01 "yes"): the station names people know, and carriages for everyone."""
import csv
import importlib.util
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path

V4 = Path(__file__).resolve().parents[2]


class Names(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ['TPA_RAIL_DATA_DIR'] = self.tmp.name
        try:
            spec = importlib.util.spec_from_file_location(f'rail{time.monotonic_ns()}', V4 / 'engines/rail/rail_engine.py')
            self.rail = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.rail)
        finally:
            del os.environ['TPA_RAIL_DATA_DIR']

    def test_the_ones_rob_was_shown(self):
        points = self.rail.load_timing_points()
        for stanox, name in (('87201', 'London Victoria'), ('87601', 'London Bridge'), ('87701', 'East Croydon'),
                             ('54311', "London King's Cross"), ('63201', 'St Albans City')):
            self.assertEqual(points[stanox][2], name)
        self.assertEqual(points['52054'][2], 'Canonbury West Jn')                  # a junction keeps the railway's name

    def test_every_name_is_fit_to_show(self):
        with open(V4 / 'engines/rail/data/station-names.csv', encoding='utf-8') as fh:
            rows = list(csv.DictReader(fh))
        self.assertGreater(len(rows), 2500)
        self.assertEqual(len({r['stanox'] for r in rows}), len(rows))
        for r in rows:
            self.assertRegex(r['stanox'], r'^\d{5}$')
            self.assertFalse(re.search(r"\bSig|Signal|Plat |Tps|L\.C\.|Sidings|\w'S\b| - (Cooper|George)", r['name']), r)
            self.assertLessEqual(len(r['name']), 40, r)                             # the journey list's limit

    def test_saved_lists_and_trains_get_them_too(self):
        rail, now = self.rail, time.time()
        stations = {str(10000 + n): [53.0, -1.0, 'Somewhere'] for n in range(60)} | {'87212': [51.503, -0.113, 'Waterloo Main']}
        rail.REFERENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        rail.REFERENCE_FILE.write_text(json.dumps({'builtAt': now, 'stations': stations, 'tiplocs': {'WATRLMN': '87212'}}))
        rail.load_reference()
        self.assertEqual(rail.STATE['stations']['87212'], (51.503, -0.113, 'London Waterloo'))
        self.assertEqual(rail.STATE['stations']['10000'][2], 'Somewhere')
        rail.MEMORY_FILE.write_text(json.dumps({'trains': {'841W23MX10': {
            'lat': 51.5, 'lon': -0.1, 'station': 'Waterloo Main', 'stanox': '87212', 'nstanox': '87219', 'nname': 'Clapham Junction Signal W149',
            'nlat': 51.46, 'nlon': -0.17, 'run': 7, 'when': now - 60, 'event': 'DEPARTURE', 'headcode': '1W23'}}}))
        self.assertEqual(rail.restore_memory(), 1)
        t = rail.STATE['trains']['841W23MX10']
        self.assertEqual((t['station'], t['nname']), ('London Waterloo', 'Clapham Junction'))

    def test_a_missing_list_changes_nothing(self):
        self.assertEqual(self.rail.load_names(Path(self.tmp.name) / 'nothing.csv'), {})


    def test_types_that_only_come_in_one_length(self):
        # 1.11.1 (Rob 13:08): London Overground and the Underground send no carriage details
        rail = self.rail
        day = rail.uk_today()
        rail.BOOKED[day] = {'A00001': ['EMU', '378'], 'A00002': ['EMU', '710'], 'A00003': ['EMU', '345'], 'A00004': ['EMU', '']}

        def train(uid, toc):
            t = {'headcode': '9B21', 'uid': uid, 'day': day, 'toc': toc, 'event': 'DEPARTURE', 'station': 'Canonbury', 'when': time.time() - 60,
                 'variation': 'ON TIME', 'minutes': 0, 'lon': -0.09, 'lat': 51.55, 'terminated': False}
            rail.STATE['trains']['T1'] = t
            cars = rail.train_entity('T1', t, time.time())[0].get('cars')
            return cars, [r['value'] for r in rail.details('rail:T1', True)['rows'] if r['label'] == 'Carriages']
        self.assertEqual(train('A00001', '30'), (5, ['5 (always, on this type of train)']))
        self.assertEqual(train('A00003', '33'), (9, ['9 (always, on this type of train)']))
        self.assertEqual(train('', '91')[0], 7)
        self.assertEqual(train('A00002', '30'), (None, []))                        # a 710 can be 4, 5 or 8: never guessed
        self.assertEqual(train('A00004', '30'), (None, []))
        # what the train company says always wins
        rail.CONSIST.brief = lambda *a: {'cars': 2, 'classes': ['378'], 'units': []}
        self.assertEqual(train('A00001', '30')[0], 2)


class Page(unittest.TestCase):
    js = (V4 / 'hq/assets/hq.js').read_text()

    def test_carriages_and_strip_for_everyone(self):
        self.assertIn("const UNITS_ON=!KIDS&&new URLSearchParams(location.search).get('units')!=='0';", self.js)
        self.assertIn('const STRIP_ON=UNITS_ON;', self.js)
        self.assertIn('{cars:e.cars}', self.js)

    def test_credits_fit_and_name_the_source(self):
        credits = json.loads((V4 / 'hq/data/site-config.json').read_text())['credits']
        self.assertLessEqual(len(credits), 20)                                      # the panel's limits (buildCredits)
        self.assertTrue(all(len(c['text']) <= 400 for c in credits))
        text = next(c['text'] for c in credits if c['layer'] == 'Train carriages')
        self.assertIn('Open Government Licence', text)


if __name__ == '__main__':
    unittest.main()
