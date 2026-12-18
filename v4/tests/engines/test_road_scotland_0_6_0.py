"""Road engine 0.6.0 (Rob 18 Dec 2026): Traffic Scotland inside the Road traffic layer, and Scottish camera signs.
Runs the real road engine against a pretend Traffic Scotland (ts_fake.py, shaped like the real answers)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ts_fake import FakeTS, ID, KEY  # noqa: E402

ENGINE = Path(__file__).resolve().parents[2] / 'engines' / 'road' / 'road_engine.py'
EDINBURGH = 'west=-3.8&south=55.8&east=-3.2&north=56.15'          # Forth bridges, Ferrytoll, the M9 gritting route
WIDE = 'west=-8&south=54.6&east=-0.7&north=60.9'                  # all of Scotland


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); return s.getsockname()[1]


class RoadScotland(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ts = FakeTS()
        cls.data = Path(tempfile.mkdtemp(prefix='tpa-road-ts-'))
        cls.port = free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith(('TPA_', 'TOMTOM', 'TFL'))}
        env.update(TPA_ROAD_ENGINE_PORT=str(cls.port), TPA_ROAD_DATA_DIR=str(cls.data), TPA_CAMERAS_TFL_URL='',
                   TPA_TS_URL=cls.ts.url, TPA_TS_CLIENT_ID=ID, TPA_TS_CLIENT_KEY=KEY)
        cls.log = open(cls.data / 'engine.txt', 'w+')
        cls.proc = subprocess.Popen([sys.executable, str(ENGINE)], env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        end = time.time() + 20
        while time.time() < end:
            try:
                st = cls.get('/status')['trafficScotland']
                c = st['counts']
                if all(c[k] for k in ('bridges', 'gates', 'weather', 'parkride', 'cams', 'grit', 'routes')) and st['policeWarning']:
                    break
            except Exception:
                pass
            time.sleep(.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(5)
        cls.ts.close(); cls.log.close()

    @classmethod
    def get(cls, path):
        with urlopen(f'http://127.0.0.1:{cls.port}{path}', timeout=10) as r:
            return json.loads(r.read())

    def test_for_everyone_and_scotland_0_is_without(self):
        # 0.7.0 (Rob 23:11 "happy to add for all"): a page that doesn't say gets Scotland; scotland=0 is without it
        f = self.get('/snapshot?' + EDINBURGH)
        self.assertIn('road:tsb-8', [e['id'] for e in f['entities']])
        self.assertIn('Traffic Scotland', f['attribution'])
        f = self.get('/snapshot?' + EDINBURGH + '&scotland=0')
        self.assertFalse([e for e in f['entities'] if e['id'].startswith('road:ts')])
        self.assertNotIn('lines', f)
        self.assertNotIn('Traffic Scotland', f['attribution'])
        c = self.get('/cameras/snapshot?west=-3.5&south=55.9&east=-3.4&north=56.0&scotland=0')
        self.assertEqual(c['entities'], [])
        self.assertEqual(len(self.get('/cameras/snapshot?west=-3.5&south=55.9&east=-3.4&north=56.0')['entities']), 1)

    def test_bridges_gates_weather_parkride_on_the_test_address(self):
        f = self.get('/snapshot?' + EDINBURGH + '&scotland=1')
        by = {e['id']: e for e in f['entities']}
        self.assertEqual(by['road:tsb-8']['variant'], 'bridge-closed')
        self.assertEqual(by['road:tsb-8']['label'], 'Kincardine Bridge: Closure')
        self.assertEqual(by['road:tsb-1']['variant'], 'bridge-open')
        self.assertEqual(by['road:tsb-3']['variant'], 'bridge-restricted')
        self.assertEqual(by['road:tsp-1']['variant'], 'parkride')
        self.assertIn('Traffic Scotland', f['attribution'])
        self.assertEqual(f['health'], 'ready', 'no TomTom key here: Scotland still shows')
        # weather stations from about zoom 9, Park and Ride from about zoom 10; bridges and snow gates always
        wide = {e['id']: e for e in self.get('/snapshot?' + WIDE + '&scotland=1')['entities']}
        self.assertIn('road:tsg-42', wide)
        self.assertEqual(wide['road:tsg-42']['variant'], 'snowgate-closed')
        self.assertNotIn('road:tsw-1', wide)
        self.assertNotIn('road:tsp-1', wide)
        hi = {e['id']: e for e in self.get('/snapshot?west=-5&south=56.9&east=-4.3&north=57.4&scotland=1')['entities']}
        self.assertEqual(hi['road:tsw-88']['variant'], 'weather-icy')
        self.assertEqual(hi['road:tsw-88']['label'], 'A82 Inchnacardoch · road -0.4°C')

    def test_police_warning_note_only_in_scotland(self):
        f = self.get('/snapshot?' + EDINBURGH + '&scotland=1')
        self.assertEqual(f['notice'], 'Police Scotland: High Risk of Disruption · Highland, Moray')
        leeds = self.get('/snapshot?west=-1.7&south=53.7&east=-1.4&north=53.9&scotland=1')
        self.assertNotIn('Police Scotland', leeds.get('notice', ''))

    def test_gritting_route_line_and_its_box(self):
        f = self.get('/snapshot?' + EDINBURGH + '&scotland=1')
        self.assertEqual(len(f['lines']), 1)
        ln = f['lines'][0]
        self.assertEqual((ln['kind'], ln['now']), ('gritting', True))
        self.assertEqual(ln['pts'][0], [-3.448, 55.9663])
        sign = next(e for e in f['entities'] if e['id'] == 'road:tsr-30')
        self.assertEqual((sign['variant'], sign['label']), ('gritting', 'Gritting now: M9 Newbridge to Linlithgow'))
        d = self.get('/details?id=' + quote('road:tsr-30'))
        rows = {r['label']: r['value'] for r in d['rows']}
        self.assertEqual(rows['Treatment'], 'Road surface with 20gm.')
        self.assertEqual(rows['Gritters'], '2')
        self.assertIn('not where the gritters are', rows['Note'])
        self.assertTrue(d['summary'].endswith('is being gritted now.'))
        # "No Treatment Planned" is not drawn
        self.assertFalse([x for x in self.get('/snapshot?west=-4.5&south=56.9&east=-3.5&north=57.3&scotland=1').get('lines', [])])

    def test_boxes(self):
        b = self.get('/details?id=' + quote('road:tsb-8'))
        rows = {r['label']: r['value'] for r in b['rows']}
        self.assertEqual(b['summary'], 'Kincardine Bridge is closed.')
        self.assertEqual(rows['Status'], 'Closure')
        self.assertEqual(rows['Wind'], '10 mph from the east, gusts 16 mph')
        self.assertNotIn('Road surface', rows, '"Not Available" is left out')
        self.assertNotIn('Road', rows, 'the box never says Road (the page rewrites that row for TomTom items)')
        p = self.get('/details?id=' + quote('road:tsp-1'))
        rows = {r['label']: r['value'] for r in p['rows']}
        self.assertEqual(rows['Spaces'], '1,050')
        self.assertEqual(rows['Facilities'], 'Disabled Parking, Bike Storage, Toilets')
        w = self.get('/details?id=' + quote('road:tsw-1'))
        rows = {r['label']: r['value'] for r in w['rows']}
        self.assertEqual(rows['Road surface'], '4.5°C · Wet')
        self.assertEqual(rows['Wind'], '8 mph from the south by southeast')
        # 0.6.1 (Rob 23:07, Halbeath: "text formatting is a bit pants"): no long address, no word cut, a short opening line
        h = self.get('/details?id=' + quote('road:tsp-2'))
        rows = {r['label']: r['value'] for r in h['rows']}
        self.assertEqual(h['summary'], 'A Park and Ride site in Fife.')
        self.assertEqual(rows['Website'], 'www.halbeath.org')
        self.assertEqual(rows['Getting there'], 'The site is signed from the M90 and A92.')
        self.assertLessEqual(len(rows['Facilities']), 120)
        self.assertTrue(rows['Facilities'].endswith(' more'), rows['Facilities'])
        self.assertNotIn('Poin', rows['Facilities'].replace('Points', ''))

    def test_scottish_camera_signs_without_pictures(self):
        c = self.get('/cameras/snapshot?west=-3.5&south=55.9&east=-3.4&north=56.0&scotland=1')
        self.assertEqual([(e['id'], e['variant']) for e in c['entities']], [('cameras:TS_312', 'tscam')])
        self.assertEqual(c['entities'][0]['camera'], {'pending': True})
        d = self.get('/cameras/details?id=' + quote('cameras:TS_312'))
        rows = {r['label']: r['value'] for r in d['rows']}
        self.assertNotIn('Picture', rows, 'the picture panel says it once')
        self.assertEqual(rows['Looks'], 'North and South')
        self.assertEqual(d['camera'], {'pending': True})
        far = self.get('/cameras/snapshot?' + WIDE + '&scotland=1')
        self.assertEqual(far['notice'], 'Zoom in to see traffic cameras')

    def test_gentle_and_key_never_shown(self):
        st = json.dumps(self.get('/status'))
        self.assertNotIn(KEY, st); self.assertNotIn(ID, st)
        self.assertEqual(self.ts.bad_logins, 0)
        self.log.flush(); self.log.seek(0)
        self.assertNotIn(KEY, self.log.read())
        # moving the map never asks Traffic Scotland anything
        before = len(self.ts.requests)
        for _ in range(5):
            self.get('/snapshot?' + EDINBURGH + '&scotland=1')
        feeds = [f for _, f in self.ts.requests[before:]]
        self.assertLessEqual(len(feeds), 9, 'only the background timetable (every 2 s in the test)')


if __name__ == '__main__':
    unittest.main()
