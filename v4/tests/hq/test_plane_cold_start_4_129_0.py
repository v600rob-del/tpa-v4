"""HQ 4.129.0 + planes engine 0.17.0 (Rob 5 Dec 2026 13:03: "We literally put that in place to stop it looking crap on first
load ... we are already 25 seconds behind so why is it not immediately 25 seconds behind and smooth?").

A page opening the map asks once with recent=1 and each plane comes with its own reports of the last minute or so. So a
plane that has been flying (and turning) for a while is drawn between real reports from the first second: close to where it
really was 25 s ago and moving steadily - no guessing, holding still or being pulled back while new reports come in."""
import json
import math
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_motion_4100 as base  # noqa: E402

LON0, LAT0 = -0.43, 53.842
SPEED, TURN = 100.0, 1.5                      # m/s, degrees a second (a gentle turn, all the time)
RADIUS = SPEED / math.radians(TURN)
EVERY = 20.0                                  # one report every 20 s, like the steady pace


def where(t):
    th = math.radians(TURN * t)
    east, north = RADIUS * math.sin(th), RADIUS * math.cos(th)
    return LON0 + east / (111195 * math.cos(math.radians(LAT0))), LAT0 + north / 111195, (TURN * t + 90) % 360


class HistoryEngine:
    """A pretend planes engine whose plane has been flying for ages; recent=1 adds its reports of the last 100 s."""
    def __init__(self, poll_ms=5000):
        self.requests, self.asked_recent = [], []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith('/status'):
                    body = {'component': 'air', 'health': 'ready', 'notice': ''}
                else:
                    outer.requests.append(time.time()); outer.asked_recent.append('recent=1' in self.path)
                    body = outer.frame('recent=1' in self.path)
                raw = json.dumps(body).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def frame(self, recent):
        now = time.time()
        t = math.floor(now / EVERY) * EVERY
        lon, lat, hd = where(t)
        e = {'id': 'air:turn', 'label': 'TURN1', 'quality': 'observed', 'observedAt': base.iso(t), 'variant': 'airliner',
             'position': {'lon': lon, 'lat': lat, 'headingDeg': round(hd, 1)},
             'motion': {'mode': 'heading', 'speedMps': SPEED, 'maxSeconds': 60}}
        if recent:
            e['recent'] = [[int(tt * 1000), round(where(tt)[0], 5), round(where(tt)[1], 5), SPEED, round(where(tt)[2], 1)]
                           for tt in (t - 100 + EVERY * i for i in range(5))]
        return {'component': 'air', 'contractVersion': '1.0', 'health': 'ready', 'observedAt': base.iso(now),
                'receivedAt': base.iso(now), 'expiresAt': base.iso(now + 60), 'nextPollAfterMs': 5000,
                'attribution': 'PRETEND for tests', 'entities': [e]}

    def close(self):
        self.server.shutdown()


@unittest.skipUnless(base.sync_playwright and (base.VENDOR / 'leaflet/dist/leaflet.js').is_file(),
                     'needs Chromium and a local copy of Leaflet 1.9.4 (TPA_TEST_VENDOR_DIR)')
class PlaneColdStart(base.Motion):
    for _n in [n for n in dir(base.Motion) if n.startswith('test')]:
        locals()[_n] = None
    del _n

    @classmethod
    def setUpClass(cls):
        real = base.FakeEngine
        base.FakeEngine = HistoryEngine
        try:
            super().setUpClass()
        finally:
            base.FakeEngine = real

    def test_smooth_and_right_from_the_first_second(self):
        with base.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(f'http://127.0.0.1:{self.port}/planes')
            page.wait_for_selector('#tpa-welcome:not(.hidden)'); page.keyboard.press('Escape')
            self.wait(page, "!!TPA_HQ_PLANE_AT('air:turn')", 20)
            self.assertTrue(self.engine.asked_recent[0], 'the opening page asks for the recent reports')
            worst, steps, last = 0.0, [], None
            end = time.time() + 20                          # the first 20 s - before any new report could have helped
            while time.time() < end:
                q = page.evaluate("TPA_HQ_PLANE_AT('air:turn')")
                lon, lat, _ = where(q['T'] / 1000)
                worst = max(worst, math.hypot((q['lon'] - lon) * 111195 * math.cos(math.radians(LAT0)), (q['lat'] - lat) * 111195))
                if last:
                    steps.append(math.hypot((q['lon'] - last['lon']) * 111195 * math.cos(math.radians(LAT0)),
                                            (q['lat'] - last['lat']) * 111195) / ((q['T'] - last['T']) / 1000))
                last = q
                time.sleep(0.5)
            self.assertLess(worst, 80, f'where it really was 25 s ago from the start (worst {worst:.0f} m out)')
            self.assertGreater(min(steps), 0.8 * SPEED, f'moving at its own speed from the start: {[round(s) for s in steps]}')
            self.assertLess(max(steps), 1.2 * SPEED, f'never rushed to catch up: {[round(s) for s in steps]}')
            self.assertFalse(any(self.engine.asked_recent[1:]), 'only the opening asks for them')
            self.assertEqual(errors, [])
            browser.close()


if __name__ == '__main__':
    unittest.main()
