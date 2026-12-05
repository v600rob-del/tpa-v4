"""HQ 4.129.1 (Rob 5 Dec 2026 13:34: "are these photo negatives now?"). On the cream look each panel is flipped light-for-dark
and its pictures flipped back. A picture inside something already flipped back (the menu's layer icons, the welcome board)
was flipped a third time and showed as a negative. Every picture must now be flipped an even number of times."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_motion_4100 as base  # noqa: E402

FLIPS = """() => { const flips = el => { let n = 0; for (let x = el; x && x !== document; x = x.parentElement)
    if (/invert/.test(getComputedStyle(x).filter)) n++; return n; };
  return [...document.querySelectorAll('img')].filter(i => flips(i) % 2).map(i => i.src.split('/').pop()); }"""


@unittest.skipUnless(base.sync_playwright and (base.VENDOR / 'leaflet/dist/leaflet.js').is_file(),
                     'needs Chromium and a local copy of Leaflet 1.9.4 (TPA_TEST_VENDOR_DIR)')
class CreamPictures(base.Motion):
    for _n in [n for n in dir(base.Motion) if n.startswith('test')]:
        locals()[_n] = None
    del _n

    def test_no_picture_shown_as_a_negative(self):
        with base.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            page.goto(f'http://127.0.0.1:{self.port}/')
            page.wait_for_selector('#tpa-welcome:not(.hidden)')
            self.assertTrue(page.evaluate("document.documentElement.classList.contains('cream')"))
            self.wait(page, "document.querySelectorAll('.layer-icon .menu-pic').length>=3", 15)
            self.assertEqual(page.evaluate(FLIPS), [], 'pictures flipped an odd number of times (negatives)')
            browser.close()


if __name__ == '__main__':
    unittest.main()
