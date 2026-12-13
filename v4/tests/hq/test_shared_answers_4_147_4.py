"""HQ 4.147.4 (Rob 13 Dec 2026 23:34 "check everything is ok": tpa-hq at 151 MB of 200 MB, from 24 MB two days before):
shared answers are dropped as soon as they expire, and what is kept stays under SHARED_MAX_BYTES."""
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[3]
os.environ.setdefault('TPA_HQ_ENGINES', '')
spec = importlib.util.spec_from_file_location('serve_hq_t', PACKAGE / 'v4/hq/serve_hq.py')
hq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hq)


class SharedAnswers(unittest.TestCase):
    def setUp(self):
        hq.SHARED.clear()

    def test_expired_answers_go_at_once(self):
        # 700 different areas, each answered once: before, all 600 were kept until the 601st; now only live ones stay
        for i in range(700):
            hq.shared_snapshot('bus', f'west={i/100:.4f}&south=51.0000&east={i/100+0.01:.4f}&north=51.0100&cell=0.0039', lambda q: b'x' * 1000)
        live = sum(1 for t, _ in hq.SHARED.values() if t > time.monotonic())
        self.assertEqual(len(hq.SHARED), live)              # nothing expired is kept
        now = time.monotonic() + 60                          # a minute later, the next answer clears the lot
        hq.SHARED[('bus', 'later')] = (now + 4, b'y')
        hq.trim_shared(now)
        self.assertEqual(list(hq.SHARED), [('bus', 'later')])

    def test_size_limit(self):
        old = hq.SHARED_MAX_BYTES
        hq.SHARED_MAX_BYTES = 10_000
        try:
            now = time.monotonic()
            for i in range(20):
                hq.SHARED[('bus', str(i))] = (now + 100 + i, b'z' * 1000)
            hq.trim_shared(now)
            self.assertLessEqual(sum(len(r) for _, r in hq.SHARED.values()), 10_000)
            self.assertIn(('bus', '19'), hq.SHARED)          # the newest are kept
            self.assertNotIn(('bus', '0'), hq.SHARED)
        finally:
            hq.SHARED_MAX_BYTES = old

    def test_sharing_still_works(self):
        calls = []
        q = 'west=-0.1250&south=51.5000&east=-0.1211&north=51.5039&cell=0.0039'
        for _ in range(3):
            hq.shared_snapshot('bus', q, lambda a: calls.append(a) or b'{"answer":1}')
        self.assertEqual(len(calls), 1)                       # one engine call, shared by all three


if __name__ == '__main__':
    unittest.main()
