"""Ships engine 0.1 (Rob 11 Dec 2026: "So we should be good to add boats"). Checks against a pretend Open Waters AIS on
this PC (127.0.0.1), with answers built to Open Waters' published layout (GeoJSON features with mmsi, kind, name, type,
cog, sog, heading, nav_status, seen, source). The first round against the real Open Waters is the proof it agrees."""
import importlib.util
import json
import os
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PACKAGE = Path(__file__).resolve().parents[3]


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')


def feat(mmsi, lat, lon, **p):
    props = {'mmsi': mmsi, 'kind': 'vessel', 'seen': iso(time.time() - 30), 'source': 'aishub'}
    props.update(p)
    return {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [lon, lat]}, 'properties': props}


class Fake:
    """Answers /v1/vessels?bbox= from a list of features; a box holding more than `cap` says truncated."""
    def __init__(self):
        self.features, self.details, self.asked, self.cap, self.fail = [], {}, [], 500, False
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                u = urlsplit(self.path)
                fake.asked.append((u.path, self.headers.get('Authorization'), self.headers.get('User-Agent')))
                if fake.fail:
                    self.send_response(503); self.end_headers(); return
                if u.path == '/v1/vessels':
                    s, w, n, e = (float(x) for x in parse_qs(u.query)['bbox'][0].split(','))
                    inside = [f for f in fake.features if s <= f['geometry']['coordinates'][1] < n and w <= f['geometry']['coordinates'][0] < e]
                    body = {'type': 'FeatureCollection', 'features': inside[:fake.cap]}
                    if len(inside) > fake.cap:
                        body['truncated'] = True
                elif u.path.startswith('/v1/vessels/'):
                    m = u.path.rsplit('/', 1)[1]
                    if m not in fake.details:
                        self.send_response(404); self.end_headers(); return
                    body = {'type': 'Feature', 'properties': fake.details[m]}
                else:
                    self.send_response(404); self.end_headers(); return
                raw = json.dumps(body).encode()
                self.send_response(200); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'


def load(env):
    old = dict(os.environ)
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location('sea_engine_t', PACKAGE / 'v4/engines/sea/sea_engine.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    finally:
        os.environ.clear()
        os.environ.update(old)


class SeaEngine(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.e = load({'TPA_SEA_TEST_URL': self.fake.url, 'TPA_SEA_KEY': 'test-token'})

    def tearDown(self):
        self.fake.server.shutdown()

    def test_uk_waters(self):
        e = self.e
        self.assertTrue(e.in_waters(53.74, -0.33))      # Hull
        self.assertTrue(e.in_waters(51.50, -0.12))      # the Thames at Westminster (over land on the outline: a river)
        self.assertTrue(e.in_waters(54.62, -5.90))      # Belfast
        self.assertFalse(e.in_waters(50.97, 1.86))      # Calais
        self.assertFalse(e.in_waters(53.35, -6.20))     # Dublin
        self.assertFalse(e.in_waters(55.5, 2.0))        # the middle of the North Sea
        self.assertFalse(e.in_waters(49.18, -2.10))     # Jersey
        self.assertGreater(len(e.TILES), 10)

    def test_round_keeps_and_leaves_out_the_right_things(self):
        now = time.time()
        f = self.fake.features
        f += [feat('232000001', 53.70, -0.30, name='HUMBER STAR', type=70, sog=11.5, cog=95, heading=94, nav_status=0),
              feat('232000002', 53.74, -0.33, name='MOORED ONE', type=60, sog=0, nav_status=5, seen=iso(now - 3 * 3600)),
              feat('232000003', 53.71, -0.31, name='FROM AISSTREAM', type=70, sog=10, source='aisstream'),
              feat('232000004', 53.35, -6.20, name='IN DUBLIN', type=60, sog=0),
              feat('232000005', 53.72, -0.32, name='OLD MOVER', type=70, sog=9, seen=iso(now - 3600)),
              feat('232000006', 53.73, -0.34, name='BASE', kind='base'),
              feat('992351234', 53.60, 0.10, name='HUMBER LT', kind='aton', seen=iso(now - 3 * 86400)),
              feat('111232501', 53.65, 0.05, name='RESCUE 912', kind='sar', sog=110, cog=10)]
        self.e.fetch_round()
        ships = self.e.STATE['ships']
        self.assertEqual(set(ships), {'232000001', '232000002', '992351234', '111232501'})
        self.assertEqual(ships['232000001']['variant'], 'cargo')
        self.assertEqual(ships['992351234']['variant'], 'mark')
        self.assertEqual(ships['111232501']['variant'], 'rescue-air')
        self.assertEqual(self.e.STATE['skipped'].get('aisstream'), 1)
        self.assertEqual(self.e.STATE['skipped'].get('outside'), 1)
        self.assertTrue(all(a == 'Bearer test-token' and 'tpalive.co.uk' in (ua or '') for _, a, ua in self.fake.asked))

    def test_a_full_box_is_asked_again_in_quarters_and_remembered(self):
        self.fake.cap = 3
        spots = [(53.70, -0.30), (53.60, -0.50), (53.50, -1.50), (53.30, -1.80), (54.50, -0.60), (54.40, -0.70)]   # 2 per quarter
        self.fake.features += [feat(f'23200{i:04d}', la, lo, name=f'S{i}', type=70, sog=5, cog=0) for i, (la, lo) in enumerate(spots)]
        self.e.fetch_round()
        self.assertEqual(len(self.e.STATE['ships']), 6)
        self.assertEqual(self.e.STATE['full'], 0)
        self.assertTrue(self.e.STATE['split'])
        first = len(self.fake.asked)
        self.e.fetch_round()
        self.assertEqual(len(self.fake.asked) - first, len(self.e.plan()))   # no wasted whole-box question next time

    def test_failed_round_keeps_the_ships_we_had(self):
        self.fake.features.append(feat('232000001', 53.70, -0.30, name='HUMBER STAR', type=70, sog=11, cog=95))
        self.e.fetch_round()
        self.fake.fail = True
        self.e.fetch_round()
        self.assertIn('232000001', self.e.STATE['ships'])
        self.assertTrue(self.e.STATE['lastError'])

    def test_snapshot(self):
        self.fake.features += [feat('232000001', 53.70, -0.30, name='HUMBER STAR', type=70, sog=11.5, cog=95, heading=94),
                               feat('232000002', 53.74, -0.33, name='MOORED ONE', type=60, sog=0, nav_status=5)]
        self.e.fetch_round()
        wide = self.e.snapshot((50.0, -6.0, 58.0, 2.0))
        self.assertEqual(wide['entities'], [])
        self.assertEqual(wide['notice'], 'Zoom in to see ships')
        f = self.e.snapshot((53.5, -0.6, 53.9, 0.0))
        self.assertEqual(f['component'], 'sea')
        self.assertEqual(f['contractVersion'], '1.0')
        by = {x['id']: x for x in f['entities']}
        moving, still = by['sea:232000001'], by['sea:232000002']
        self.assertEqual(moving['label'], 'HUMBER STAR')
        self.assertEqual(moving['position']['headingDeg'], 95)        # course over ground while moving
        self.assertAlmostEqual(moving['motion']['speedMps'], 5.92, places=2)
        self.assertNotIn('motion', still)
        self.assertTrue(still['still'])
        self.assertIn('Open Waters', f['attribution'])

    def test_box(self):
        self.fake.features.append(feat('232000001', 53.70, -0.30, name='HUMBER STAR', type=70, sog=11.5, cog=95, nav_status=0))
        self.fake.features.append(feat('235000009', 53.71, -0.31, name='LADY MAY', type=36, sog=0, nav_status=5))
        self.fake.details['232000001'] = {'name': 'HUMBER STAR', 'particulars': {
            'destination': 'GBHUL', 'eta': '2026-12-12T14:00:00Z', 'flag': 'GB', 'home_port': 'HULL', 'length': 129.6,
            'beam': 20.1, 'gross_tonnage': 9200, 'year_built': 2009, 'owner': 'Example Shipping Ltd', 'imo': 9221358,
            'callsign': 'mabc4', 'commons_category': 'Humber Star (ship, 2009)'}}
        self.fake.details['235000009'] = {'name': 'LADY MAY', 'particulars': {'destination': '????????0'}}
        self.e.fetch_round()
        d = self.e.details('sea:232000001')
        rows = {r['label']: (r['value'], r.get('more', False)) for r in d['rows']}
        self.assertEqual(rows['Type'], ('Cargo ship', False))
        self.assertEqual(rows['Status'], ('Moving at 12 knots, heading east', False))
        self.assertEqual(rows['Destination'], ('Hull (as typed by the crew: GBHUL)', False))   # 0.1.3: GBHUL as a name; 0.2.0
        self.assertEqual(rows['ETA'], ('Sat 12 Dec, 14:00 UTC', False))
        self.assertEqual(rows['Flag'], ('United Kingdom', True))
        self.assertEqual(rows['Home port'], ('Hull', True))
        self.assertEqual(rows['Length'], ('130 m', True))
        self.assertEqual(rows['IMO'], ('9221358', True))
        self.assertEqual(rows['MMSI'], ('232000001', True))
        self.assertEqual(rows['Call sign'], ('MABC4', True))
        self.assertEqual(rows['Heard by'], ('AISHub contributors', True))
        self.assertEqual(d['picture'], 'cargo')
        self.assertEqual(d['flickr'], 'HUMBER STAR')
        self.assertEqual(d['commons'], 1)
        self.assertEqual(self.e.photo_folder('232000001')['category'], 'Humber Star (ship, 2009)')
        small = {r['label']: r['value'] for r in self.e.details('sea:235000009')['rows']}
        self.assertEqual(small['Status'], 'Moored')
        self.assertNotIn('Destination', small)                         # "????????0" is not a destination
        self.assertEqual(self.e.details('sea:999999999')['note'], 'This vessel is no longer being picked up.')
        asked = len(self.fake.asked)
        self.e.details('sea:232000001')
        self.assertEqual(len(self.fake.asked), asked)                  # kept: Open Waters not asked again within the hour

    def test_small_boat_photo_and_crew_destination(self):
        # 0.2.0 (Rob 11 Dec 2026 22:32): YARMOUTH BELLE, 28 m, AIS type 99, on the Thames, sends "KINGSTON, JAMAICA"
        self.fake.features.append(feat('235058408', 51.41, -0.31, name='YARMOUTH BELLE', type=99, sog=3, cog=188, nav_status=0))
        self.fake.features.append(feat('232000003', 51.45, 0.35, name='BIG BOX', type=99, sog=10, cog=90, nav_status=0))
        self.fake.features.append(feat('232000004', 51.46, 0.36, name='RIVER BUS', type=60, sog=10, cog=90, nav_status=0))
        self.fake.details['235058408'] = {'name': 'YARMOUTH BELLE', 'particulars': {'destination': 'KINGSTON, JAMAICA', 'length': 28}}
        self.fake.details['232000003'] = {'name': 'BIG BOX', 'particulars': {'length': 199}}
        self.fake.details['232000004'] = {'name': 'RIVER BUS', 'particulars': {'length': 38.5}}
        self.e.fetch_round()
        d = self.e.details('sea:235058408')
        rows = {r['label']: r['value'] for r in d['rows']}
        self.assertEqual(rows['Destination'], 'KINGSTON, JAMAICA (as typed by the crew)')
        self.assertEqual(d['picture'], 'small-other')
        self.assertEqual(self.e.details('sea:232000003')['picture'], 'other')       # a big ship keeps the ship photo
        self.assertEqual(self.e.details('sea:232000004')['picture'], 'small-pass')
        self.assertEqual(self.e.photo_kind('cargo', None), 'cargo')                 # size not known: by type only
        self.assertEqual(self.e.photo_kind('tanker', 30), 'small-cargo')
        self.assertEqual(self.e.photo_kind('fishing', 12), 'fishing')


    def test_historic_ships(self):
        # 0.3.0 (Rob 11 Dec 2026 23:27): HMS Belfast etc. shown with the ships, own box, Find a place
        self.fake.features.append(feat('235116918', 53.40, -2.99, name='DANIEL ADAMSON', type=60, sog=6, cog=90, nav_status=0))
        self.fake.features.append(feat('232000001', 53.70, -0.30, name='HUMBER STAR', type=70, sog=11.5, cog=95, nav_status=0))
        self.e.fetch_round()
        snap = self.e.snapshot((51.40, -0.20, 51.60, 0.10))
        ids = {x['id']: x for x in snap['entities']}
        self.assertIn('sea:H757178', ids)                               # HMS Belfast
        self.assertEqual(ids['sea:H757178']['variant'], 'historic')
        self.assertIsNone(ids['sea:H757178']['position']['headingDeg'])
        self.assertIn('sea:H900001', ids)                               # Tattershall Castle (hand-added)
        mersey = {x['id'] for x in self.e.snapshot((53.30, -3.10, 53.50, -2.90))['entities']}
        self.assertNotIn('sea:H28037240', mersey)                       # Daniel Adamson shows live: no second marker
        self.assertIn('sea:235116918', mersey)
        self.assertIn('sea:H689369', mersey)                            # U-534 never sails
        d = self.e.details('sea:H757178')
        rows = {r['label']: r['value'] for r in d['rows']}
        self.assertEqual(rows['What it is'], 'Edinburgh-class light cruiser')
        self.assertEqual(rows['Built'], '1939')
        self.assertEqual(rows['Status'], 'Preserved historic ship, kept here')
        self.assertEqual(d['visit'], 'https://www.iwm.org.uk/visits/hms-belfast')
        self.assertEqual(d['picture'], 'historic')
        self.assertIn('approximate', {r['label']: r['value'] for r in self.e.details('sea:H900002')['rows']}['Where'])
        self.assertEqual(self.e.photo_folder('H757178')['wikidata'], 'Q757178')
        found = self.e.search('belfast')['results']
        self.assertEqual(found[0]['label'], 'HMS Belfast')
        self.assertEqual(self.e.search('HMS Victory')['results'][0]['id'], 'sea:H213958')
        self.assertEqual(self.e.search('cutty')['results'][0]['label'], 'Cutty Sark')
        self.assertEqual(self.e.search('zz')['results'], [])
        self.assertTrue(all(49.8 < h['lat'] < 61 and -8.7 < h['lon'] < 2 for h in self.e.HISTORIC))
        self.assertGreaterEqual(len(self.e.HISTORIC), 50)


class SeaEta(unittest.TestCase):
    def test_eta_as_ships_send_it(self):
        e = load({'TPA_SEA_TEST_URL': 'http://127.0.0.1:9', 'TPA_SEA_KEY': 'x'})
        now = datetime(2026, 12, 11, 16, 45, tzinfo=timezone.utc).timestamp()
        self.assertEqual(e.nice_eta('12-12 14:00', now), 'Sat 12 Dec, 14:00 UTC')
        self.assertEqual(e.nice_eta('01-03 06:30', now), 'Sun 3 Jan, 06:30 UTC')      # next year, the nearest one
        self.assertEqual(e.nice_eta('12-09 11:00', now), '')                          # two days ago: an old ETA, left out
        self.assertEqual(e.nice_eta('2026-12-12T14:00:00Z', now), 'Sat 12 Dec, 14:00 UTC')
        self.assertEqual(e.nice_eta('00-00 24:60', now), '')

    def test_port_codes_and_types(self):
        e = load({'TPA_SEA_TEST_URL': 'http://127.0.0.1:9', 'TPA_SEA_KEY': 'x'})
        self.assertEqual(e.nice_dest('GBSOU'), 'Southampton')
        self.assertEqual(e.nice_dest('GB SOU'), 'Southampton')
        self.assertEqual(e.nice_dest('NLRTM'), 'Rotterdam')
        self.assertEqual(e.nice_dest('XXABC'), 'XXABC')            # an unknown code stays as typed
        self.assertEqual(e.nice_dest('FAWLEY'), 'FAWLEY')
        self.assertEqual(e.nice_dest('????????0'), '')


if __name__ == '__main__':
    unittest.main()
