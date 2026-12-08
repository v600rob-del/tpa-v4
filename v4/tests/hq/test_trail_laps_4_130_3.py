"""HQ 4.130.3 + planes engine 0.17.1 (Rob 8 Dec 2026 09:41, Typhoon COBRA011 flying laps near Hull: "trails are still
awful"; 10:06: "look at the angle on the pic i sent you, the trail was impossible, and yet when i refreshed the trail
showed the last 30 minutes, which is what it shouldve shown the first time").

The trail (the plane's reported track) was cut where it came NEAREST the icon, and the icon's own path added from there.
A plane flying laps crosses its own track: an EARLIER pass can be nearer the icon than the reports either side of it on
the current pass (they are about a kilometre apart), so the trail ran down the old pass and then cut across to the plane.

Pretend plane: an old pass west to east 220 m north of where the icon is drawn, a loop, then the current pass coming in
from the north-west (its reports 1.1 km either side of the icon). The trail must come into the plane from the north-west.
- with the report times (engine 0.17.1): cut by time - comes in from the north-west
- without them (an older engine): the old rule, which comes in along the old pass from the west (the fault, documented)
"""
import json
import math
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_motion_4100 as base  # noqa: E402
import test_planes_extras_4_95_0 as pe  # noqa: E402
import test_traffic_430 as t430  # noqa: E402

LON, LAT = pe.LON, pe.LAT


def laps(now):
    """[(seconds ago, lon, lat)] oldest first."""
    old = [(900 - 10 * k, LON - 0.04 + 0.01 * k, LAT + 0.002) for k in range(9)]          # the earlier pass, W to E
    loop = [(700, LON + 0.06, LAT + 0.03), (500, LON, LAT + 0.06), (300, LON - 0.04, LAT + 0.04)]
    cur = [(120, LON - 0.036, LAT + 0.0216), (80, LON - 0.024, LAT + 0.0144), (40, LON - 0.012, LAT + 0.0072),
           (15, LON + 0.012, LAT - 0.0072)]                                                     # this pass, from the NW
    return [(now - a, x, y) for a, x, y in old + loop + cur]


class LapsFake:
    with_times = True

    def __init__(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                now = time.time()
                if self.path.startswith('/status'):
                    body = {'health': 'ready', 'notice': ''}
                elif self.path.startswith('/details'):
                    pts = laps(now)
                    body = {'rows': [{'label': 'Aircraft', 'value': 'Eurofighter Typhoon'}], 'trail': [[x, y] for _, x, y in pts]}
                    if outer.with_times:
                        body['trailTime'] = [int(t * 1000) for t, _, _ in pts]
                else:
                    e = {'id': 'air:43c6d8', 'label': 'COBRA011', 'quality': 'observed', 'observedAt': base.iso(now - 30),
                         'variant': 'mil-fighter', 'altFt': 15000, 'position': {'lon': LON, 'lat': LAT, 'headingDeg': 135}}
                    body = t430.envelope('air', [e], nextPollAfterMs=3000)
                raw = json.dumps(body).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def approach_angle(d):
    """Screen angle (degrees, 0 = from the west, 90 = from the north) the line comes into its end from, ~30 px back."""
    nums = [float(v) for v in re.findall(r'-?\d+(?:\.\d+)?', d)]
    pts = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
    end = pts[-1]
    back = next(p for p in reversed(pts) if math.dist(p, end) >= 30)
    return math.degrees(math.atan2(end[1] - back[1], end[0] - back[0]))


@unittest.skipUnless(base.sync_playwright and (base.VENDOR / 'leaflet/dist/leaflet.js').is_file(),
                     'needs Chromium and a local copy of Leaflet 1.9.4 (TPA_TEST_VENDOR_DIR)')
class TrailLaps(pe.PlanesExtras):
    test_planes_page_shows_extras_and_trail = test_main_page_keeps_the_simple_box = None

    @classmethod
    def setUpClass(cls):
        real = pe.AirFake
        pe.AirFake = LapsFake
        try:
            super().setUpClass()
        finally:
            pe.AirFake = real

    def angle(self):
        with base.sync_playwright() as p:
            b, page, errors, _ = self.open_box(p, '/')
            page.wait_for_selector('path.plane-trail', timeout=8000)
            time.sleep(2.5)
            d = page.evaluate("document.querySelector('path.plane-trail').getAttribute('d')")
            b.close()
            self.assertEqual(errors, [])
            return approach_angle(d)

    def test_1_with_times_the_trail_comes_in_along_this_pass(self):
        self.air.with_times = True
        a = self.angle()
        self.assertTrue(25 <= a <= 70, f'comes in from the north-west (about 45 deg on screen), got {a:.0f}')

    def test_2_fault_without_times_it_comes_in_along_the_old_pass(self):
        self.air.with_times = False
        a = self.angle()
        self.assertLess(a, 25, f'the old rule: in along the earlier pass from the west, got {a:.0f}')


if __name__ == '__main__':
    unittest.main()
