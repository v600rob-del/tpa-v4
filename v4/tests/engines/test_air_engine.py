"""Aircraft engine 0.1 tests.

A PRETEND ADSB.lol server on 127.0.0.1 serves made-up aircraft (fictional
flights over East Yorkshire). The real aircraft engine and real HQ run as
separate processes. Proves engine behaviour, safety and display; it does NOT
prove ADSB.lol's real service.
"""
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_road_engine import VENDOR, free_port, get, start, wait_until  # noqa: E402

PACKAGE = Path(__file__).resolve().parents[3]
ENGINE = PACKAGE / 'v4/engines/air/air_engine.py'
HQ = PACKAGE / 'v4/hq/serve_hq.py'
BEVERLEY_VIEW = 'west=-0.80&south=53.65&east=-0.05&north=54.05'

AIRCRAFT = [
    {'hex': '4ca1b2', 'flight': 'RYR12AB ', 'r': 'EI-ABC', 't': 'B738', 'alt_baro': 36000, 'track': 135.5, 'lat': 53.85, 'lon': -0.42, 'seen_pos': 1.2,
     'baro_rate': -1600, 'squawk': '7700', 'desc': 'BOEING 737-800', 'category': 'A3',
     'ias': 281, 'tas': 452, 'nav_altitude_mcp': 35008, 'type': 'adsb_icao'},
    {'hex': '406f01', 'flight': '', 'r': 'G-HULL', 't': 'C172', 'alt_baro': 2500, 'track': 270, 'lat': 53.80, 'lon': -0.30, 'seen_pos': 5},
    {'hex': '400abc', 'flight': 'EZY9XY', 'r': 'G-EZAA', 't': 'A320', 'alt_baro': 'ground', 'gs': 0, 'lat': 53.83, 'lon': -0.50, 'seen_pos': 2},
    {'hex': '43c111', 'flight': 'RRR001', 'r': 'ZZ336', 't': 'A400', 'alt_baro': 18000, 'track': 10, 'lat': 53.90, 'lon': -0.60, 'seen_pos': 45},  # stale
    {'hex': '3c6abc', 'flight': 'DLH4', 'r': 'D-AIXX', 't': 'A359', 'alt_baro': 38000, 'track': 300, 'lat': 53.88, 'lon': -0.35, 'seen_pos': 120},  # dropped
    {'hex': 'nothex', 'flight': 'BAD', 'lat': 53.86, 'lon': -0.40},                                     # bad id: ignored
    {'hex': '4ca1b2', 'flight': 'DUPLICATE', 'lat': 53.86, 'lon': -0.41},                                 # duplicate
    {'hex': '4ca999', 'flight': '<img src=x>', 't': 'B744', 'alt_baro': 30000, 'track': 90, 'lat': 53.87, 'lon': -0.45, 'seen_pos': 3},
    {'hex': '4ca777', 'flight': 'YORK1', 'alt_baro': 9000, 'track': 45, 'lat': 53.96, 'lon': -1.08, 'seen_pos': 2},   # York, near view edge
    {'hex': '4ca555', 'flight': 'SCOT1', 'alt_baro': 9000, 'track': 0, 'lat': 55.95, 'lon': -3.19, 'seen_pos': 2},    # Edinburgh, far away
    # landing at Newcastle (owner 4 Nov 23:21: "it landed at -350ft :D but then after a second reversed a bit up the runway")
    {'hex': '4ca321', 'flight': 'LAND1', 'alt_baro': -350, 'baro_rate': -700, 'gs': 130, 'track': 250, 'lat': 55.03, 'lon': -1.68, 'seen_pos': 1},
    # 0.6.0 (owner 10 Nov 21:24): what the plane is doing, in words - just taken off from / coming in to land at Leeds Bradford
    {'hex': '4ca4b1', 'flight': 'EZY1TO', 'alt_baro': 2000, 'baro_rate': 1800, 'gs': 160, 'track': 90, 'lat': 53.87, 'lon': -1.60, 'seen_pos': 1},
    {'hex': '4ca4b2', 'flight': 'EZY2LD', 'alt_baro': 2500, 'baro_rate': -800, 'gs': 140, 'track': 270, 'lat': 53.865, 'lon': -1.55, 'seen_pos': 1},
    # 0.6.1 plane kinds (owner 10 Nov 21:24-22:19), all south of York and west of the Beverley view
    {'hex': '43c222', 'flight': 'RRR123', 't': 'A400', 'category': 'A5', 'dbFlags': 1, 'alt_baro': 20000, 'track': 0, 'lat': 53.60, 'lon': -1.50, 'seen_pos': 1},
    {'hex': '4ca5c1', 'flight': 'DHK12', 't': 'B752', 'category': 'A4', 'alt_baro': 30000, 'track': 0, 'lat': 53.60, 'lon': -1.45, 'seen_pos': 1},
    {'hex': '4ca5c2', 'flight': 'HLE01', 't': 'EC35', 'category': 'A7', 'alt_baro': 1500, 'track': 0, 'lat': 53.60, 'lon': -1.40, 'seen_pos': 1},
    {'hex': '4ca5c3', 'flight': 'LOG1', 't': 'AT76', 'category': 'A2', 'alt_baro': 15000, 'track': 0, 'lat': 53.60, 'lon': -1.35, 'seen_pos': 1},
    {'hex': '4ca5c4', 'flight': 'GJET1', 't': 'C56X', 'category': 'A2', 'alt_baro': 40000, 'track': 0, 'lat': 53.60, 'lon': -1.30, 'seen_pos': 1},
    {'hex': '4ca5c5', 'flight': 'BAW15', 't': 'B77W', 'category': 'A5', 'alt_baro': 38000, 'track': 0, 'lat': 53.60, 'lon': -1.25, 'seen_pos': 1},
    {'hex': '4ca5c6', 'flight': '', 'category': 'B1', 'alt_baro': 3000, 'track': 0, 'lat': 53.60, 'lon': -1.20, 'seen_pos': 1},
    {'hex': '4ca5c7', 'flight': '', 'category': 'B2', 'alt_baro': 2000, 'track': 0, 'lat': 53.60, 'lon': -1.15, 'seen_pos': 1},
    # 0.6.3 military split and emergency services
    {'hex': '43c301', 'flight': 'RFR7001', 't': 'EUFI', 'category': 'A6', 'dbFlags': 1, 'alt_baro': 25000, 'track': 0, 'lat': 53.45, 'lon': -1.50, 'seen_pos': 1},
    {'hex': '43c302', 'flight': 'RRR6801', 't': 'A332', 'category': 'A5', 'dbFlags': 1, 'alt_baro': 26000, 'track': 0, 'lat': 53.45, 'lon': -1.45, 'seen_pos': 1},
    {'hex': '43c303', 'flight': 'RFR123', 't': 'H47', 'category': 'A7', 'dbFlags': 1, 'alt_baro': 2000, 'track': 0, 'lat': 53.45, 'lon': -1.40, 'seen_pos': 1},
    {'hex': '43c304', 'flight': 'NATO01', 't': 'E3TF', 'category': 'A5', 'dbFlags': 1, 'alt_baro': 29000, 'track': 0, 'lat': 53.45, 'lon': -1.35, 'seen_pos': 1},
    {'hex': '43c305', 'flight': 'TUTOR1', 't': 'G115', 'category': 'A1', 'dbFlags': 1, 'alt_baro': 3000, 'track': 0, 'lat': 53.45, 'lon': -1.30, 'seen_pos': 1},
    {'hex': '4ca6d1', 'flight': 'UKP12', 't': 'EC35', 'category': 'A7', 'alt_baro': 1500, 'track': 0, 'lat': 53.45, 'lon': -1.25, 'seen_pos': 1},
    {'hex': '4ca6d2', 'flight': 'SRD924', 't': 'A189', 'category': 'A7', 'alt_baro': 1500, 'track': 0, 'lat': 53.45, 'lon': -1.20, 'seen_pos': 1},
    {'hex': '4ca6d3', 'flight': 'UKP35', 't': 'P68', 'category': 'A1', 'alt_baro': 3500, 'track': 0, 'lat': 53.45, 'lon': -1.15, 'seen_pos': 1},
    {'hex': '4ca5c9', 'flight': 'GSECR', 't': 'C56X', 'dbFlags': 8, 'alt_baro': 25000, 'track': 0, 'lat': 53.65, 'lon': -1.10, 'seen_pos': 1, 'type': 'mlat'},
    {'hex': '4ca5c8', 'flight': 'ODD1', 'alt_baro': 9000, 'track': 0, 'lat': 53.60, 'lon': -1.10, 'seen_pos': 1},   # nothing to go on
    {'hex': '4ca322', 'flight': 'ROLL1', 'alt_baro': 'ground', 'gs': 60, 'track': 250, 'lat': 55.036, 'lon': -1.70, 'seen_pos': 1},
]


def nm(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 3440.065 * 2 * math.asin(min(1, math.sqrt(a)))


def Date_ms(iso_text):
    from datetime import datetime
    return int(datetime.fromisoformat(iso_text.replace('Z', '+00:00')).timestamp() * 1000)


class FakeADSB:
    """Like ADSB.lol /v2/point: only aircraft within the requested circle."""
    def __init__(self, status=200, retry_after=None, aircraft=None, headers=None):
        self.requests, self.status, self.retry_after, self.headers = [], status, retry_after, headers or {}
        self.aircraft = AIRCRAFT if aircraft is None else aircraft
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                m = re.match(r'^/v2/point/([-0-9.]+)/([-0-9.]+)/(\d+)$', self.path)
                outer.requests.append({'path': self.path, 'ua': self.headers.get('User-Agent', ''), 'key': self.headers.get('X-Api-Key', '')})
                if outer.status != 200 or not m:
                    self.send_response(outer.status if outer.status != 200 else 404)
                    if outer.retry_after is not None:
                        self.send_header('Retry-After', str(outer.retry_after))
                    for k, v in outer.headers.items():
                        self.send_header(k, v)
                    self.send_header('Content-Length', '0'); self.end_headers(); return
                lat, lon, r = float(m.group(1)), float(m.group(2)), int(m.group(3))
                ac = [a for a in outer.aircraft if nm(lat, lon, a['lat'], a['lon']) <= r]
                body = json.dumps({'ac': ac, 'msg': 'No error', 'now': int(time.time() * 1000), 'total': len(ac)}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def template(self):
        return f'http://127.0.0.1:{self.port}/v2/point/{{lat}}/{{lon}}/{{radius}}'

    def close(self):
        self.server.shutdown()


class AirEngine(unittest.TestCase):
    def engine(self, fake, poll=10, demand=None, always=False, extra=None):
        port = free_port()
        env = dict(os.environ, TPA_AIR_ENGINE_PORT=str(port), TPA_AIR_TEST_URL=fake.template)
        if poll is not None:
            env['TPA_AIR_POLL_SECONDS'] = str(poll)
        env.update(extra or {})
        if always:
            env['TPA_AIR_ALWAYS_ON'] = '1'
        if demand:
            env['TPA_AIR_DEMAND_SECONDS'] = str(demand)
        log = tempfile.TemporaryFile()
        self.addCleanup(log.close)
        proc = start(ENGINE, env, f'http://127.0.0.1:{port}/status', log)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        return f'http://127.0.0.1:{port}'

    def fake(self, **kw):
        f = FakeADSB(**kw)
        self.addCleanup(f.close)
        return f

    def frame(self, base, query=BEVERLEY_VIEW):
        return json.loads(get(f'{base}/snapshot?{query}')[2])

    def until(self, check, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            value = check()
            if value:
                return value
            time.sleep(0.2)
        self.fail('condition not met in time')

    def test_nothing_fetched_until_someone_views(self):
        fake = self.fake()
        self.engine(fake)
        time.sleep(1.5)
        self.assertEqual(fake.requests, [])

    def test_0_7_0_server_asks_nobody_until_a_visitor_looks(self):
        """0.7.0 (owner 11 Nov 10:26: "ADSB.lol asked us to slow down", no planes all day). The server used to ask for
        the whole UK every 30 s even with nobody watching. Now: nothing until a visitor looks at the map; health
        checks (/status) and a zoomed-out map do not count as watching. The visitor then gets planes within seconds."""
        fake = self.fake()
        base = self.engine(fake, always=True)
        for _ in range(4):
            get(f'{base}/status')
            time.sleep(0.5)
        self.frame(base, 'west=-14&south=44&east=6&north=63')     # zoomed right out: no planes shown, so no asking
        time.sleep(1.5)
        self.assertEqual(fake.requests, [], 'nobody is looking at planes, so ADSB.lol should not be asked')
        t0 = time.time()
        self.until(lambda: self.frame(base)['entities'], timeout=8)
        self.assertLess(time.time() - t0, 6)
        self.assertEqual(len({r['path'] for r in fake.requests}), 2)   # the two UK circles

    def test_0_8_5_map_entries_carry_type_code_and_height(self):
        """0.8.5 (Rob 18 Nov 12:05-12:20): the map needs each plane's type code (unusual types get their own shape) and
        height (the shadow sits further away the higher it flies). On the ground = 0; height to the nearest 100 ft;
        a plane that sends no type or height simply has none."""
        fake = self.fake()
        base = self.engine(fake, always=True)
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f)
        by = {e['id']: e for e in frame['entities']}
        self.assertEqual((by['air:4ca1b2']['typeCode'], by['air:4ca1b2']['altFt']), ('B738', 36000))
        self.assertEqual((by['air:406f01']['typeCode'], by['air:406f01']['altFt']), ('C172', 2500))
        self.assertEqual(by['air:400abc']['altFt'], 0)                       # on the ground
        self.assertEqual(by['air:43c111']['typeCode'], 'A400')
        york = next((e for e in frame['entities'] if e['id'] == 'air:4ca777'), None)
        if york:
            self.assertNotIn('typeCode', york)                              # sends no type: none made up
        for e in frame['entities']:
            self.assertTrue(set(e) <= {'id', 'label', 'position', 'quality', 'observedAt', 'variant', 'private', 'motion',
                                       'typeCode', 'altFt', 'spot', 'spotWhy'}, e)

    def test_0_14_0_spotlight_tags_and_up_right_now_list(self):
        """0.14.0 Spotlight (Rob 3 Dec 2026): interesting planes are tagged on the server, from what each plane sends -
        emergency (services by callsign, squawk or operator; 7500/7600/7700), historic and display (types, Red Arrows
        squawk 7003, built 1960 or before), rare visitors (Beluga, An-124, very high), military - and every answer
        carries the "Up right now" list for the UK with the full count in each group. Ordinary airliners get nothing."""
        extra = [
            {'hex': '4cb001', 'flight': 'BBMF1', 't': 'SPIT', 'alt_baro': 2000, 'track': 90, 'lat': 53.30, 'lon': -0.80, 'seen_pos': 1},
            {'hex': '43c401', 'flight': 'RED1', 't': 'HAWK', 'dbFlags': 1, 'squawk': '7003', 'alt_baro': 3000, 'track': 0, 'lat': 53.30, 'lon': -0.75, 'seen_pos': 1},
            {'hex': '4cb002', 'flight': 'BGA123', 't': 'A3ST', 'alt_baro': 30000, 'track': 0, 'lat': 53.30, 'lon': -0.70, 'seen_pos': 1},
            {'hex': '4cb003', 'flight': 'ADB4', 't': 'A124', 'alt_baro': 31000, 'track': 0, 'lat': 53.30, 'lon': -0.65, 'seen_pos': 1},
            {'hex': '4cb004', 'flight': 'GCUBB', 't': 'J3', 'desc': 'PIPER J-3 CUB', 'year': '1946', 'alt_baro': 1500, 'track': 0, 'lat': 53.30, 'lon': -0.60, 'seen_pos': 1},
            {'hex': '4cb005', 'flight': 'GAMBU', 't': 'EC35', 'squawk': '0020', 'category': 'A7', 'alt_baro': 1200, 'track': 0, 'lat': 53.30, 'lon': -0.55, 'seen_pos': 1},
            {'hex': '4cb006', 'flight': 'GYAAA', 't': 'A169', 'ownOp': 'Yorkshire Air Ambulance', 'category': 'A7', 'alt_baro': 1200, 'track': 0, 'lat': 53.30, 'lon': -0.50, 'seen_pos': 1},
            {'hex': 'ae0001', 'flight': 'DRAGN1', 't': 'U2', 'dbFlags': 1, 'alt_baro': 68000, 'track': 0, 'lat': 53.30, 'lon': -0.45, 'seen_pos': 1},
            {'hex': '43c402', 'flight': 'SYS23', 't': 'EC35', 'category': 'A7', 'dbFlags': 1, 'alt_baro': 1500, 'track': 0, 'lat': 53.30, 'lon': -0.40, 'seen_pos': 1},   # RAF Juno trainer
            {'hex': '4cb007', 'flight': 'GCIEW', 't': 'CLON', 'alt_baro': 800, 'track': 0, 'lat': 53.30, 'lon': -0.35, 'seen_pos': 1},   # a gyroplane
            {'hex': '3c0001', 'flight': 'DLH1', 't': 'A320', 'alt_baro': 30000, 'track': 0, 'lat': 48.00, 'lon': 11.00, 'seen_pos': 1, 'squawk': '7700'},  # Munich: not the UK
        ]
        fake = self.fake(aircraft=AIRCRAFT + extra)
        base = self.engine(fake, always=True)
        frame = self.until(lambda: (f := self.frame(base, 'west=-2&south=53&east=0.5&north=54'))['entities'] and f)
        by = {e['id']: e for e in frame['entities']}
        want = {'air:4ca1b2': ('emergency', 'Squawking 7700: general emergency'),
                'air:4ca5c2': ('emergency', 'Air ambulance'),                       # HLE callsign
                'air:4ca6d2': ('emergency', 'Coastguard helicopter'),               # SRD callsign
                'air:4ca6d3': ('emergency', 'Police plane'),                        # UKP callsign, a plane
                'air:4cb005': ('emergency', 'Air ambulance (squawking 0020)'),
                'air:4cb006': ('emergency', 'Air ambulance (Yorkshire Air Ambulance)'),
                'air:4cb001': ('historic', 'Supermarine Spitfire'),
                'air:43c401': ('historic', 'Red Arrows'),
                'air:4cb004': ('historic', 'Vintage Piper J-3 Cub, built 1946'),
                'air:4cb002': ('rare', 'Airbus Beluga'),
                'air:4cb003': ('rare', 'Antonov An-124 Ruslan'),
                'air:ae0001': ('rare', 'Flying very high (68,000 ft)'),
                'air:43c301': ('military', 'Military fast jet · Eurofighter Typhoon'),
                'air:43c302': ('military', 'Military tanker · Airbus A330-200'),
                'air:43c222': ('military', 'Military transport · Airbus A400M Atlas'),
                'air:4ca5c7': ('rare', 'Balloon or airship'),
                'air:43c303': ('military', 'Military helicopter · Boeing CH-47 Chinook'),      # 0.14.2: big helicopters stay
                'air:43c304': ('military', 'Military surveillance · Boeing E-3 Sentry')}
        for i, (group, why) in want.items():
            self.assertEqual((by[i].get('spot'), by[i].get('spotWhy')), (group, why), i)
        # 0.14.2 (Rob 3 Dec 11:37): trainers (Tutor, Juno helicopter) and gyroplanes are no longer picked out
        for plain in ('air:4ca5c5', 'air:4ca5c3', 'air:406f01', 'air:4ca5c1', 'air:43c305', 'air:43c402', 'air:4cb007'):
            self.assertNotIn('spot', by[plain], plain)
        sl = frame['spotlight']
        ids = [p['id'] for p in sl['planes']]
        self.assertNotIn('air:3c0001', ids, 'Munich is not "up right now" over the UK')
        self.assertNotIn('air:4ca5c9', ids, 'planes whose owners asked trackers to hide them are never listed')
        groups = [p['spot'] for p in sl['planes']]
        self.assertEqual(groups, sorted(groups, key=('emergency', 'historic', 'rare', 'military').index), 'emergency first')
        self.assertEqual(ids[0], 'air:4ca1b2', 'a 7700 heads the list')
        self.assertEqual(sl['counts']['historic'], 3)
        self.assertEqual(sl['counts']['emergency'], len([p for p in sl['planes'] if p['spot'] == 'emergency']))
        edin = self.frame(base, 'west=-3.5&south=55.8&east=-2.9&north=56.1')
        self.assertEqual(edin['spotlight']['counts'], sl['counts'], 'the list is the UK\'s, whatever the view')
        mil = sorted(p['why'] for p in sl['planes'] if p['spot'] == 'military')
        self.assertTrue(mil and all(w.startswith('Military') for w in mil), mil)

    def test_0_14_4_ten_more_type_pictures(self):
        """0.14.4 (Rob 3 Dec 11:58, "TPA Aircraft Next 10"): the box gets Rob's own picture for H135, AW139, Merlin, KC-135,
        P-8, Phenom, C-130, F-35 and the Viking glider; an A330 that is a military tanker gets the Voyager picture, while an
        airline A330 keeps the A330 airliner picture."""
        extra = [{'hex': 'ae0101', 'flight': 'QID21', 't': 'K35R', 'dbFlags': 1, 'alt_baro': 26000, 'track': 0, 'lat': 53.30, 'lon': -0.80, 'seen_pos': 1},
                 {'hex': '43c601', 'flight': 'SYS23', 't': 'EC35', 'dbFlags': 1, 'category': 'A7', 'alt_baro': 1500, 'track': 0, 'lat': 53.30, 'lon': -0.75, 'seen_pos': 1},
                 {'hex': '4cb101', 'flight': 'AAL98', 't': 'A332', 'alt_baro': 36000, 'track': 0, 'lat': 53.30, 'lon': -0.70, 'seen_pos': 1}]
        base = self.engine(self.fake(aircraft=AIRCRAFT + extra), always=True)
        self.until(lambda: self.frame(base, 'west=-2&south=53&east=0.5&north=54')['entities'])
        photo = lambda i: json.loads(get(f'{base}/details?id=air:{i}')[2]).get('photo')  # noqa: E731
        self.assertEqual(photo('43c302'), 'voyager', 'RAF Voyager (military A330 tanker)')
        self.assertEqual(photo('4cb101'), 'a330', 'an airline A330 keeps the airliner picture')
        self.assertEqual(photo('ae0101'), 'kc135')
        self.assertEqual(photo('43c601'), 'h135')
        self.assertEqual(json.loads(get(f'{base}/details?id=air:43c302')[2]).get('photoName'), 'Airbus A330 MRTT Voyager')

    def test_0_16_1_more_type_pictures(self):
        """0.16.1 (Rob 5 Dec 11:25-11:59, "TPA Aircraft ... REBUILT"): 21 more types get Rob's own box picture, each from every
        code it flies under - helicopters (H145, S-92, AW169, AW189), business jets, small planes, A340, Beluga XL, RC-135,
        Hunter and the Battle of Britain Memorial Flight; Lancaster and Citation Excel remade at 12:13."""
        want = {'EC45': 'h145', 'S92': 's92', 'A169': 'aw169', 'A189': 'aw189', 'CL60': 'challenger', 'LJ75': 'learjet45',
                'GLF6': 'gulfstream', 'GA7C': 'gulfstream', 'E55P': 'phenom300', 'PC12': 'pc12', 'DA40': 'da40', 'DA42': 'da42',
                'A343': 'a340', 'A337': 'belugaxl', 'R135': 'rc135', 'HUNT': 'hunter', 'SPIT': 'spitfire', 'HURI': 'hurricane',
                'C47': 'dakota', 'DC3': 'dakota', 'DHC1': 'chipmunk', 'LANC': 'lancaster', 'C56X': 'citationxls'}
        extra = [{'hex': f'40e{i:03x}', 'flight': f'TST{i}', 't': t, 'alt_baro': 9000, 'track': 0, 'lat': 53.30,
                  'lon': -1.9 + i * 0.1, 'seen_pos': 1} for i, t in enumerate(want)]
        base = self.engine(self.fake(aircraft=AIRCRAFT + extra), always=True)
        self.until(lambda: self.frame(base, 'west=-2&south=53&east=0.5&north=54')['entities'])
        for i, (t, key) in enumerate(want.items()):
            self.assertEqual(json.loads(get(f'{base}/details?id=air:40e{i:03x}')[2]).get('photo'), key, t)
        self.assertEqual(json.loads(get(f'{base}/details?id=air:40e000')[2]).get('photoName'), 'Airbus H145')
        box = Path(__file__).resolve().parents[2] / 'hq' / 'assets' / 'planes' / 'box'
        for key in set(want.values()):
            self.assertTrue((box / f'{key}.webp').is_file(), key)

    def test_0_14_5_microlight_is_a_light_aircraft(self):
        """0.14.5 (Rob 3 Dec 12:08): a microlight sending only "ULAC" (no category) is a light aircraft, not unknown."""
        m = {'hex': '40abcd', 'flight': 'GSJMW', 'r': 'G-SJMW', 't': 'ULAC', 'alt_baro': 1500, 'track': 0, 'lat': 53.30, 'lon': -0.80, 'seen_pos': 1}
        base = self.engine(self.fake(aircraft=AIRCRAFT + [m]), always=True)
        f = self.until(lambda: (f := self.frame(base, 'west=-2&south=53&east=0.5&north=54'))['entities'] and f)
        self.assertEqual(next(x for x in f['entities'] if x['id'] == 'air:40abcd').get('variant'), 'light')

    def test_0_14_4_civil_registered_fast_jet_is_military(self):
        """0.14.4 (Rob 3 Dec 12:00, L-159 COUGAR13 / G-DKND "showing as non military"): a fast jet type with a civil
        registration (a company training the armed forces) is a military fast jet on the map, in the filter and the box."""
        jet = {'hex': '407d83', 'flight': 'COUGAR13', 'r': 'G-DKND', 't': 'L159', 'category': 'A6', 'alt_baro': 13950, 'baro_rate': -3008,
               'gs': 313, 'track': 257, 'lat': 53.30, 'lon': -0.80, 'seen_pos': 1}
        base = self.engine(self.fake(aircraft=AIRCRAFT + [jet]), always=True)
        f = self.until(lambda: (f := self.frame(base, 'west=-2&south=53&east=0.5&north=54'))['entities'] and f)
        e = next(x for x in f['entities'] if x['id'] == 'air:407d83')
        self.assertEqual((e['variant'], e.get('spot')), ('mil-fighter', 'military'))
        rows = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:407d83')[2])['rows']}
        self.assertEqual(rows['Kind'], 'Military fast jet')

    def test_0_12_0_emergency_squawks_listed_for_the_whole_uk(self):
        """0.12.0 (Rob 24 Nov 15:52: "if any report 7500, 7600, and 7700 a pop up box should appear in planes only view,
        with links to click and be taken to those flights"): every map answer carries 'alerts' - the planes squawking
        7500 / 7600 / 7700 anywhere the engine holds (not only in the view asked about), with where they are."""
        fake = self.fake()
        base = self.engine(fake, always=True)
        self.until(lambda: self.frame(base)['entities'])
        london = self.frame(base, 'west=-0.3&south=51.4&east=0.1&north=51.6')     # none of the planes is in this view
        self.assertEqual(london['entities'], [])
        self.assertEqual([(a['id'], a['squawk']) for a in london['alerts']], [('air:4ca1b2', '7700')])
        a = london['alerts'][0]
        self.assertEqual((round(a['lat'], 2), round(a['lon'], 2)), (53.85, -0.42))
        self.assertIn('RYR12AB', a['label'])
        self.assertEqual(self.frame(base, 'west=-14&south=44&east=6&north=63')['alerts'][0]['id'], 'air:4ca1b2',
                         'zoomed right out too')

    def test_0_7_1_planes_show_one_zoom_level_further_out(self):
        """0.7.1 (owner 11 Nov 10:57): planes one zoom level further out than before, so most of the UK is on screen
        and you get a feel for how busy our airspace is. One level out = twice the area across, so 18 degrees of
        latitude instead of 9. (Server only: it already holds the whole UK. On a PC without it, still 9.)"""
        wide = 'west=-10&south=49&east=3&north=61'              # 12 degrees tall: too far out before (limit was 9)
        fake = self.fake()
        base = self.engine(fake, always=True)
        frame = self.until(lambda: (f := self.frame(base, wide))['entities'] and f)
        self.assertNotIn('Zoom in', frame.get('notice', ''))
        self.assertTrue(any(e['id'] == 'air:4ca555' for e in frame['entities']))      # Edinburgh's plane
        self.assertTrue(any(e['id'] == 'air:4ca1b2' for e in frame['entities']))      # and Beverley's
        too_wide = 'west=-14&south=44&east=6&north=63'          # 19 degrees: still asks to zoom in
        self.assertEqual(self.frame(base, too_wide)['notice'], 'Zoom in to see aircraft')
        pc = self.engine(self.fake())                            # without the whole-UK copy: as before
        self.assertEqual(self.frame(pc, wide)['notice'], 'Zoom in to see aircraft')

    def test_0_7_1_busy_sky_zoomed_out_is_spread_over_the_whole_view(self):
        """0.7.1: with more planes than the map can draw (400), a zoomed-out view shows planes spread over the whole
        view, not just a blob round the middle, and says how many there really are."""
        sky = [{'hex': f'5{i:05x}', 'flight': f'TST{i}', 't': 'A320', 'alt_baro': 30000, 'track': 90, 'gs': 400,
                'lat': 50.0 + (i % 50) * 0.16, 'lon': -5.0 + (i // 50) * 0.6, 'seen_pos': 1} for i in range(500)]
        fake = self.fake(aircraft=sky)
        base = self.engine(fake, always=True)
        view = 'west=-6&south=49.5&east=1.5&north=59.0'          # 9.5 degrees tall: zoomed right out
        frame = self.until(lambda: (f := self.frame(base, view))['entities'] and f)
        self.assertEqual(len(frame['entities']), 400)
        self.assertEqual(frame['notice'], 'Showing 400 of 500 planes · zoom in for all')
        lats = [e['position']['lat'] for e in frame['entities']]
        lons = [e['position']['lon'] for e in frame['entities']]
        self.assertLess(min(lats), 50.5); self.assertGreater(max(lats), 57.5)      # far south and far north
        self.assertLess(min(lons), -4.0); self.assertGreater(max(lons), 0.0)       # far west and far east

    def fly_engine(self, fly, lol, **kw):
        extra = {'TPA_FLYITALY_API_KEY': 'test-key-123', 'TPA_AIR_FLY_TEST_URL': fly.template, 'TPA_AIR_FLY_POLL_SECONDS': '1'}
        extra.update(kw.pop('extra', {}))
        return self.engine(lol, always=True, extra=extra, **kw)

    WORLD_AIRCRAFT = AIRCRAFT + [
        {'hex': '3c1234', 'flight': 'AFR123', 'r': 'F-GKXA', 't': 'A320', 'alt_baro': 12000, 'track': 90, 'lat': 48.95, 'lon': 2.40, 'seen_pos': 1},
        {'hex': 'a12345', 'flight': 'JBU1', 'r': 'N123JB', 't': 'A321', 'alt_baro': 9000, 'track': 0, 'lat': 40.70, 'lon': -73.90, 'seen_pos': 1}]
    PARIS = 'west=1.6&south=48.5&east=3.2&north=49.3'
    NEW_YORK = 'west=-74.5&south=40.3&east=-73.3&north=41.1'

    MIL_AIRCRAFT = [
        {'hex': 'ae1234', 'flight': 'RCH123', 'r': '05-5140', 't': 'C17', 'alt_baro': 30000, 'track': 45, 'gs': 450, 'lat': 38.90, 'lon': -77.00, 'seen_pos': 1, 'dbFlags': 1},
        {'hex': '43c706', 'flight': 'TYPHN1', 'r': 'ZK344', 't': 'EUFI', 'alt_baro': 11000, 'track': 190, 'gs': 400, 'lat': 53.60, 'lon': -0.20, 'seen_pos': 2, 'dbFlags': 1},
        {'hex': 'ae9999', 't': 'K35R', 'dbFlags': 1}]                                          # no position: left out
    WORLD_VIEW = 'west=-180&south=-60&east=180&north=80'

    def mil_fake(self):
        fake = self.fake(aircraft=[])
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append({'path': self.path, 'key': self.headers.get('X-Api-Key', '')})
                body = json.dumps({'ac': outer.MIL_AIRCRAFT, 'msg': 'No error', 'now': int(time.time() * 1000)}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return fake, f'http://127.0.0.1:{srv.server_address[1]}/v2/mil'

    def history_fake(self, status=200):
        """0.15.0: a pretend FlyItalyADSB /v2/history/{icao}/{date}: a readsb trace of the last 20 minutes, a point every 5 s."""
        calls = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append({'path': self.path, 'key': self.headers.get('X-Api-Key', '')})
                if status != 200:
                    self.send_response(status); self.send_header('Content-Length', '0'); self.end_headers(); return
                now = time.time(); base = now - 1200
                trace = [[i * 5.0, 53.70 + i * 0.002, -0.50, 'ground' if i == 0 else 1000 + i * 100, 300.0, 0.0, 0, 0, None, 'adsb_icao']
                         for i in range(236)]
                body = json.dumps({'icao': '4ca1b2', 'timestamp': base, 'trace': trace}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return calls, f'http://127.0.0.1:{srv.server_address[1]}/v2/history/{{hex}}/{{date}}'

    def test_0_15_0_full_track_for_a_clicked_plane(self):
        """0.15.0 (Rob 3 Dec 12:25 "the trails aren't looking as good as adsb"; 13:15 chose coloured by height, last 30 minutes):
        asked with full=1, a plane's trail is FlyItalyADSB's own track (a point every few seconds, with heights), then our own
        newer reports; one request per plane shared for 2 minutes; nothing asked without full=1; a refusal pauses full tracks
        and the trail falls back to our own."""
        calls, url = self.history_fake()
        fly, lol = self.fake(aircraft=AIRCRAFT), self.fake(aircraft=AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_FLY_HISTORY_TEST_URL': url})
        self.until(lambda: self.frame(base)['entities'])
        plain = json.loads(get(f'{base}/details?id=air:4ca1b2')[2])
        self.assertEqual(calls, [], 'no full track unless asked for')
        full = json.loads(get(f'{base}/details?id=air:4ca1b2&full=1')[2])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['key'], 'test-key-123')
        self.assertRegex(calls[0]['path'], r'^/v2/history/4ca1b2/\d{4}-\d{2}-\d{2}$')
        self.assertGreater(len(full['trail']), 200, 'a point every 5 s for 20 minutes')
        self.assertGreater(len(full['trail']), len(plain.get('trail') or []))
        self.assertEqual(len(full['trailAlt']), len(full['trail']))
        self.assertEqual(full['trailAlt'][0], 0, 'on the ground = 0 ft')
        # 0.17.1 (Rob 8 Dec, a jet flying laps): each point's time (ms), oldest first, so the map can cut the trail by time
        self.assertEqual(len(full['trailTime']), len(full['trail']))
        self.assertEqual(full['trailTime'], sorted(full['trailTime']))
        self.assertLess(abs(full['trailTime'][-1] / 1000 - time.time()), 3600)
        self.assertEqual(full['trail'][-1], [-0.42, 53.85], 'ends with our own newest report')
        json.loads(get(f'{base}/details?id=air:4ca1b2&full=1')[2])
        self.assertEqual(len(calls), 1, 'shared: not asked again within 2 minutes')
        status = json.loads(get(f'{base}/status')[2])
        self.assertEqual((status['tracks']['requestsThisRun'], status['tracks']['lastError']), (1, ''))

    def test_0_15_0_refused_full_track_falls_back(self):
        calls, url = self.history_fake(status=429)
        fly, lol = self.fake(aircraft=AIRCRAFT), self.fake(aircraft=AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_FLY_HISTORY_TEST_URL': url})
        self.until(lambda: self.frame(base)['entities'])
        time.sleep(1.2)
        d = json.loads(get(f'{base}/details?id=air:4ca5c4&full=1')[2])
        self.assertEqual(len(calls), 1)
        json.loads(get(f'{base}/details?id=air:4ca5c5&full=1')[2])
        self.assertEqual(len(calls), 1, 'paused after a refusal')
        self.assertTrue(json.loads(get(f'{base}/status')[2])['tracks']['paused'])
        self.assertTrue(all(len(p) == 2 for p in d.get('trail', [])))
        n = len(fly.requests)
        time.sleep(2.5)
        self.assertGreater(len(fly.requests), n, 'ordinary plane updates carry on')

    def test_0_13_0_world_view_shows_military_aircraft_worldwide(self):
        """0.13.0 (Rob 24 Nov 16:37-16:42: the world part of the Easter egg, "more interested in military activity";
        measured 17:05: FlyItalyADSB /v2/mil gave 354 military aircraft worldwide in one 182 KB answer): with the egg
        (world=1), a view wider than the UK view shows FlyItalyADSB's worldwide military list instead of "Zoom in". It
        is asked for at most every few seconds here (30 s on the server) and only while such a view is asked about;
        never without the egg, never for a UK view. Emergency squawk alerts stay the UK's."""
        mil, mil_url = self.mil_fake()
        fly, lol = self.fake(aircraft=AIRCRAFT), self.fake(aircraft=AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_FLY_MIL_TEST_URL': mil_url})
        self.until(lambda: self.frame(base)['entities'])
        no_egg = self.frame(base, self.WORLD_VIEW)
        self.assertEqual((no_egg['entities'], no_egg.get('notice')), ([], 'Zoom in to see aircraft'))
        self.frame(base, BEVERLEY_VIEW + '&world=1')
        time.sleep(1.5)
        self.assertEqual(mil.requests, [], 'no military request without a world view')
        world = self.until(lambda: (f := self.frame(base, self.WORLD_VIEW + '&world=1'))['entities'] and f, timeout=8)
        self.assertEqual(sorted(e['id'] for e in world['entities']), ['air:43c706', 'air:ae1234'])
        self.assertIn('military', world.get('notice', '').lower())
        self.assertEqual(mil.requests[0]['key'], 'test-key-123')
        c17 = next(e for e in world['entities'] if e['id'] == 'air:ae1234')
        self.assertEqual((c17['typeCode'], c17['altFt'], c17['motion']['mode']), ('C17', 30000, 'heading'))
        self.assertEqual([a['id'] for a in world['alerts']], ['air:4ca1b2'], 'alerts: the UK 7700, as before')
        n = len(mil.requests)
        for _ in range(4):
            self.frame(base, self.WORLD_VIEW + '&world=1'); time.sleep(0.3)
        self.assertEqual(len(mil.requests), n, 'one shared answer, not one per question')
        details = json.loads(get(base + '/details?id=air:ae1234')[2])
        self.assertIn('RCH123', json.dumps(details))
        status = json.loads(get(base + '/status')[2])
        self.assertGreaterEqual(status['military']['requestsThisRun'], 1)

    def test_0_13_1_military_stay_while_zooming_in(self):
        """0.13.1 (Rob 24 Nov 19:22-19:23, egg over America: "the planes vanish at some levels of zoom and not at others"):
        zooming in past the worldwide military view, the military aircraft already known stay in the answer straight away,
        while the all-planes look-round for that area loads (before: nothing until it arrived)."""
        mil, mil_url = self.mil_fake()
        fly, lol = self.fake(aircraft=AIRCRAFT), self.fake(aircraft=AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_FLY_MIL_TEST_URL': mil_url})
        self.until(lambda: self.frame(base)['entities'])
        self.until(lambda: self.frame(base, self.WORLD_VIEW + '&world=1')['entities'], timeout=8)
        washington = 'west=-79&south=37.5&east=-75&north=40.3&world=1'
        first = self.frame(base, washington)
        self.assertIn('air:ae1234', [e['id'] for e in first['entities']], 'the C-17 stays on the map at once')
        n = len(mil.requests)
        time.sleep(4.5)
        self.frame(base, washington); time.sleep(1.2)
        self.assertGreater(len(mil.requests), n, 'the military list keeps being refreshed while zoomed in with the egg')

    def test_0_13_2_busy_sky_keeps_the_same_planes(self):
        """0.13.2 (Rob 24 Nov 20:28: "why are they still disappearing on certain zoom levels and not staying visible";
        measured over America: 464-618 planes in view, 400 sent, a different 400 each answer and 11-14 military left out):
        with more planes than can be drawn, every military aircraft is kept and the rest is a FIXED choice, so the same
        planes stay on the map from answer to answer as they move; zooming in only ever adds planes."""
        import random
        rnd = random.Random(7)
        sky = [{'hex': f'40{i:04x}', 'flight': f'TST{i}', 't': 'A320', 'alt_baro': 30000, 'track': rnd.uniform(0, 360), 'gs': 400,
                'lat': rnd.uniform(53.66, 54.04), 'lon': rnd.uniform(-0.79, -0.06), 'seen_pos': 1} for i in range(600)]
        sky.append({'hex': '43c999', 'flight': 'RRR123', 't': 'A400', 'dbFlags': 1, 'alt_baro': 20000, 'track': 90, 'gs': 300,
                    'lat': 54.03, 'lon': -0.78, 'seen_pos': 1})          # military, right at the edge of the view
        fly, lol = self.fake(aircraft=sky), self.fake(aircraft=sky)
        base = self.fly_engine(fly, lol)
        first = self.until(lambda: (f := self.frame(base))['entities'] and len(f['entities']) >= 400 and f, timeout=15)
        ids = {e['id'] for e in first['entities']}
        self.assertEqual(len(ids), 400)
        self.assertIn('air:43c999', ids, 'military aircraft are always kept')
        for a in sky:                                                   # every plane moves a little, and its order shuffles
            a['lat'] += rnd.uniform(-0.004, 0.004); a['lon'] += rnd.uniform(-0.006, 0.006)
        fly.aircraft = lol.aircraft = list(reversed(sky))
        time.sleep(3)
        again = {e['id'] for e in self.frame(base)['entities']}
        self.assertEqual(again, ids, 'the same planes, answer after answer')
        closer = {e['id'] for e in self.frame(base, 'west=-0.60&south=53.75&east=-0.25&north=53.95')['entities']}
        inside = {'air:' + a['hex'] for a in sky if 53.77 <= a['lat'] <= 53.93 and -0.57 <= a['lon'] <= -0.28}   # well inside
        self.assertTrue(ids & inside <= closer, 'zooming in never drops a plane that was shown')
        self.assertIn('Showing 400 of', first.get('notice', ''))

    def test_0_9_0_world_planes_easter_egg(self):
        """0.9.0 (Rob 18 Nov 13:20, the plane Easter egg, "wherever you look"): with world=1 the engine also fetches one
        circle round a view beyond the UK - from FlyItalyADSB only, never ADSB.lol - and shows those planes there.
        Without world=1 nothing changes, and a UK view never causes a world request."""
        fly, lol = self.fake(aircraft=self.WORLD_AIRCRAFT), self.fake(aircraft=self.WORLD_AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000'})
        self.until(lambda: self.frame(base)['entities'])
        uk_only = lambda: [r for r in fly.requests if not re.search(r'/(52\.3|56\.8)/', r['path'])]
        self.assertEqual([e['id'] for e in self.frame(base, self.PARIS)['entities']], [])      # no egg: no Paris planes
        self.frame(base, BEVERLEY_VIEW + '&world=1')                                          # UK view with the egg
        time.sleep(2.5)
        self.assertEqual(uk_only(), [], 'no world request for a UK view, or without world=1')
        paris = self.until(lambda: (f := self.frame(base, self.PARIS + '&world=1'))['entities'] and f, timeout=10)
        self.assertEqual([e['id'] for e in paris['entities']], ['air:3c1234'])
        self.assertEqual(paris['entities'][0]['typeCode'], 'A320')
        self.assertEqual([r['path'] for r in uk_only()][:1], ['/v2/point/49.0/2.0/250'])     # shared circle, whole degrees
        self.assertEqual(lol.requests, [], 'ADSB.lol (the UK backup, 500 a day) is never used for world planes')
        details = json.loads(get(base + '/details?id=air:3c1234')[2])
        self.assertIn('AFR123', json.dumps(details))
        # the same place is not asked again within its 3 s gap (30 s on the server)
        n = len(uk_only())
        for _ in range(4):
            self.frame(base, self.PARIS + '&world=1'); time.sleep(0.3)
        self.assertEqual(len(uk_only()), n)
        status = json.loads(get(base + '/status')[2])
        self.assertGreaterEqual(status['world']['usedToday'], 1)
        self.assertEqual(status['world']['dailyMax'], 600)

    def test_0_9_1_the_place_on_screen_goes_first_and_nearby_moves_cost_nothing(self):
        """0.9.1 (Rob 18 Nov 19:50: "is there any way of staying in my data limit with ADSB and just having the world
        available without a 30 second wait per scroll?"): places scrolled past were fetched first (oldest first), so the
        place on screen waited behind them. Now the place asked about most recently goes first, and a move that stays
        inside a circle already fetched shows its planes without a new request."""
        fly, lol = self.fake(aircraft=self.WORLD_AIRCRAFT), self.fake(aircraft=self.WORLD_AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000'})
        self.until(lambda: self.frame(base)['entities'])
        world = lambda: [r['path'] for r in fly.requests if not re.search(r'/(52\.3|56\.8)/', r['path'])]
        tokyo = 'west=139.0&south=35.2&east=140.4&north=36.0'
        for v in (self.PARIS, self.NEW_YORK, tokyo):            # a quick scroll: two places passed, Tokyo on screen
            self.frame(base, v + '&world=1')
        got = self.until(lambda: (f := self.frame(base, tokyo + '&world=1')) and world() and f, timeout=10)
        self.assertEqual(world()[0], '/v2/point/36.0/140.0/250', 'the place on screen is fetched first')
        # Paris, then a small move east whose rounded centre differs (49,3) but which the Paris circle (49,2) covers
        self.until(lambda: self.frame(base, self.PARIS + '&world=1')['entities'], timeout=10)
        moved = 'west=2.2&south=48.6&east=3.2&north=49.9'
        f = self.frame(base, moved + '&world=1')
        self.assertIn('air:3c1234', [e['id'] for e in f['entities']], 'planes there at once')
        for _ in range(8):
            self.frame(base, moved + '&world=1'); time.sleep(0.3)
        self.assertNotIn('/v2/point/49.0/3.0/250', world(), 'no new request for a view the Paris circle already covers')

    def test_0_10_0_planes_curve_round_their_turns(self):
        """0.10.0 (Rob 19 Nov 11:33-11:55; measured with v4/server/tpa-plane-turns): a plane reporting its own position
        with its own turn rate is turned at that rate; one with no turn rate at half the turn seen between its last two
        reports (wrapping past north correctly); planes placed by ground receivers (MLAT) and planes on the ground are
        carried on straight, as before. Turns last at most 15 s after the report."""
        base_planes = [
            {'hex': '4cb001', 'flight': 'OWN1', 'alt_baro': 30000, 'gs': 420, 'track': 100, 'track_rate': 2.5,
             'type': 'adsb_icao', 'lat': 53.85, 'lon': -0.44, 'seen_pos': 0},
            {'hex': '43cb02', 'flight': 'MIL2', 'alt_baro': 8000, 'gs': 350, 'track': 355, 'dbFlags': 1,
             'type': 'adsb_icao', 'lat': 53.84, 'lon': -0.42, 'seen_pos': 0},
            {'hex': '43cb03', 'flight': 'MLAT3', 'alt_baro': 9000, 'gs': 300, 'track': 200, 'track_rate': 3.0,
             'type': 'mlat', 'lat': 53.845, 'lon': -0.40, 'seen_pos': 0}]
        fly, lol = self.fake(aircraft=[dict(a) for a in base_planes]), self.fake()
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000'})
        motion = lambda f, h: next((e.get('motion') for e in f['entities'] if e['id'] == 'air:' + h), None)
        f = self.until(lambda: (f := self.frame(base)) and motion(f, '4cb001') and f)
        self.assertEqual(motion(f, '4cb001'), {'mode': 'heading', 'speedMps': round(420 * 0.514444, 1), 'maxSeconds': 60,
                                               'turnDegPerSec': 2.5, 'turnSeconds': 15}, 'its own turn rate')
        self.assertNotIn('turnDegPerSec', motion(f, '43cb02'), 'no turn rate and only one report yet: straight')
        self.assertNotIn('turnDegPerSec', motion(f, '43cb03'), 'MLAT: straight, even with a turn rate')
        time.sleep(3)
        fly.aircraft = [dict(a) for a in base_planes]
        fly.aircraft[1].update(track=5)                       # 355 -> 5: ten degrees to the right, past north
        f = self.until(lambda: (f := self.frame(base)) and 'turnDegPerSec' in (motion(f, '43cb02') or {}) and f, timeout=8)
        turn = motion(f, '43cb02')['turnDegPerSec']
        self.assertGreater(turn, 0.3, 'turning right, at half the turn seen (10 degrees over about 3-4 s, halved)')
        self.assertLess(turn, 2.6, 'at most half of 10 degrees over 2 s')
        self.assertEqual(motion(f, '43cb02')['turnSeconds'], 15)
        self.assertNotIn('turnDegPerSec', motion(f, '43cb03'))
        # it stops turning: the same heading again a few seconds later means no turn
        f = self.until(lambda: (f := self.frame(base)) and 'turnDegPerSec' not in (motion(f, '43cb02') or {'turnDegPerSec': 1}) and f, timeout=8)
        self.assertEqual(motion(f, '43cb02')['mode'], 'heading')

    def test_0_15_1_no_impossible_turn_rates(self):
        """0.15.1 (Rob 3 Dec 13:50 "planes spinning"; measured: Boeing 777s KLM686 and BAW82P turned on the map at 7.8-8° a
        second). A turn rate is used only if that kind of aircraft can fly it: about 3.5° a second for airliners, 6 for
        helicopters, 8 for fast jets. A faster reading: carried on straight."""
        planes = [{'hex': '484b2c', 'flight': 'KLM686', 't': 'B772', 'category': 'A5', 'alt_baro': 9000, 'gs': 250, 'track': 70,
                   'track_rate': -7.84, 'type': 'adsb_icao', 'lat': 53.85, 'lon': -0.44, 'seen_pos': 0},
                  {'hex': '4cb201', 'flight': 'EZY1', 't': 'A320', 'category': 'A3', 'alt_baro': 9000, 'gs': 250, 'track': 70,
                   'track_rate': 1.6, 'type': 'adsb_icao', 'lat': 53.84, 'lon': -0.42, 'seen_pos': 0},
                  {'hex': '4cb202', 'flight': 'HLE10', 't': 'A169', 'category': 'A7', 'alt_baro': 1500, 'gs': 120, 'track': 70,
                   'track_rate': 5.0, 'type': 'adsb_icao', 'lat': 53.83, 'lon': -0.40, 'seen_pos': 0},
                  {'hex': '43cb10', 'flight': 'RFR1', 't': 'EUFI', 'category': 'A6', 'dbFlags': 1, 'alt_baro': 9000, 'gs': 400,
                   'track': 70, 'track_rate': 7.0, 'type': 'adsb_icao', 'lat': 53.82, 'lon': -0.38, 'seen_pos': 0}]
        fly, lol = self.fake(aircraft=planes), self.fake()
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000'})
        motion = lambda f, h: next((e.get('motion') for e in f['entities'] if e['id'] == 'air:' + h), None)  # noqa: E731
        f = self.until(lambda: (f := self.frame(base)) and motion(f, '43cb10') and f)
        self.assertNotIn('turnDegPerSec', motion(f, '484b2c'), 'a 777 cannot turn at 7.8° a second: straight on')
        self.assertEqual(motion(f, '4cb201')['turnDegPerSec'], 1.6)
        self.assertEqual(motion(f, '4cb202')['turnDegPerSec'], 5.0, 'helicopters can turn tighter')
        self.assertEqual(motion(f, '43cb10')['turnDegPerSec'], 7.0, 'fast jets tighter still')

    def test_0_9_0_world_planes_rest_after_the_daily_cap(self):
        fly, lol = self.fake(aircraft=self.WORLD_AIRCRAFT), self.fake(aircraft=self.WORLD_AIRCRAFT)
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_WORLD_DAILY': '1'})
        self.until(lambda: self.frame(base)['entities'])
        self.until(lambda: self.frame(base, self.PARIS + '&world=1')['entities'], timeout=10)
        time.sleep(1.5)
        ny = self.frame(base, self.NEW_YORK + '&world=1')
        time.sleep(2.5)
        ny = self.frame(base, self.NEW_YORK + '&world=1')
        self.assertEqual(ny['entities'], [])
        self.assertEqual(ny.get('notice'), 'World planes are resting until tomorrow')
        world = [r for r in fly.requests if not re.search(r'/(52\.3|56\.8)/', r['path'])]
        self.assertEqual(len(world), 1)
        self.assertTrue(self.frame(base)['entities'], 'the UK carries on as normal')

    def test_0_8_0_flyitaly_is_the_main_source_when_its_key_is_set(self):
        """0.8.0 (owner 11 Nov 12:09): FlyItalyADSB is TPA's new plane provider; ADSB.lol is only the backup."""
        fly, lol = self.fake(), self.fake()
        base = self.fly_engine(fly, lol)
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f)
        self.assertEqual(frame['attribution'], 'Aircraft data: FlyItalyADSB (CC BY-SA 4.0)')
        self.assertGreaterEqual(len(fly.requests), 2)
        self.assertTrue(all(r['key'] == 'test-key-123' for r in fly.requests))
        self.assertEqual(lol.requests, [])
        status = json.loads(get(base + '/status')[2])
        self.assertEqual(status['source'], 'FlyItalyADSB')
        self.assertNotIn('test-key-123', json.dumps(status))                 # the key is never shown
        self.assertTrue(status['sources']['FlyItalyADSB']['keyConfigured'])
        self.assertGreaterEqual(status['sources']['FlyItalyADSB']['usedThisMonth'], 2)

    def test_0_8_4_quicker_plane_updates_same_number_of_requests(self):
        """0.8.4 (owner 11 Nov 20:55, "We should do that"): the page asks every 5 s (was 10 s) while planes are shown, and
        a round starts as soon as it is due (the poller used to look only every 5 s). The pace of asking FlyItalyADSB
        is still set by the budget: here 3 s a round, so rounds come ~3 s apart (before: ~5 s)."""
        fly, lol = self.fake(), self.fake()
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_POLL_SECONDS': '3', 'TPA_AIR_FLY_MONTHLY': '100000000'})
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f)
        self.assertEqual(frame['nextPollAfterMs'], 5000)
        self.assertEqual(self.frame(base, 'west=-14&south=44&east=6&north=63')['nextPollAfterMs'], 10000)   # zoomed out
        seen, rounds, t0 = len(fly.requests), [], time.time()
        while time.time() - t0 < 12:
            if len(fly.requests) > seen:                       # (still "looking": the last view counts for a while)
                seen = len(fly.requests)
                if not rounds or time.time() - rounds[-1] > 1:  # a round = both UK circles, asked together
                    rounds.append(time.time())
            time.sleep(0.1)
        gaps = [b - a for a, b in zip(rounds, rounds[1:])]
        self.assertGreaterEqual(len(gaps), 2, gaps)
        self.assertLess(max(gaps), 4.2, gaps)                  # due every 3 s: no waiting for a 5-second check
        self.assertGreater(min(gaps), 2.5, gaps)               # and never faster than the budget allows

    def test_0_8_1_each_type_gets_its_own_picture_or_none(self):
        """Owner 11 Nov 15:43: static pictures of each plane type, made in-house; never a picture of the wrong type."""
        base = self.engine(self.fake())
        self.until(lambda: self.frame(base)['entities'])
        want = {'air:4ca1b2': ('b737', 'Boeing 737'), 'air:400abc': ('a320', 'Airbus A320 family'), 'air:406f01': ('cessna', 'Cessna high-wing light aircraft')}
        for eid, (photo, name) in want.items():
            d = self.until(lambda: (x := json.loads(get(f'{base}/details?id={eid}')[2]))['rows'] and x)
            self.assertEqual((d.get('photo'), d.get('photoName')), (photo, name), eid)
        d = json.loads(get(f'{base}/details?id=air:4ca777')[2])           # no type known: no type picture (0.8.3: the 747 has one now)
        self.assertNotIn('photo', d)
        self.assertEqual(json.loads(get(f'{base}/details?id=air:4ca999')[2])['photo'], 'b747')

    def test_0_8_1_daily_count_of_plane_types(self):
        """Owner 11 Nov 16:16: "for the first couple of weeks a daily scan should be done" - each plane counted once a day by
        its type, from what is already downloaded (no extra requests), kept on disk."""
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        extra = {'TPA_AIR_DATA_DIR': str(folder), 'TPA_AIR_STANDING_URL': 'http://127.0.0.1:9/none.tgz'}
        fake = self.fake()
        base = self.engine(fake, poll=1, always=True, extra=extra)
        self.until(lambda: self.frame(base)['entities'])
        self.until(lambda: len(fake.requests) >= 4)                     # two rounds: the same planes again
        report = json.loads(get(f'{base}/types?days=14')[2])
        counts = {t['code']: t['count'] for t in report['types']}
        self.assertEqual(counts.get('B738'), 1)                         # once a day, however many rounds
        self.assertEqual(counts.get('A320'), 1)
        b738 = next(t for t in report['types'] if t['code'] == 'B738')
        self.assertEqual((b738['name'], b738['picture']), ('Boeing 737-800', 'b737'))
        self.assertEqual(len(report['days']), 1)
        self.assertGreaterEqual(report['planesPerDay'][report['days'][0]], 5)

    def test_0_8_3_airport_vehicles_are_not_planes(self):
        """Owner's count 11 Nov 15:45: TWR, GND and EMER were shown as planes (airport towers, service vehicles, fire engines).
        16:31 option B: their own kinds, pictures and icons; the map shows them only close in."""
        sky = [{'hex': '43ea01', 'flight': 'FIRE1', 't': 'EMER', 'category': 'C1', 'alt_baro': 'ground', 'gs': 12, 'track': 90,
                'lat': 53.80, 'lon': -0.40, 'seen_pos': 1},
               {'hex': '43ea02', 'flight': 'OPS2', 'category': 'C2', 'alt_baro': 'ground', 'lat': 53.81, 'lon': -0.41, 'seen_pos': 1},
               {'hex': '43ea03', 't': 'TWR', 'alt_baro': 'ground', 'lat': 53.82, 'lon': -0.42, 'seen_pos': 1},
               {'hex': '4ca380', 'flight': 'BIG1', 't': 'A388', 'alt_baro': 38000, 'track': 90, 'gs': 480, 'lat': 53.83, 'lon': -0.43, 'seen_pos': 1}]
        base = self.engine(self.fake(aircraft=sky))
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f)
        kinds = {e['id']: e.get('variant') for e in frame['entities']}
        self.assertEqual((kinds['air:43ea01'], kinds['air:43ea02'], kinds['air:43ea03']), ('ground-emer', 'ground-gnd', 'ground-twr'))
        d = json.loads(get(f'{base}/details?id=air:43ea01')[2])
        self.assertEqual(d['summary'], 'This is an airport fire and rescue vehicle (FIRE1).')
        self.assertEqual((d['photo'], d['photoName']), ('emer', 'Airport fire and rescue vehicle'))
        self.assertNotIn('progress', d)
        self.assertEqual(json.loads(get(f'{base}/details?id=air:43ea03')[2])['photo'], 'twr')
        self.assertEqual(json.loads(get(f'{base}/details?id=air:4ca380')[2])['photo'], 'a380')

    def test_0_8_0_without_a_key_adsb_lol_as_before(self):
        lol = self.fake()
        base = self.engine(lol, always=True)
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f)
        self.assertIn('ADSB.lol', frame['attribution'])

    def test_0_8_0_flyitaly_trouble_falls_back_to_adsb_lol(self):
        fly, lol = self.fake(status=429), self.fake()
        base = self.fly_engine(fly, lol)
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f, timeout=15)
        self.assertIn('ADSB.lol', frame['attribution'])
        self.assertEqual(len(fly.requests), 1)                              # paused after its "slow down"
        status = json.loads(get(base + '/status')[2])
        self.assertEqual(status['sources']['FlyItalyADSB']['lastError'], 'flyitaly-http-429')
        self.assertEqual(status['source'], 'ADSB.lol')

    def test_0_8_0_adsb_lol_daily_limit_waits_until_renewed(self):
        """Owner's check 11 Nov 11:55: x-ratelimit-limit "500, 500;w=86400", remaining 0, reset 43500, and the engine
        had knocked 73 times in 6 hours. Now it waits quietly until the allowance is renewed and says so."""
        lol = self.fake(status=429, headers={'x-ratelimit-limit': '500, 500;w=86400', 'x-ratelimit-remaining': '0',
                                             'x-ratelimit-reset': '7200'})
        base = self.engine(lol, poll=10, always=True, extra={'TPA_AIR_COOLDOWN_SECONDS': '1'})
        self.frame(base)
        status = self.until(lambda: (s := json.loads(get(base + '/status')[2]))['lastError'] and s)
        self.assertTrue(status['notice'].startswith('ADSB.lol daily limit reached · back at '), status['notice'])
        self.assertTrue(status['sources']['ADSB.lol']['allowanceUsedUp'])
        self.assertGreater(status['sources']['ADSB.lol']['pausedForSeconds'], 7000)
        for _ in range(8):
            self.frame(base)
            time.sleep(1)
        self.assertEqual(len(lol.requests), 1)

    def test_0_8_0_flyitaly_monthly_budget_sets_the_pace_and_is_remembered(self):
        """300,000 a month, 5% kept spare, spread over what is left of the month; counted on disk."""
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        fly, lol = self.fake(), self.fake()
        extra = {'TPA_AIR_FLY_MONTHLY': '1000', 'TPA_AIR_DATA_DIR': str(folder), 'TPA_AIR_STANDING_URL': 'http://127.0.0.1:9/none.tgz'}
        base = self.fly_engine(fly, lol, extra=extra)
        self.until(lambda: self.frame(base)['entities'])
        fly_status = json.loads(get(base + '/status')[2])['sources']['FlyItalyADSB']
        self.assertEqual(fly_status['monthlyBudget'], 950)
        self.assertGreater(fly_status['pollingEverySeconds'], 100)          # 950 a month: very slow, as it must be
        time.sleep(2)
        self.assertEqual(len(fly.requests), 2)                               # no second round yet
        saved = json.loads((folder / 'flyitaly-budget.json').read_text())
        self.assertEqual(saved['used'], 2)
        again = self.fly_engine(self.fake(), self.fake(), extra=extra)       # after a restart it still knows
        self.assertEqual(json.loads(get(again + '/status')[2])['sources']['FlyItalyADSB']['usedThisMonth'], 2)

    def test_0_16_0_quiet_time_refresh_keeps_positions_fresh(self):
        """0.16.0 (Rob 3 Dec 15:30: a visitor after a quiet spell saw planes hang, then slide and swing round): while nobody
        watches, the UK circles are still refreshed every IDLE_FRESH_SECONDS from FlyItalyADSB (never the backup), and the
        first visitor gets a fresh round straight away. (Refresh shrunk to 2 s for the test.)"""
        fly, lol = self.fake(), self.fake()
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_IDLE_FRESH_SECONDS': '2',
                                                'TPA_AIR_FLY_POLL_SECONDS': '30'})
        self.until(lambda: len(fly.requests) >= 4, timeout=8)               # two quiet rounds of two circles, nobody watching
        self.assertEqual(len(lol.requests), 0)
        status = json.loads(get(base + '/status')[2])['sources']['FlyItalyADSB']
        self.assertEqual(status['quietRefreshSeconds'], 2)
        self.assertTrue(self.frame(base)['entities'])                        # the first visitor sees planes at once

    def test_0_17_0_steady_asks_all_day_watched_or_not(self):
        """0.17.0 (Rob 5 Dec 13:03: the map looked bad for the first minute after a quiet spell): STEADY - FlyItalyADSB is
        asked at its even pace whether anyone watches or not (never the backup), so a new visitor joins planes already being
        followed. (Pace 2 s for the test.)"""
        fly, lol = self.fake(), self.fake()
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_STEADY': '1',
                                                'TPA_AIR_FLY_POLL_SECONDS': '2'})
        self.until(lambda: len(fly.requests) >= 6, timeout=10)              # three rounds of two circles, nobody watching
        self.assertEqual(len(lol.requests), 0)
        status = json.loads(get(base + '/status')[2])['sources']['FlyItalyADSB']
        self.assertTrue(status['steady'])
        self.assertEqual(status['quietRefreshSeconds'], 0)
        self.assertEqual(status['pollingEverySeconds'], 2)

    def test_0_17_0_recent_reports_sent_when_asked(self):
        """0.17.0: asked with recent=1 (a page just opened), each plane comes with its own reports of the last minute or so
        before this one, oldest first, with speed and heading; without it, nothing extra."""
        plane = {'hex': '4cb777', 'flight': 'EZY77', 't': 'A320', 'alt_baro': 9000, 'gs': 250, 'track': 90,
                 'lat': 53.85, 'lon': -0.50, 'seen_pos': 0}
        fly, lol = self.fake(aircraft=[dict(plane)]), self.fake(aircraft=[])
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000', 'TPA_AIR_STEADY': '1',
                                                'TPA_AIR_FLY_POLL_SECONDS': '2'})
        self.until(lambda: len(fly.requests) >= 2, timeout=8)
        for step in (1, 2):
            time.sleep(2.5)
            fly.aircraft = [dict(plane, lon=-0.50 + 0.01 * step)]
        n = len(fly.requests)
        self.until(lambda: len(fly.requests) >= n + 2, timeout=8)
        time.sleep(0.5)
        e = self.until(lambda: next((e for e in self.frame(base, BEVERLEY_VIEW + '&recent=1')['entities']
                                     if e['id'] == 'air:4cb777' and len(e.get('recent') or []) >= 2), None), timeout=8)
        rec = e['recent']
        self.assertTrue(all(len(r) == 5 for r in rec))
        times = [r[0] for r in rec]
        self.assertEqual(times, sorted(times), 'oldest first')
        self.assertLess(times[-1], Date_ms(e['observedAt']), 'all before this report')
        self.assertAlmostEqual(rec[0][1], -0.50, places=3)
        self.assertAlmostEqual(rec[0][3], round(250 * 0.514444, 1), places=0)
        self.assertEqual(rec[0][4], 90)
        plain = next(e for e in self.frame(base)['entities'] if e['id'] == 'air:4cb777')
        self.assertNotIn('recent', plain, 'only when asked')

    def test_0_16_0_no_quiet_refresh_unless_switched_on(self):
        """Off by default against the test supplier (and with TPA_AIR_IDLE_FRESH_SECONDS=0 on a server)."""
        fly, lol = self.fake(), self.fake()
        self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '100000000'})
        time.sleep(3)
        self.assertEqual(len(fly.requests), 0)

    def test_0_16_0_pace_follows_how_much_planes_are_watched(self):
        """0.16.0 (Rob 3 Dec 15:24, "has planes ALWAYS been 20 seconds"): the pace comes from the share of the month planes are
        really watched (counted on disk with the budget), not from watching around the clock. Watched a quarter of the time
        -> roughly four times quicker than spreading the budget over every second; never more than the budget."""
        import calendar, math
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        now = time.time(); t = time.gmtime(now)
        start = calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, 0))
        end = calendar.timegm((t.tm_year + (t.tm_mon == 12), t.tm_mon % 12 + 1, 1, 0, 0, 0, 0, 0, 0))
        since = now - 10 * 3600                                              # counted for 10 hours, watched for 2.5 of them
        (folder / 'flyitaly-budget.json').write_text(json.dumps({'month': f'{t.tm_year:04d}-{t.tm_mon:02d}', 'used': 100,
                                                                 'watched': 9000, 'since': max(start, since)}))
        fly, lol = self.fake(), self.fake()
        base = self.fly_engine(fly, lol, extra={'TPA_AIR_FLY_MONTHLY': '20000', 'TPA_AIR_DATA_DIR': str(folder),
                                                'TPA_AIR_STANDING_URL': 'http://127.0.0.1:9/none.tgz'})
        status = json.loads(get(base + '/status')[2])['sources']['FlyItalyADSB']
        elapsed = now - max(start, since)
        share = 1.0 if elapsed < 6 * 3600 else min(1.0, 9000 / elapsed * 1.05 + 0.02)
        self.assertAlmostEqual(status['watchedShare'], share, delta=0.01)
        rest = end - now
        expected = math.ceil(2 * rest * share / (19000 - 100))
        self.assertLessEqual(abs(status['pollingEverySeconds'] - expected), 2)
        if share < 1:
            self.assertLess(status['pollingEverySeconds'], math.ceil(2 * rest / (19000 - 100)) * 0.5)

    def test_0_16_0_old_budget_file_gets_a_watched_time_estimate(self):
        """A budget file from before 0.16.0 (month and used only): the watched time is estimated from the requests used at the
        old even pace, so the pace does not jump on install."""
        import calendar
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        t = time.gmtime()
        (folder / 'flyitaly-budget.json').write_text(json.dumps({'month': f'{t.tm_year:04d}-{t.tm_mon:02d}', 'used': 500}))
        fly, lol = self.fake(), self.fake()
        extra = {'TPA_AIR_FLY_MONTHLY': '20000', 'TPA_AIR_DATA_DIR': str(folder), 'TPA_AIR_STANDING_URL': 'http://127.0.0.1:9/none.tgz'}
        base = self.fly_engine(fly, lol, extra=extra)
        self.until(lambda: self.frame(base)['entities'])
        saved = json.loads((folder / 'flyitaly-budget.json').read_text())
        start = calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, 0))
        self.assertEqual(saved['since'], start)
        self.assertGreater(saved['watched'], 0)
        self.assertLessEqual(saved['watched'], time.time() - start + 5)

    def test_0_7_0_normal_pace_is_every_30_seconds(self):
        fake = self.fake()
        base = self.engine(fake, poll=None)
        self.assertEqual(json.loads(get(f'{base}/status')[2])['pollSeconds'], 30)

    def test_0_7_0_after_slow_down_comes_back_slower_then_speeds_up_when_calm(self):
        """0.7.0: after a "slow down" the engine pauses, then asks at a slower pace; after a calm spell it steps
        back to the normal pace. (Times shrunk for the test: pause 2 s, slower pace 3 s, calm 8 s, normal 1 s.)"""
        fake = self.fake(status=429)
        base = self.engine(fake, poll=1, always=True, extra={'TPA_AIR_COOLDOWN_SECONDS': '2', 'TPA_AIR_SLOW_SECONDS': '3,6',
                                                                'TPA_AIR_CALM_SECONDS': '8'})
        self.frame(base)
        status = self.until(lambda: (s := json.loads(get(base + '/status')[2]))['lastError'] and s)
        self.assertEqual(status['slowLevel'], 1)
        self.assertEqual(len(fake.requests), 1)        # the second UK circle is not asked for after a "slow down"
        fake.status = 200
        rounds = []                                    # time of each successful round (first circle)
        t0 = time.time()
        seen = 1
        while time.time() - t0 < 16:
            self.frame(base)
            if len(fake.requests) > seen:              # a new round (its two circles arrive together)
                if not rounds or time.time() - t0 - rounds[-1] > 0.5:
                    rounds.append(time.time() - t0)
                seen = len(fake.requests)
            time.sleep(0.1)
        self.assertGreaterEqual(rounds[0], 1.5, rounds)                 # waited out the pause
        gaps = [b - a for a, b in zip(rounds, rounds[1:])]
        self.assertGreaterEqual(gaps[0], 2.5, (rounds, gaps))           # slower pace first
        self.assertTrue(any(g < 2.0 for g in gaps[-3:]), (rounds, gaps))  # back to normal once calm
        status = json.loads(get(base + '/status')[2])
        self.assertEqual(status['slowLevel'], 0)

    def test_0_7_0_slow_down_twice_pauses_longer_and_honours_retry_after(self):
        fake = self.fake(status=429, retry_after=600)
        base = self.engine(fake, poll=10)
        self.frame(base)
        status = self.until(lambda: (s := json.loads(get(base + '/status')[2]))['lastError'] and s)
        self.assertEqual(status['notice'], 'ADSB.lol asked us to slow down · paused 10 min')

    def test_aircraft_in_view_labels_and_rules(self):
        fake = self.fake()
        base = self.engine(fake)
        frame = self.until(lambda: (f := self.frame(base))['entities'] and f)
        self.assertEqual((frame['component'], frame['contractVersion'], frame['health']), ('air', '1.0', 'ready'))
        self.assertIn('ADSB.lol', frame['attribution'])
        by_id = {e['id']: e for e in frame['entities']}
        self.assertEqual(set(by_id), {'air:4ca1b2', 'air:406f01', 'air:400abc', 'air:43c111', 'air:4ca999'})
        self.assertEqual(by_id['air:4ca1b2']['label'], 'RYR12AB · EI-ABC')   # 0.5.8: who the plane is; height etc. in the box
        self.assertEqual(by_id['air:406f01']['label'], 'G-HULL')
        self.assertEqual(by_id['air:400abc']['label'], 'EZY9XY · G-EZAA')
        self.assertEqual(by_id['air:4ca1b2']['position']['headingDeg'], 135.5)
        self.assertIsNone(by_id['air:400abc']['position']['headingDeg'])
        self.assertEqual(by_id['air:4ca1b2']['quality'], 'observed')
        self.assertEqual(by_id['air:43c111']['quality'], 'stale')            # 45 s since last position
        self.assertEqual(by_id['air:4ca999']['label'], '4CA999')  # 0.11.0: a "callsign" with < > is no callsign (was plain text; HQ never renders it as HTML)
        # One circle covering the view, within ADSB.lol's 250 nm limit.
        self.assertEqual(len(fake.requests), 1)
        lat, lon, r = re.match(r'^/v2/point/([-0-9.]+)/([-0-9.]+)/(\d+)$', fake.requests[0]['path']).groups()
        self.assertAlmostEqual(float(lat), 53.85, places=2)
        self.assertTrue(25 <= int(r) <= 250)
        self.assertIn('TPA-Air-Engine', fake.requests[0]['ua'])

    def test_zoomed_out_asks_to_zoom_in(self):
        fake = self.fake()
        base = self.engine(fake)
        frame = self.frame(base, 'west=-10&south=49&east=2&north=60')
        self.assertEqual((frame['notice'], frame['entities']), ('Zoom in to see aircraft', []))
        time.sleep(1)
        self.assertEqual(fake.requests, [])

    def test_one_request_per_poll_however_many_viewers(self):
        fake = self.fake()
        base = self.engine(fake, poll=30)
        self.until(lambda: self.frame(base)['entities'])
        for _ in range(20):
            self.frame(base)
            time.sleep(0.05)
        self.assertEqual(len(fake.requests), 1)

    def test_new_area_loads_quickly(self):
        fake = self.fake()
        base = self.engine(fake, poll=60)
        self.until(lambda: self.frame(base)['entities'])
        edinburgh = 'west=-3.4&south=55.85&east=-3.0&north=56.05'
        self.until(lambda: any(e['id'] == 'air:4ca555' for e in self.frame(base, edinburgh)['entities']), timeout=12)
        self.assertEqual(len(fake.requests), 2)

    def test_server_asks_for_all_of_britain_however_many_places_are_watched(self):
        """0.4.0 (3 Nov load tests: ADSB.lol answered 429 "slow down"). On the server (always on) the engine asks for
        the whole of the UK in two fixed circles each round, and every viewer is served from that - viewers in
        twelve different cities no longer mean a request every few seconds."""
        fake = self.fake()
        base = self.engine(fake, poll=10, always=True)
        self.until(lambda: self.frame(base) and len(fake.requests) >= 2)   # 0.7.0: only once a visitor looks
        views = ['west=-0.2&south=51.45&east=0.0&north=51.55', 'west=-3.4&south=55.85&east=-3.0&north=56.05',
                 'west=-2.35&south=53.40&east=-2.15&north=53.52', 'west=-5.6&south=50.05&east=-5.4&north=50.15',
                 'west=-1.3&south=60.1&east=-1.0&north=60.3', 'west=-6.0&south=54.55&east=-5.8&north=54.65']
        t0 = time.time()
        while time.time() - t0 < 8:
            for q in views:
                self.frame(base, q)
            time.sleep(0.3)
        circles = {re.match(r'^/v2/point/([-0-9.]+)/([-0-9.]+)/(\d+)$', r['path']).groups() for r in fake.requests}
        self.assertEqual(len(circles), 2, circles)                         # always the same two circles
        self.assertLessEqual(len(fake.requests), 6, len(fake.requests))    # 2 per round, rounds every 10 s
        self.assertTrue(any(e['id'] == 'air:4ca555' for e in self.frame(base, views[1])['entities']))   # Edinburgh's plane

    def test_slow_down_request_pauses_five_minutes(self):
        fake = self.fake(status=429)
        base = self.engine(fake, poll=10)
        self.frame(base)
        status = self.until(lambda: (s := json.loads(get(base + '/status')[2]))['lastError'] and s)
        self.assertEqual(status['notice'], 'ADSB.lol asked us to slow down · paused 5 min')
        for _ in range(12):  # keep viewing for 12+ seconds: no further requests during the pause
            self.frame(base)
            time.sleep(1.1)
        self.assertEqual(len(fake.requests), 1)

    def test_stops_when_nobody_is_looking(self):
        fake = self.fake()
        base = self.engine(fake, poll=10, demand=5)
        self.until(lambda: self.frame(base)['entities'])
        time.sleep(17)
        self.assertEqual(len(fake.requests), 1)


def standing_archive(folder: Path, more_airports: str = '') -> Path:
    """A tiny copy of Virtual Radar Server's standing data, laid out as GitHub's download is."""
    import tarfile
    files = {'airlines/schema-01/airlines.csv': '\ufeffCode,Name,ICAO,IATA,PositioningFlightPattern,CharterFlightPattern\nFR,Ryanair,RYR,FR,,\nU2,easyJet,EZY,U2,,\n',
             'airports/schema-01/E/EG.csv': '\ufeffCode,Name,ICAO,IATA,Location,CountryISO2,Latitude,Longitude,AltitudeFeet\n'
                                            'EGNM,Leeds Bradford Airport,EGNM,LBA,Leeds,GB,53.865,-1.66,681\n'
                                            'EGKK,London Gatwick Airport,EGKK,LGW,London,GB,51.148,-0.190,202\n' + more_airports,
             'airports/schema-01/L/LE.csv': '\ufeffCode,Name,ICAO,IATA,Location,CountryISO2,Latitude,Longitude,AltitudeFeet\n'
                                            'LEMG,Malaga Airport,LEMG,AGP,Malaga,ES,36.67,-4.49,53\n',
             'airports/schema-01/L/LG.csv': '\ufeffCode,Name,ICAO,IATA,Location,CountryISO2,Latitude,Longitude,AltitudeFeet\n'
                                            'LGKR,Corfu Airport,LGKR,CFU,Kerkyra,GR,39.60,19.91,6\n',
             'routes/schema-01/E/EZY-all.csv': '\ufeffCallsign,Code,Number,AirlineCode,AirportCodes\nEZY9XY,EZY,9XY,EZY,EGKK-LGKR\nEZY1TO,EZY,1TO,EZY,EGNM-LEMG\nEZY2LD,EZY,2LD,EZY,LEMG-EGNM\n',
             'routes/schema-01/R/RYR-all.csv': '\ufeffCallsign,Code,Number,AirlineCode,AirportCodes\nRYR12AB,RYR,12AB,RYR,EGNM-LEMG\n',
             'aircraft/schema-01/4/4C/4CA.csv': '\ufeffICAO,Registration,ModelICAO,Manufacturer,Model,ManufacturerAndModel,IsPrivateOperator,Operator,AirlineCode,SerialNumber,YearBuilt\n'
                                               '4CA1B2,EI-ABC,B738,Boeing,737-8AS,Boeing 737-8AS,0,Ryanair,RYR,1,2015\n'
                                               '406F01,G-HULL,C172,Cessna,172S,Cessna 172S Skyhawk,1,Private,,2,2001\n'}
    out = folder / 'sd.tgz'
    with tarfile.open(out, 'w:gz') as tar:
        for name, text in files.items():
            raw = text.encode('utf-8')
            info = tarfile.TarInfo('standing-data-main/' + name); info.size = len(raw)
            import io
            tar.addfile(info, io.BytesIO(raw))
    return out


class PlaneDetails(AirEngine):
    """0.5.0 (owner 4 Nov 22:51, planes sign-off: "we need more plane info when clicked")."""
    locals().update({n: None for n in dir(AirEngine) if n.startswith('test_')})

    def test_0_14_1_fast_jets_land_only_at_military_airfields(self):
        """0.14.1 (Rob 3 Dec 11:26, Typhoon WTN10 low over Morecambe Bay boxed "Coming in to land at Barrow-in-Furness Barrow
        Walney Island": "Typhoons dont land at normal airports"). A military fast jet coming down low near an ordinary
        airport is neither said to be landing there nor eased to a stop on its runway by the map; at a military airfield or
        BAE Warton it still is. Airliners are unchanged."""
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        archive = standing_archive(folder, 'EGNL,Barrow Walney Island Airport,EGNL,BWF,Barrow-in-Furness,GB,54.131199,-3.263670,173\n'
                                           'EGNO,Warton Airport,EGNO,WRT,Warton,GB,53.745098,-2.883060,55\n'
                                           'EGXC,RAF Coningsby,EGXC,QCY,Coningsby,GB,53.092999,-0.166014,25\n').read_bytes()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header('Content-Length', str(len(archive))); self.end_headers(); self.wfile.write(archive)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), H); self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        jets = [{'hex': '43c501', 'flight': 'WTN10', 'r': 'ZJ938', 't': 'EUFI', 'dbFlags': 1, 'alt_baro': 2100, 'baro_rate': -2336,
                 'gs': 310, 'track': 0, 'lat': 54.06, 'lon': -3.255, 'seen_pos': 1, 'nav_modes': ['approach']},   # Walney ahead
                {'hex': '43c502', 'flight': 'WTN11', 't': 'EUFI', 'dbFlags': 1, 'alt_baro': 2000, 'baro_rate': -800,
                 'gs': 160, 'track': 0, 'lat': 53.70, 'lon': -2.883, 'seen_pos': 1, 'nav_modes': ['approach']},   # into BAE Warton
                {'hex': '43c503', 'flight': 'TYPHN1', 't': 'EUFI', 'dbFlags': 1, 'alt_baro': 1800, 'baro_rate': -900,
                 'gs': 150, 'track': 0, 'lat': 53.06, 'lon': -0.166, 'seen_pos': 1, 'nav_modes': ['approach']},   # into RAF Coningsby
                {'hex': '4ca8a1', 'flight': 'LOG21', 't': 'SF34', 'alt_baro': 2000, 'baro_rate': -700,
                 'gs': 130, 'track': 0, 'lat': 54.08, 'lon': -3.264, 'seen_pos': 1, 'nav_modes': ['autopilot', 'approach']},   # Saab 340 into Walney
                # 0.14.3 (Rob 11:47-11:48, Apache UGLY50 over Salisbury Plain "Coming in to land at Upavon"): a helicopter low and
                # coming down near an airfield, with no route and no approach mode, has not told us it is landing
                {'hex': '43c953', 'flight': 'UGLY50', 't': 'H64', 'dbFlags': 1, 'category': 'A7', 'alt_baro': 800, 'baro_rate': -500,
                 'gs': 97, 'track': 0, 'lat': 54.09, 'lon': -3.25, 'seen_pos': 1}]
        os.environ['TPA_AIR_STANDING_URL'] = f'http://127.0.0.1:{srv.server_address[1]}/sd.tgz'
        os.environ['TPA_AIR_DATA_DIR'] = str(folder / 'data'); (folder / 'data').mkdir()
        try:
            base = self.engine(self.fake(aircraft=AIRCRAFT + jets), always=True, poll=10)
        finally:
            del os.environ['TPA_AIR_STANDING_URL'], os.environ['TPA_AIR_DATA_DIR']
        self.until(lambda: json.loads(get(f'{base}/status')[2])['standingData']['ready'])
        bay = 'west=-3.6&south=53.0&east=-0.1&north=54.3'
        doing = lambda i: json.loads(get(f'{base}/details?id=air:{i}')[2]).get('doing', '')  # noqa: E731
        self.until(lambda: self.frame(base, bay)['entities'] and doing('4ca8a1').startswith('Coming in to land'), timeout=20)
        self.assertEqual(doing('43c501'), 'Descending through 2,100 ft', 'no "landing at Walney" for a Typhoon')
        self.assertTrue(doing('43c502').startswith('Coming in to land at Warton'), doing('43c502'))
        self.assertTrue(doing('43c503').startswith('Coming in to land at RAF Coningsby') or
                        doing('43c503').startswith('Coming in to land at Coningsby'), doing('43c503'))
        self.assertTrue(doing('4ca8a1').startswith('Coming in to land at Barrow'), doing('4ca8a1'))
        # the map: a fresh round of reports after the airfields are known (landing plans are made as reports arrive)
        moves = self.until(lambda: (m := {e['id']: e.get('motion', {}) for e in self.frame(base, bay)['entities']})
                           and m.get('air:4ca8a1', {}).get('mode') == 'path' and m, timeout=25)
        self.assertEqual(moves['air:43c501']['mode'], 'heading', 'the Typhoon flies on, not stopped on Walney\'s runway')
        self.assertEqual(moves['air:43c502']['mode'], 'path', 'into Warton: eased to a stop as before')
        self.assertEqual(moves['air:43c953']['mode'], 'heading', '0.14.3: the Apache carries on, not stopped on a runway')
        self.assertEqual(doing('43c953'), 'Flying low, below 1,000 ft')
        rows = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:43c953')[2])['rows']}
        self.assertEqual(rows['Height'], 'Below 1,000 ft · descending')

    def test_clicked_plane_shows_airline_route_aircraft_and_flight(self):
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        archive = standing_archive(folder).read_bytes()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header('Content-Length', str(len(archive))); self.end_headers(); self.wfile.write(archive)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), H); self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        os.environ['TPA_AIR_STANDING_URL'] = f'http://127.0.0.1:{srv.server_address[1]}/sd.tgz'
        os.environ['TPA_AIR_DATA_DIR'] = str(folder / 'data'); (folder / 'data').mkdir()
        try:
            base = self.engine(self.fake(), always=True)
        finally:
            del os.environ['TPA_AIR_STANDING_URL'], os.environ['TPA_AIR_DATA_DIR']
        self.until(lambda: json.loads(get(f'{base}/status')[2])['standingData']['ready'])
        self.until(lambda: self.frame(base) and json.loads(get(f'{base}/details?id=air:4ca1b2')[2])['rows'])   # 0.7.0: a visitor looks first
        d = json.loads(get(f'{base}/details?id=air:4ca1b2')[2])
        rows = {r['label']: r['value'] for r in d['rows']}
        self.assertEqual(rows['Emergency'], 'General emergency (squawking 7700)')
        self.assertEqual(rows['Airline'], 'Ryanair')
        self.assertEqual(rows['Flight'], 'FR 12AB (RYR12AB)')
        self.assertEqual(rows['From'], 'Leeds Bradford (LBA)')
        self.assertEqual(rows['To'], 'Malaga (AGP)')
        self.assertEqual(rows['Aircraft'], 'Boeing 737-800')          # ADSB.lol's own name, out of capitals
        self.assertNotIn('Operator', rows)                             # same as the airline: not repeated
        self.assertEqual(rows['Registration'], 'EI-ABC')
        self.assertEqual(rows['Built'], '2015')
        self.assertEqual(rows['Height'], '36,000 ft · descending 1,600 ft/min')
        self.assertEqual(rows['Heading'], 'south-east (136°)')
        self.assertIn('usually flies', d['note'])
        # owner 23:36: TOM4MJ landed at Manchester but the box said Gatwick to Corfu. A route the plane is nowhere near is not shown
        wrong = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:400abc')[2])['rows']}
        self.assertEqual(wrong['Airline'], 'easyJet')
        self.assertNotIn('From', wrong); self.assertNotIn('To', wrong)
        light = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:406f01')[2])['rows']}
        self.assertEqual(light['Aircraft'], 'Cessna 172S Skyhawk')   # from the standing data when ADSB.lol has no name
        self.assertEqual(light['Operator'], 'Private')
        self.assertEqual(light['Height'], '2,500 ft · level')
        self.assertIn('no longer', json.loads(get(f'{base}/details?id=air:abcdef')[2])['note'])

    def test_0_6_0_a_sentence_what_it_is_doing_progress_and_more_details(self):
        """0.6.0 (owner 10 Nov 21:24: all five ideas; "dedicated plane enthusiasts ... information available by click, but
        not all at once, so the casual map user isnt overwhelmed"). A sentence, what it is doing and how far along it is
        for everyone; the enthusiasts' rows are marked 'more' (behind "More details" in the box)."""
        base = self.with_standing()
        d = json.loads(get(f'{base}/details?id=air:4ca1b2')[2])
        # 0.6.6 (owner 11 Nov 01:04: "it just looked strange that it hadn't set off from liverpool but was reporting it did"):
        # the usual route is said as usual, unless the plane is plainly on it (just taken off from / landing at its airports)
        self.assertEqual(d['summary'], 'This is Ryanair flight FR12AB, which usually flies from Leeds Bradford to Malaga.')
        self.assertEqual(d['doing'], 'Descending through 36,000 ft')
        self.assertRegex(d['progress'], r'^Just set off: \d+ miles flown, [\d,]+ to go$')
        simple = [r['label'] for r in d['rows'] if not r.get('more')]
        more = {r['label']: r['value'] for r in d['rows'] if r.get('more')}
        self.assertEqual(simple, ['Emergency', 'Aircraft', 'Kind'])             # an emergency is never tucked away
        self.assertEqual({r['label']: r['value'] for r in d['rows']}['Kind'], 'Airliner')   # 0.6.2: for everyone
        for label in ('Airline', 'Flight', 'From', 'To', 'Registration', 'Built', 'Height', 'Heading', 'Squawk',
                      'ICAO code', 'Kind code', 'Last report'):
            self.assertIn(label, more)
        self.assertEqual(more['ICAO code'], '4CA1B2')
        self.assertEqual(more['Kind code'], 'A3 (large aircraft)')
        # 0.6.2 (owner 22:32): type code, manufacturer, airspeed, selected height, how the position was found
        self.assertEqual(more['Kind from'], 'From its type code')
        self.assertEqual(more['Type code'], 'B738')
        self.assertEqual(more['Manufacturer'], 'Boeing')
        self.assertEqual(more['Airspeed'], '281 knots IAS · 452 knots TAS')
        self.assertEqual(more['Selected height'], '35,000 ft (set on the autopilot)')
        self.assertEqual(more['Position from'], "The plane's own GPS (ADS-B)")
        self.assertNotIn('Privacy', more)
        self.assertRegex(more['Last report'], r'^\d+ seconds? ago$')
        up = json.loads(get(f'{base}/details?id=air:4ca4b1')[2])
        self.assertEqual(up['doing'], 'Just taken off from Leeds Bradford')
        self.assertEqual(up['summary'], 'This is easyJet flight U21TO, from Leeds Bradford to Malaga.')   # seen taking off from it
        self.assertEqual({r['label']: r['value'] for r in up['rows']}['Speed'], '184 mph · 160 knots')
        down = json.loads(get(f'{base}/details?id=air:4ca4b2')[2])
        self.assertEqual(down['doing'], 'Coming in to land at Leeds Bradford')
        light = json.loads(get(f'{base}/details?id=air:406f01')[2])
        self.assertEqual(light['summary'], 'This is a Cessna 172S Skyhawk (G-HULL).')
        self.assertEqual(light['doing'], 'Flying level at 2,500 ft')
        self.assertNotIn('progress', light)                                    # no route known: no progress line
        ground = json.loads(get(f'{base}/details?id=air:400abc')[2])
        self.assertEqual(ground['doing'], 'On the ground')
        self.assertNotIn('progress', ground)

    def test_0_6_1_plane_kinds_for_the_map_icon_and_the_box(self):
        """0.6.1: each plane's kind, from the military flag, what kind it says it is (ADS-B category), its type code and,
        for cargo, its airline. The map icon gets it as 'variant', the box as 'picture' plus a Kind row (in More details).
        Nothing to go on: no kind, never a guess."""
        base = self.engine(self.fake(), always=True)
        view = 'west=-1.60&south=53.40&east=-0.95&north=53.80'
        self.until(lambda: len(self.frame(base, view)['entities']) >= 17)
        kinds = {e['id']: e.get('variant') for e in self.frame(base, view)['entities']}
        want = {'air:43c222': 'mil-transport', 'air:4ca5c1': 'cargo', 'air:4ca5c2': 'ambulance',
                'air:43c301': 'mil-fighter', 'air:43c302': 'mil-tanker', 'air:43c303': 'mil-helicopter', 'air:43c304': 'mil-surveillance',
                'air:43c305': 'military', 'air:4ca6d1': 'police', 'air:4ca6d2': 'coastguard', 'air:4ca6d3': 'police-plane', 'air:4ca5c3': 'turboprop',
                'air:4ca5c4': 'bizjet', 'air:4ca5c5': 'widebody', 'air:4ca5c6': 'glider', 'air:4ca5c7': 'balloon', 'air:4ca5c8': None}
        self.assertEqual({k: kinds.get(k) for k in want}, want)
        self.assertEqual(self.frame(base)['entities'][0]['id'][:4], 'air:')
        beverley = {e['id']: e.get('variant') for e in self.frame(base)['entities']}
        self.assertEqual(beverley['air:4ca1b2'], 'airliner')         # B738
        self.assertEqual(beverley['air:406f01'], 'light')            # C172
        for ident, picture, words in (('43c222', 'mil-transport', 'Military transport (from the aircraft database and its type code)'),
                                      ('43c305', 'military', 'Military (from the aircraft database)'),
                                      ('4ca5c1', 'cargo', 'Cargo plane (cargo airline)'),
                                      ('4ca5c2', 'ambulance', 'Air ambulance (from its callsign)'),
                                      ('4ca6d1', 'police', 'Police (from its callsign)'),
                                      ('4ca6d2', 'coastguard', 'Coastguard (from its callsign)'),
                                      ('43c303', 'mil-helicopter', 'Military helicopter (from the aircraft database and its type code)'),
                                      ('4ca5c5', 'widebody', 'Large airliner (from its type code)'),
                                      ('4ca5c7', 'balloon', 'Balloon (from what it reports)'),
                                      ('4ca6d3', 'police-plane', 'Police plane (from its callsign)')):
            d = json.loads(get(f'{base}/details?id=air:{ident}')[2])
            self.assertEqual(d.get('picture'), picture, ident)
            rows = {r['label']: r['value'] for r in d['rows']}
            self.assertEqual(f"{rows['Kind']} ({rows['Kind from'][0].lower()}{rows['Kind from'][1:]})", words)
        # 0.6.2 (owner 22:32 "hide them ... for regular users, the admin/dev page should show them"): marked, for the page to leave out
        ents = {e['id']: e for e in self.frame(base, view)['entities']}
        self.assertTrue(ents['air:4ca5c9'].get('private'))
        self.assertNotIn('private', ents['air:4ca5c4'])
        secret = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:4ca5c9')[2])['rows']}
        self.assertEqual(secret['Position from'], 'Worked out by ground stations (MLAT)')
        self.assertIn('shown on this page only', secret['Privacy'])
        odd = json.loads(get(f'{base}/details?id=air:4ca5c8')[2])
        self.assertNotIn('picture', odd)
        self.assertEqual({r['label']: r['value'] for r in odd['rows']}['Kind'], 'Not known')

    def with_standing(self):
        folder = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, folder, True)
        archive = standing_archive(folder).read_bytes()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header('Content-Length', str(len(archive))); self.end_headers(); self.wfile.write(archive)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(('127.0.0.1', 0), H); self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        os.environ['TPA_AIR_STANDING_URL'] = f'http://127.0.0.1:{srv.server_address[1]}/sd.tgz'
        os.environ['TPA_AIR_DATA_DIR'] = str(folder / 'data'); (folder / 'data').mkdir()
        try:
            base = self.engine(self.fake(), always=True)
        finally:
            del os.environ['TPA_AIR_STANDING_URL'], os.environ['TPA_AIR_DATA_DIR']
        self.until(lambda: json.loads(get(f'{base}/status')[2])['standingData']['ready'])
        self.until(lambda: self.frame(base) and json.loads(get(f'{base}/details?id=air:4ca1b2')[2])['rows'])   # 0.7.0: a visitor looks first
        return base

    def test_landing_plane_never_overshoots_and_has_no_minus_height(self):
        """Owner 4 Nov 23:21 (Newcastle): "landed at -350ft" (the height planes send is set for standard air pressure, so near
        the ground it can read below zero), "then after a second reversed a bit up the runway" (the map carried it on at
        landing speed while it braked, then pulled it back). Near the ground the map now eases planes to a stop over a
        short time, so it falls a little behind and catches up forwards instead; heights near the ground are shown honestly."""
        base = self.engine(self.fake(), always=True)
        view = 'west=-2.0&south=54.9&east=-1.4&north=55.2'
        by = self.until(lambda: {e['id']: e for e in self.frame(base, view)['entities']} if len(self.frame(base, view)['entities']) >= 2 else None)
        m = by['air:4ca322']['motion']                                  # braking down the runway at 60 knots
        self.assertIs(m['slowToStop'], True)
        self.assertLessEqual(m['maxSeconds'], 12)
        # owner 23:28: "it keeps stopping for a couple of seconds under 1000ft" - still in the air: carried on steadily
        self.assertNotIn('slowToStop', by['air:4ca321']['motion'])
        self.assertEqual(by['air:4ca321']['motion']['maxSeconds'], 60)
        self.assertEqual(by['air:4ca321']['label'], 'LAND1')
        rows = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:4ca321')[2])['rows']}
        self.assertEqual(rows['Height'], 'Below 1,000 ft · descending')   # 0.14.3: it has not told us it is landing
        self.assertEqual(by['air:4ca322']['label'], 'ROLL1')
        rows = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:4ca322')[2])['rows']}
        self.assertEqual(rows['Height'], 'On the ground')
        self.assertEqual(rows['Speed'], '69 mph · 60 knots')                  # moving along the runway: speed still shown

    def test_plane_missing_from_one_answer_does_not_vanish(self):
        """Owner 4 Nov 23:44: a plane "vanished then reappeared a couple of times on the runway" ("straight down the
        runway"). ADSB.lol leaves out a plane it has nothing fresh for; it must stay (fading as usual) for up to 90 s."""
        import importlib.util
        spec = importlib.util.spec_from_file_location('air_engine_unit', ENGINE)
        air = importlib.util.module_from_spec(spec); spec.loader.exec_module(air)
        now = time.time()
        plane = {'hex': '4ca123', 'lat': 53.35, 'lon': -2.27, 'speed': 40.0, 'heading': 230.0, 'flight': 'EXS1', 'reg': '', 'type': 'B738',
                 'ground': True, 'alt': None, 'reported': now - 5}
        answers = [[plane], [], [], []]
        air.fetch_part = lambda circle, src='lol': (10, answers[0] if circle == air.NATIONAL[0] else [])
        air.fetch_national()
        answers.pop(0)
        air.fetch_national()                                           # left out of the next answer
        self.assertEqual([a['hex'] for a in air.STATE['aircraft']], ['4ca123'])
        plane['reported'] = now - 95                                    # but not kept for ever
        air.fetch_national()
        self.assertEqual(air.STATE['aircraft'], [])

    def test_landing_plane_eases_to_a_stop_at_the_airport(self):
        """Owner 4 Nov 23:51, EZY29QN at Manchester: "seemed to land but not slow down, then vanished for a couple of seconds
        and returned", then "reversed quickly up the runway" - last heard low on the approach, then nothing for two
        minutes, while the map flew it on at landing speed. Now: carried on to the airport and eased to a stop just past
        the middle of the airfield, and kept there (fading) until heard again, for up to 5 minutes."""
        import importlib.util
        spec = importlib.util.spec_from_file_location('air_engine_unit2', ENGINE)
        air = importlib.util.module_from_spec(spec); spec.loader.exec_module(air)
        MAN = (53.3537, -2.2750)
        air.STANDING.update(path='x', nearFor='x', near=[MAN, (53.8650, -1.6600)])
        h = math.radians(230)
        start = (MAN[0] - 5000 * math.cos(h) / 111195, MAN[1] - 5000 * math.sin(h) / (111195 * math.cos(math.radians(MAN[0]))))
        plane = {'hex': '407837', 'lat': start[0], 'lon': start[1], 'speed': 70.0, 'heading': 230.0, 'flight': 'EZY29QN', 'reg': '', 'type': 'A21N',
                 'ground': False, 'alt': 800, 'climb': -700, 'reported': time.time()}
        # 0.14.3 (Rob 3 Dec 11:48: "Unless it has told us it is coming in to land it's best we avoid saying it is"): with no
        # route and no approach mode, nothing is planned; its own route ending at Manchester, or approach mode, tells us
        untold = dict(plane); air.route_end = lambda a: None; air.plan_landing(untold)
        self.assertIsNone(untold['landing'], 'not told: carried on, never stopped on a runway')
        by_mode = dict(plane, navModes=['approach']); air.plan_landing(by_mode)
        self.assertEqual(by_mode['landing']['mode'], 'path', 'approach mode: lands at the airfield ahead')
        air.route_end = lambda a: MAN                                              # EZY29QN's own route ends at Manchester
        air.plan_landing(plane)
        m = plane['landing']
        self.assertEqual(m['mode'], 'path'); self.assertIs(m['slowToStop'], True)
        end = m['points'][-1]
        past = ((end[1] - MAN[0]) * 111195, (end[0] - MAN[1]) * 111195 * math.cos(math.radians(MAN[0])))
        self.assertAlmostEqual(math.hypot(*past), 600, delta=60)                  # stops just past the middle of the airfield
        self.assertAlmostEqual(m['maxSeconds'], 6 * 5600 / (5 * 70), delta=0.2)    # steady, then easing to a stop exactly there
        self.assertGreater(plane['keep'], 90); self.assertLessEqual(plane['keep'], 300)
        away = dict(plane, heading=50.0); away.pop('landing'); air.plan_landing(away)
        self.assertIsNone(away['landing'])                                         # flying away from it: not landing there
        # owner 23:59, DHK457 into East Midlands: last heard at "2,200 ft" on the approach - still a landing
        higher = dict(plane, alt=2200); higher.pop('landing'); air.plan_landing(higher)
        self.assertEqual(higher['landing']['points'][-1], m['points'][-1])
        # owner 5 Nov 00:05, RYR2CF at Liverpool: last heard touching down, levelling off, already past the middle of the airfield
        past = (MAN[0] + 800 * math.cos(h) / 111195, MAN[1] + 800 * math.sin(h) / (111195 * math.cos(math.radians(MAN[0]))))
        flare = dict(plane, lat=past[0], lon=past[1], alt=300, climb=-60, speed=58.0); flare.pop('landing'); air.plan_landing(flare)
        stop = flare['landing']['points'][-1]
        run = math.hypot((stop[1] - past[0]) * 111195, (stop[0] - past[1]) * 111195 * math.cos(math.radians(MAN[0])))
        self.assertAlmostEqual(run, 58.0 ** 2 / 3, delta=30)                       # brakes to a stop, does not run to the end
        takeoff = dict(flare, climb=900); takeoff.pop('landing'); air.plan_landing(takeoff)
        self.assertIsNone(takeoff['landing'])                                      # taking off: carried on as before
        cruise = dict(plane, alt=9000); cruise.pop('landing'); air.plan_landing(cruise)
        self.assertIsNone(cruise['landing'])
        level = dict(plane, climb=0); level.pop('landing'); air.plan_landing(level)
        self.assertIsNone(level['landing'])                                        # not coming down: not landing

    def test_without_standing_data_planes_still_work(self):
        os.environ['TPA_AIR_DATA_DIR'] = ''
        try:
            base = self.engine(self.fake(), always=True)
        finally:
            del os.environ['TPA_AIR_DATA_DIR']
        self.until(lambda: self.frame(base) and json.loads(get(f'{base}/details?id=air:4ca1b2')[2])['rows'])   # 0.7.0: a visitor looks first
        rows = {r['label']: r['value'] for r in json.loads(get(f'{base}/details?id=air:4ca1b2')[2])['rows']}
        self.assertEqual(rows['Flight'], 'RYR12AB')
        self.assertEqual(rows['Aircraft'], 'Boeing 737-800')
        self.assertNotIn('From', rows)


class AirportNames(unittest.TestCase):
    """0.6.5 (owner 11 Nov 00:42, EZY58JU: "from Liverpool John Lennon to Sharm el-Sheikh Sharm El Sheikh"): the town is
    put in front only when the airport's name does not already say it, however it is spelt (hyphens, capitals)."""
    def test_town_not_repeated(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('air_engine_names', ENGINE)
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        rows = {'HESH': ('Sharm El Sheikh International Airport', 'SSH', 'Sharm el-Sheikh'),
                'EGGP': ('Liverpool John Lennon Airport', 'LPL', 'Liverpool'),
                'EGNM': ('Leeds Bradford Airport', 'LBA', 'Leeds'),
                'EGKK': ('London Gatwick Airport', 'LGW', 'London'),
                'LGKR': ('Corfu Airport', 'CFU', 'Kerkyra')}
        mod.lookup = lambda sql, args: rows.get(args[0])
        self.assertEqual(mod.airport_name('HESH'), 'Sharm El Sheikh (SSH)')
        self.assertEqual(mod.airport_name('EGGP'), 'Liverpool John Lennon (LPL)')
        self.assertEqual(mod.airport_name('EGNM'), 'Leeds Bradford (LBA)')
        self.assertEqual(mod.airport_name('EGKK'), 'London Gatwick (LGW)')
        self.assertEqual(mod.airport_name('LGKR'), 'Kerkyra Corfu (CFU)')

    def test_common_type_codes_named(self):
        """0.6.5 (same box: "Aircraft A20N"): when the plane sends no name, the commonest type codes are named."""
        import importlib.util
        spec = importlib.util.spec_from_file_location('air_engine_types', ENGINE)
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        self.assertEqual(mod.TYPE_NAMES['A20N'], 'Airbus A320neo')
        self.assertEqual(mod.TYPE_NAMES['B38M'], 'Boeing 737 MAX 8')
        self.assertEqual(mod.TYPE_NAMES['DH8D'], 'De Havilland Dash 8-400')


try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


@unittest.skipUnless(sync_playwright and (VENDOR / 'leaflet/dist/leaflet.js').is_file(),
                     'needs Chromium and a local copy of Leaflet 1.9.4 (TPA_TEST_VENDOR_DIR)')
class HQWithAircraft(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import hashlib
        cls.fake = FakeADSB()
        cls.seeded = []
        cache = Path(tempfile.gettempdir()) / 'tpa-v4-hq-icons-lan-4.0.8' / 'vendor'
        cache.mkdir(parents=True, exist_ok=True)
        for route, src in {'/assets/vendor/leaflet.js': 'leaflet/dist/leaflet.js', '/assets/vendor/leaflet.css': 'leaflet/dist/leaflet.css'}.items():
            target = cache / hashlib.sha256(route.encode()).hexdigest()
            if not target.exists():
                shutil.copyfile(VENDOR / src, target); cls.seeded.append(target)
        cls.air_port, cls.hq_port = free_port(), free_port()
        base = {k: v for k, v in os.environ.items() if k != 'TPA_HQ_FIXTURE_DIR'}
        cls.logs = [tempfile.TemporaryFile(), tempfile.TemporaryFile()]
        cls.air = start(ENGINE, dict(base, TPA_AIR_ENGINE_PORT=str(cls.air_port), TPA_AIR_POLL_SECONDS='10', TPA_AIR_TEST_URL=cls.fake.template),
                        f'http://127.0.0.1:{cls.air_port}/status', cls.logs[0])
        cls.hq = start(HQ, dict(base, TPA_HQ_PORT=str(cls.hq_port), TPA_HQ_PARKED='sea', TPA_HQ_DISABLE_MAP_NETWORK='1',
                                TPA_HQ_ENGINES=f'air=http://127.0.0.1:{cls.air_port}'),
                       f'http://127.0.0.1:{cls.hq_port}/api/v4/manifest', cls.logs[1])

    @classmethod
    def tearDownClass(cls):
        for p in (cls.hq, cls.air):
            if p.poll() is None:
                p.terminate(); p.wait(5)
        cls.fake.close()
        for f in cls.seeded:
            f.unlink(missing_ok=True)

    def test_1_browser_shows_live_aircraft_pointing_the_right_way(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
            for label, w, h in (('DESKTOP', 1440, 900), ('MOBILE', 390, 844)):
                page = browser.new_page(viewport={'width': w, 'height': h})
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(f'http://127.0.0.1:{self.hq_port}/')
                page.wait_for_selector('#tpa-welcome:not(.hidden)', timeout=10000)
                page.wait_for_selector('#tpa-welcome:not(.hidden)'); page.keyboard.press('Escape')  # HQ 4.7.0: Let's go! appears after 5 s; Escape closes at once
                wait_until(page, "document.querySelectorAll('.review-pin.air').length>=3", timeout=40)
                self.assertEqual(page.locator('#air-chip strong').inner_text(), 'LIVE')
                self.assertIn('LIVE: AIRCRAFT', page.locator('.mock-banner').inner_text())
                rotations = page.evaluate("[...document.querySelectorAll('.review-pin.air svg, .review-pin.air .plane-pic')].map(s=>s.style.transform)")   # HQ 4.36.0: the owner's icons turn too
                self.assertIn('rotate(135.5deg)', rotations)
                if label == 'DESKTOP':  # on a phone screen the faded aircraft is just off the edge
                    self.assertEqual(page.locator('.review-pin.air.stale').count(), 1)
                # hostile flight name never became an image (HQ 4.36.0: the only pictures are TPA's own plane icons)
                srcs = page.evaluate("[...document.querySelectorAll('.marker-layer img')].map(i=>i.getAttribute('src'))")
                self.assertTrue(srcs and all(re.fullmatch(r'/assets/planes/[a-z]+\.webp', x or '') for x in srcs), srcs)
                titles = page.evaluate("[...document.querySelectorAll('.review-pin.air')].map(b=>b.title)")
                self.assertTrue(any(t.startswith('RYR12AB · EI-ABC') for t in titles), titles)
                self.assertTrue(all(not t.startswith('MOCK') for t in titles))
                page.locator('.review-pin.air[title^="RYR12AB"]').first.click(force=True)
                details = page.locator('#map-selection').inner_text()
                self.assertIn('RYR12AB · EI-ABC', details)
                self.assertIn('Reported position at', details)
                self.assertNotIn('ADSB.lol', details)       # HQ 4.4.1 (owner 1 Nov 13:59): sources in the map credit line, not the box
                self.assertNotIn('not available', details)
                # air 0.5.0 (owner 4 Nov 22:51 "we need more plane info when clicked"): the engine's details are shown
                end = time.time() + 25                     # (polled from here: the page's safety rules forbid running text as code)
                while time.time() < end and 'Boeing 737-800' not in page.evaluate("() => document.querySelector('#map-selection .vehicle-details')?.innerText || ''"):
                    time.sleep(0.3)
                details = page.locator('#map-selection').inner_text()
                self.assertIn('Emergency', details)                    # 0.6.0: an emergency is never tucked away
                # 0.8.1 / HQ 4.43.0 (owner 11 Nov 15:43): TPA's own picture of the type (a 737-800 -> the 737 picture), and it loads
                pic = page.evaluate("() => { const i = document.querySelector('#map-selection .detail-picture.air img'); return i && i.complete ? [i.getAttribute('src'), i.naturalWidth, i.alt] : null }")
                if pic is None:
                    time.sleep(1.5)
                    pic = page.evaluate("() => { const i = document.querySelector('#map-selection .detail-picture.air img'); return i ? [i.getAttribute('src'), i.naturalWidth, i.alt] : null }")
                self.assertEqual(pic[0], '/assets/planes/box/b737.webp')
                self.assertEqual(pic[1], 720)
                self.assertIn('Boeing 737', pic[2])
                self.assertNotIn('descending 1,600 ft/min', details)   # 0.6.0: the exact climb rate is in More details
                page.locator('#map-selection .detail-more-btn').click()
                page.locator('#map-selection .detail-more-btn').click() if page.locator('#map-selection .detail-more[hidden]').count() else None
                self.assertIn('descending 1,600 ft/min', page.locator('#map-selection').inner_text())
                self.assertIn('FlyItalyADSB · ADSB.lol', page.locator('#map-credit').inner_text())   # 0.8.0: main source and backup
                if label == 'DESKTOP':
                    page.screenshot(path=str(PACKAGE / 'v4/docs/hq/HQ-4.0.11-AIRCRAFT-LIVE-TEST-PRETEND-ADSB.png'))
                self.assertEqual(errors, [], label)
                page.close()
            browser.close()

    def test_2_air_engine_crash_affects_only_aircraft(self):
        self.air.terminate(); self.air.wait(5)
        data = json.loads(get(f'http://127.0.0.1:{self.hq_port}/api/v4/manifest')[2])
        by = {c['id']: c for c in data['components']}
        self.assertEqual(by['air'], {'id': 'air', 'status': 'unavailable', 'live': True, 'notice': 'Engine not running'})
        self.assertEqual(by['sea']['status'], 'unavailable')
        self.assertEqual(get(f'http://127.0.0.1:{self.hq_port}/')[0], 200)


if __name__ == '__main__':
    unittest.main()
