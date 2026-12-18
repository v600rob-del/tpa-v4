"""HQ 4.148.0 + road engine 0.6.0 (Rob 18 Dec 2026, Traffic Scotland, all inside Road traffic; Scottish camera signs now,
pictures once Traffic Scotland's camera licence is approved). Real road engine + real HQ + a pretend Traffic Scotland.

- normal visitors: nothing new (no flag passed, no new signs, the credit not listed);
- the test address ?scotland=1: bridges, snow gates, gritting route line + sign, Park and Ride signs; a bridge's box;
  the police travel warning in the Road traffic line; Scottish camera signs whose box says the picture is coming;
  the Traffic Scotland credit with its logo."""
import hashlib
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
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'engines'))
from ts_fake import FakeTS, ID, KEY  # noqa: E402
from test_road_scotland_0_6_0 import ENGINE, free_port  # noqa: E402

HQ = HERE.parents[1] / 'hq' / 'serve_hq.py'
VENDOR = Path(os.environ.get('TPA_TEST_VENDOR_DIR', '/home/claude/vendor'))
try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None
BROWSER = next((p for p in ('/usr/bin/chromium', '/usr/bin/google-chrome') if Path(p).exists()), None)
S3 = 'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/'
LONDON = [{'id': 'JamCams_00001.01001', 'placeType': 'JamCam', 'commonName': 'Tower Bridge', 'lat': 51.5055, 'lon': -0.0754,
           'additionalProperties': [{'key': 'available', 'value': 'true'}, {'key': 'imageUrl', 'value': S3 + '00001.01001.jpg'},
                                    {'key': 'view', 'value': 'North'}]}]


class FakeTfL:
    def __init__(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                raw = json.dumps(LONDON).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def wait_until(page, js, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if page.evaluate(js):
            return
        time.sleep(.2)
    raise AssertionError('timed out: ' + js)


class Scotland4_148_0(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seeded = []
        cache = Path(tempfile.gettempdir()) / 'tpa-v4-hq-icons-lan-4.0.8' / 'vendor'
        cache.mkdir(parents=True, exist_ok=True)
        if (VENDOR / 'leaflet/dist/leaflet.js').is_file():
            for route, src in {'/assets/vendor/leaflet.js': 'leaflet/dist/leaflet.js', '/assets/vendor/leaflet.css': 'leaflet/dist/leaflet.css'}.items():
                target = cache / hashlib.sha256(route.encode()).hexdigest()
                if not target.exists():
                    shutil.copyfile(VENDOR / src, target); cls.seeded.append(target)
        cls.ts, cls.tfl = FakeTS(), FakeTfL()
        cls.data = Path(tempfile.mkdtemp(prefix='tpa-scot-'))
        cls.eport, cls.port = free_port(), free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith(('TPA_', 'TOMTOM', 'TFL'))}
        cls.out = open(cls.data / 'engine.txt', 'w+')
        cls.engine = subprocess.Popen([sys.executable, str(ENGINE)], env=dict(env, TPA_ROAD_ENGINE_PORT=str(cls.eport), TPA_ROAD_DATA_DIR=str(cls.data),
                                      TPA_CAMERAS_TFL_URL=f'http://127.0.0.1:{cls.tfl.port}/Place/Type/JamCam', TPA_TS_URL=cls.ts.url,
                                      TPA_TS_CLIENT_ID=ID, TPA_TS_CLIENT_KEY=KEY), stdout=cls.out, stderr=subprocess.STDOUT)
        cls.hq = subprocess.Popen([sys.executable, str(HQ)], env=dict(env, TPA_HQ_PORT=str(cls.port), TPA_HQ_PARKED='sea',
                                  TPA_HQ_DISABLE_MAP_NETWORK='1', TPA_HQ_ENGINES=f'road=http://127.0.0.1:{cls.eport}'),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 20
        while time.time() < end:
            try:
                st = cls.jget(f'http://127.0.0.1:{cls.eport}/status')['trafficScotland']['counts']
                if all(st[k] for k in ('bridges', 'gates', 'cams', 'grit', 'routes', 'parkride')):
                    urlopen(f'http://127.0.0.1:{cls.port}/api/v4/manifest', timeout=1)
                    break
            except Exception:
                pass
            time.sleep(.2)

    @classmethod
    def tearDownClass(cls):
        cls.hq.terminate(); cls.hq.wait(5)
        cls.engine.terminate(); cls.engine.wait(5)
        cls.ts.close(); cls.tfl.server.shutdown(); cls.out.close()
        for f in cls.seeded:
            f.unlink(missing_ok=True)

    @staticmethod
    def jget(url):
        with urlopen(url, timeout=10) as r:
            return json.loads(r.read())

    def test_hq_passes_the_flag_and_keeps_answers_apart(self):
        q = 'west=-3.8&south=55.8&east=-3.2&north=56.15'
        plain = self.jget(f'http://127.0.0.1:{self.port}/api/v4/components/road/snapshot?{q}')
        scot = self.jget(f'http://127.0.0.1:{self.port}/api/v4/components/road/snapshot?{q}&scotland=1')
        self.assertFalse([e for e in plain['entities'] if e['id'].startswith('road:ts')])
        self.assertIn('road:tsb-8', [e['id'] for e in scot['entities']])
        self.assertEqual(len(scot['lines']), 1)
        d = self.jget(f'http://127.0.0.1:{self.port}/api/v4/components/cameras/details?id=' + quote('cameras:TS_312'))
        self.assertEqual(d['camera'], {'pending': True})
        with urlopen(f'http://127.0.0.1:{self.port}/assets/credits/traffic-scotland.png', timeout=5) as r:
            self.assertEqual(r.headers['Content-Type'], 'image/png')
            self.assertTrue(r.read().startswith(b'\x89PNG'))

    @unittest.skipUnless(sync_playwright and BROWSER and (VENDOR / 'leaflet/dist/leaflet.js').is_file(), 'needs a browser and Leaflet')
    def test_page(self):
        shots = Path(os.environ.get('TPA_TEST_SHOTS', tempfile.gettempdir()))
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=BROWSER, args=['--no-sandbox'])
            for flag in ('', '?scotland=1'):
                page = browser.new_page(viewport={'width': 1440, 'height': 900})
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(f'http://127.0.0.1:{self.port}/{flag}')
                page.wait_for_selector('#tpa-welcome:not(.hidden)', timeout=8000); page.keyboard.press('Escape')
                wait_until(page, 'typeof TPA_HQ_GOTO==="function"', 10)
                page.evaluate('TPA_HQ_GOTO(-3.55,56.03,11)')
                if not flag:
                    time.sleep(4)
                    self.assertEqual(page.evaluate("document.querySelectorAll('.review-pin.road').length"), 0)
                    page.evaluate("document.querySelector('[data-credits],#credits-button,.credits-link')?.click()")
                    self.assertNotIn('Scottish roads', page.content())
                    self.assertEqual(errors, []); page.close(); continue
                wait_until(page, "document.querySelectorAll('.review-pin.road').length>=4", 20)
                labels = page.evaluate("[...document.querySelectorAll('.review-pin.road')].map(b=>b.getAttribute('aria-label')||'')")
                self.assertTrue(any('Kincardine Bridge' in l for l in labels), labels)
                self.assertTrue(any('Gritting now' in l for l in labels), labels)
                wait_until(page, "document.querySelectorAll('.grit-line').length===1", 10)
                self.assertIn('Police Scotland', page.inner_text('#road-source-status'))
                page.screenshot(path=str(shots / 'tpa-scotland-forth.png'))
                page.evaluate("[...document.querySelectorAll('.review-pin.road')].find(b=>(b.getAttribute('aria-label')||'').includes('Kincardine')).click()")
                wait_until(page, "[...document.querySelectorAll('.detail-row .detail-label')].some(x=>x.textContent==='Status')", 10)
                box = page.inner_text('.map-selection')
                self.assertIn('Closure', box); self.assertIn('Traffic Scotland', box)
                page.screenshot(path=str(shots / 'tpa-scotland-bridge-box.png'))
                # a Scottish camera: its sign, and a box that says the picture is coming
                page.evaluate('TPA_HQ_GOTO(-3.448,55.966,14)')
                wait_until(page, "document.querySelectorAll('.review-pin.cameras').length>=1", 20)
                page.evaluate("document.querySelector('.review-pin.cameras').click()")
                page.wait_for_selector('.detail-picture.cameras.pending', timeout=8000)
                self.assertIn('Picture coming soon', page.inner_text('.detail-picture.cameras.pending'))
                page.screenshot(path=str(shots / 'tpa-scotland-camera-box.png'))
                self.assertEqual(errors, [])
                page.close()
            browser.close()


if __name__ == '__main__':
    unittest.main()
