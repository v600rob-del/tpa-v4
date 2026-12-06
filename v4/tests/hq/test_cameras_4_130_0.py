"""HQ 4.130.0 + road engine 0.5.0 (Rob 6 Dec 2026 13:30-13:35: "I would like to add the free to view cameras to tpa, I
believe london has a lot of them"; "good stuff"): Transport for London's JamCams as their own map layer, "Traffic cameras".

Runs the real road engine against a PRETEND TfL camera list, and HQ in front of it:
- the engine keeps only real JamCams with a picture on TfL's own camera store (anything else is dropped), answers
  "Zoom in" when zoomed out and "London only so far" where there are none;
- HQ serves the layer as "cameras" from the road engine without any new server setting, passes a camera's picture and
  clip on only when they are TfL's own addresses, and lets the page load them (and nothing else new);
- on the map: a camera sign per camera; tapping one opens its box with the latest picture (straight from TfL), the
  credit "Powered by TfL Open Data", Refresh and Play clip; no Follow button (cameras do not move)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engines'))
import test_motion_4100 as base  # noqa: E402
from test_road_engine import ENGINE, start, wait_until  # noqa: E402

S3 = 'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/'


def jamcam(num, name, lat, lon, view='North', available='true', image=None):
    return {'$type': 'Tfl.Api.Presentation.Entities.Place, Tfl.Api.Presentation.Entities', 'id': 'JamCams_' + num,
            'url': '/Place/JamCams_' + num, 'commonName': name, 'placeType': 'JamCam', 'lat': lat, 'lon': lon,
            'additionalProperties': [
                {'key': 'available', 'value': available, 'modified': '2026-12-06T11:39:00Z'},
                {'key': 'imageUrl', 'value': image or S3 + num + '.jpg', 'modified': '2026-12-06T11:39:00Z'},
                {'key': 'videoUrl', 'value': S3 + num + '.mp4', 'modified': '2026-12-06T11:39:00Z'},
                {'key': 'view', 'value': view, 'modified': '2026-12-06T11:39:00Z'}]}


CAMS = [jamcam('00001.01001', 'Beverley Grovehill Rd', 53.842, -0.423, 'West'),
        jamcam('00001.01002', 'Beverley North Bar', 53.846, -0.432, 'South', available='false'),
        jamcam('00001.01003', 'Beverley Bad Picture', 53.840, -0.420, image='https://evil.example/x.jpg'),   # dropped
        {'id': 'NotACam', 'placeType': 'CarPark', 'lat': 53.84, 'lon': -0.42}]                                   # dropped


class FakeTfL:
    def __init__(self):
        self.requests = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests += 1
                raw = json.dumps(CAMS).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


class Cameras4_130_0(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import hashlib
        cls.seeded = []
        if (base.VENDOR / 'leaflet/dist/leaflet.js').is_file():
            cache = Path(tempfile.gettempdir()) / 'tpa-v4-hq-icons-lan-4.0.8' / 'vendor'
            cache.mkdir(parents=True, exist_ok=True)
            for route, src in {'/assets/vendor/leaflet.js': 'leaflet/dist/leaflet.js', '/assets/vendor/leaflet.css': 'leaflet/dist/leaflet.css'}.items():
                target = cache / hashlib.sha256(route.encode()).hexdigest()
                if not target.exists():
                    shutil.copyfile(base.VENDOR / src, target); cls.seeded.append(target)
        cls.tfl = FakeTfL()
        cls.data = Path(tempfile.mkdtemp(prefix='tpa-cameras-'))
        cls.eport = base.free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith(('TPA_ROAD_', 'TPA_CAMERAS_', 'TPA_HQ_', 'TOMTOM'))}
        cls.out = open(cls.data / 'engine.txt', 'w+')
        cls.engine = start(ENGINE, dict(env, TPA_ROAD_ENGINE_PORT=str(cls.eport), TPA_ROAD_DATA_DIR=str(cls.data),
                                        TPA_CAMERAS_TFL_URL=f'http://127.0.0.1:{cls.tfl.port}/Place/Type/JamCam'),
                           f'http://127.0.0.1:{cls.eport}/cameras/status', cls.out)
        cls.port = base.free_port()
        cls.hq = subprocess.Popen([sys.executable, str(base.HQ)], env=dict(env, TPA_HQ_PORT=str(cls.port), TPA_HQ_PARKED='sea',
                                  TPA_HQ_DISABLE_MAP_NETWORK='1', TPA_HQ_ENGINES=f'road=http://127.0.0.1:{cls.eport}'),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            try:
                base.OPEN(f'http://127.0.0.1:{cls.port}/api/v4/manifest', timeout=.3); break
            except Exception:
                time.sleep(.1)
        end = time.time() + 10
        while time.time() < end and cls.eget('/cameras/status')['cameras'] < 2:
            time.sleep(.2)

    @classmethod
    def tearDownClass(cls):
        cls.hq.terminate(); cls.hq.wait(5)
        cls.engine.terminate(); cls.engine.wait(5)
        cls.tfl.close(); cls.out.close()
        shutil.rmtree(cls.data, True)
        for f in cls.seeded:
            f.unlink(missing_ok=True)

    @classmethod
    def eget(cls, path):
        with base.OPEN(f'http://127.0.0.1:{cls.eport}{path}', timeout=10) as r:
            return json.loads(r.read())

    def get(self, path):
        with base.OPEN(f'http://127.0.0.1:{self.port}{path}', timeout=10) as r:
            return r.status, json.loads(r.read()), r.headers

    def test_engine_keeps_only_real_jamcams_and_says_zoom_in(self):
        st = self.eget('/cameras/status')
        self.assertEqual(st['cameras'], 2)
        self.assertEqual(st['health'], 'ready')
        f = self.eget('/cameras/snapshot?west=-0.5&south=53.8&east=-0.35&north=53.9')
        self.assertEqual(sorted(e['label'] for e in f['entities']), ['Beverley Grovehill Rd', 'Beverley North Bar'])
        bar = next(e for e in f['entities'] if 'North Bar' in e['label'])
        self.assertEqual((bar['quality'], bar['variant']), ('observed', 'jamcam-off'), 'a camera TfL marks unavailable: kept, dimmed')
        self.assertEqual(bar['position']['headingDeg'], 180)
        self.assertEqual(f['attribution'], 'Traffic cameras: Powered by TfL Open Data')
        wide = self.eget('/cameras/snapshot?west=-3&south=52&east=1&north=55')
        self.assertEqual((wide['entities'], wide['notice']), ([], 'Zoom in to see traffic cameras'))
        none = self.eget('/cameras/snapshot?west=-2.3&south=53.4&east=-2.1&north=53.55')
        self.assertEqual((none['entities'], none['notice']), ([], 'Traffic cameras: London only so far'))
        s = self.eget('/cameras/search?q=north%20bar')
        self.assertEqual(s['results'][0]['id'], 'cameras:JamCams_00001.01002')

    def test_hq_serves_the_layer_and_lets_the_pictures_load(self):
        status, m, _ = self.get('/api/v4/manifest')
        cam = [c for c in m['components'] if c['id'] == 'cameras'][0]
        self.assertEqual(cam['status'], 'ready')
        status, f, _ = self.get('/api/v4/components/cameras/snapshot?west=-0.5&south=53.8&east=-0.35&north=53.9')
        self.assertEqual(len(f['entities']), 2)
        status, d, _ = self.get('/api/v4/components/cameras/details?id=' + quote('cameras:JamCams_00001.01001'))
        self.assertEqual(d['camera'], {'image': S3 + '00001.01001.jpg', 'video': S3 + '00001.01001.mp4',
                                       'available': True, 'view': 'West'})
        with base.OPEN(f'http://127.0.0.1:{self.port}/', timeout=10) as r:
            csp = r.headers['Content-Security-Policy']
        self.assertIn("media-src https://s3-eu-west-1.amazonaws.com;", csp)
        self.assertIn('https://s3-eu-west-1.amazonaws.com', csp.split('img-src')[1].split(';')[0])
        self.assertIn("connect-src 'self'", csp)
        self.assertNotIn('s3-eu-west-1', csp.split('connect-src')[1].split(';')[0], 'the page itself only talks to TPA')

    @unittest.skipUnless(base.sync_playwright and (base.VENDOR / 'leaflet/dist/leaflet.js').is_file(),
                         'needs Chromium and a local copy of Leaflet 1.9.4 (TPA_TEST_VENDOR_DIR)')
    def test_tap_a_camera_picture_credit_refresh_clip(self):
        with base.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(f'http://127.0.0.1:{self.port}/')
            page.wait_for_selector('#tpa-welcome:not(.hidden)', timeout=8000); page.keyboard.press('Escape')
            self.assertEqual(page.inner_text('label[for="cameras-toggle"] strong'), 'Traffic cameras')
            wait_until(page, "document.getElementById('cameras-source-status').textContent==='Zoom in to see traffic cameras'", 15)
            page.click('#zoom-in')                                     # cameras from about zoom 12
            wait_until(page, "document.querySelectorAll('.review-pin.cameras').length===2", 15)
            self.assertEqual(page.evaluate("document.querySelectorAll('.review-pin.cameras .cam-off').length"), 1)
            self.assertEqual(page.evaluate("document.querySelectorAll('.review-pin.cameras .cam-sign svg').length"), 2)
            page.evaluate("[...document.querySelectorAll('.review-pin.cameras')].find(b => (b.getAttribute('aria-label')||'').includes('Grovehill')).click()")
            page.wait_for_selector('.detail-picture.cameras', timeout=8000)
            src = page.evaluate("document.querySelector('.detail-picture.cameras img').getAttribute('src')")
            self.assertTrue(src.startswith(S3 + '00001.01001.jpg?t='), src)
            self.assertEqual(page.inner_text('.detail-picture.cameras .cam-credit'), 'Powered by TfL Open Data')
            self.assertEqual(page.evaluate("[...document.querySelectorAll('.detail-picture.cameras .cam-btn')].map(b=>b.textContent)"),
                             ['Refresh', 'Play clip'])
            self.assertFalse(page.evaluate("!!document.querySelector('.map-selection .follow-button')"), 'a camera does not move')
            # 4.130.1 (Rob 14:03 "shouldnt the video play in the window?"): the picture full width at its own shape, the buttons
            # in their bar under it (not the box's close-button style)
            # (no internet in the test: the picture fails, so it is put back in view to measure the space it gets)
            box = page.evaluate("(()=>{const d=document.querySelector('.detail-picture.cameras');d.querySelector('img').hidden=false;"
                                "d.querySelector('.cam-msg').hidden=true;const b=d.getBoundingClientRect();"
                                "return {w:b.width,h:b.height,pos:[...document.querySelectorAll('.cam-btn')].map(x=>getComputedStyle(x).position)}})()")
            self.assertGreater(box['h'], box['w'] * 0.75, box)
            self.assertEqual(box['pos'], ['static', 'static'])
            # 4.130.2 (Rob 16:24 "when you full screen a camera it cuts the top off"): never cropped, in the box or full screen
            fit = page.evaluate("(()=>{const v=document.createElement('video');document.querySelector('.detail-picture.cameras').append(v);"
                                "const f=getComputedStyle(v).objectFit;v.remove();return [f,[...document.styleSheets].some(s=>{try{return [...s.cssRules].some(r=>"
                                "(r.selectorText||'').includes('video:fullscreen')&&r.style.objectFit==='contain')}catch(e){return false}})]})()")
            self.assertEqual(fit, ['contain', True])
            page.click('.detail-picture.cameras .cam-btn:nth-of-type(2)')
            wait_until(page, "!!document.querySelector('.detail-picture.cameras video')||!document.querySelector('.detail-picture.cameras .cam-msg').hidden", 5)
            # no internet in the test: the clip fails and the box says so, or it is still trying - never an error on the page
            self.assertEqual(errors, [])
            browser.close()


if __name__ == '__main__':
    unittest.main()
