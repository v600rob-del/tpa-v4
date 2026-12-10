"""tpa-carriages-missing (10 Dec 2026): each reason is told apart, and nothing in the data folder is changed."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

V4 = Path(__file__).resolve().parents[2]
CHECK = V4 / 'server' / 'tpa-carriages-missing'


class Missing(unittest.TestCase):
    def run_check(self, folder):
        env = {**os.environ, 'TPA_CHECK_DATA': str(folder), 'TPA_CHECK_ENGINE': str(V4 / 'engines/rail/rail_engine.py')}
        return subprocess.run([sys.executable, '-'], input=CHECK.read_text(), env=env, capture_output=True, text=True, timeout=60)

    def test_each_reason(self):
        now = time.time()
        uk = datetime.fromtimestamp(now, ZoneInfo('Europe/London'))
        day, before = uk.strftime('%Y-%m-%d'), (uk - timedelta(days=1)).strftime('%Y-%m-%d')

        def feed(head, a=-30, b=60, o='KNGX', d='LEEDS'):
            return json.dumps({'v': 2, 'h': head, 'al': [[now + a * 60, now + b * 60, '', 1, '801', [], '801201', o, d]], 'o': o, 'd': d, 'f': {}})

        def train(head, uid, toc='61', **more):
            return {'headcode': head, 'uid': uid, 'day': day if uid else '', 'toc': toc, 'when': now - 60, 'station': 'York', 'terminated': False, **more}
        files = {
            'trains-last-30-min.json': {'savedAt': now, 'trains': {
                'a': train('1A01', 'P00001'), 'b': train('1A02', 'P00002'), 'c': train('1A03', 'P00003'), 'd': train('1A04', ''),
                'e': train('5A05', 'P00005'), 'f': train('1A06', 'P00006', terminated=True), 'g': train('2L07', 'P00007', toc='30'),
                'h': train('1A08', 'P00008'), 'i': train('1Z09', '', toc=''), 'j': train('1A10', '')}},
            'train-units.json': {'savedAt': now, 'trains': {
                f'P00001|{day}': feed('1A01'), f'P00002|{before}': feed('1A02'), f'X00003|{day}': feed('1A03'),
                f'P00008|{before}': feed('1A08', -1470, -1380),        # yesterday's run: a different train, not a date mix-up
                f'P00010|{day}': feed('1A10')}},
            'booked-classes.json': {'days': {day: {
                **{f'P0000{n}': ['EMU', '801'] for n in (1, 2, 3, 5, 8)}, '#stops': {f'P0000{n}': 'KNGX,1,1;YORK,2,2;LEEDS,3,3' for n in (1, 2, 3, 5, 8)},
                '#headOf': {'X00003': '1A03|GR'}, '#uidOf': {'1A10|GR': 'P00010'}}}},
            'station-reference.json': {'stations': {'54311': [51.5, -0.1, "King's Cross"], '7415': [53.8, -1.5, 'Leeds']},
                                       'tiplocs': {'KNGX': '54311', 'LEEDS': '07415'}}}
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in files.items():
                (Path(tmp) / name).write_text(json.dumps(body))

            def prints():
                return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(tmp).iterdir()}
            was = prints()
            got = self.run_check(tmp)
            self.assertEqual(got.returncode, 0, got.stderr + got.stdout)
            self.assertEqual(prints(), was)
        line = {x.split()[0]: x for x in got.stdout.splitlines() if x.startswith('  ') and x.split()[0][1:2].isalpha()}
        self.assertIn(f'| otherday {before}', line['1A02'])
        self.assertIn("| otherid X00003 King's Cross to Leeds", line['1A03'])
        self.assertTrue(line['1A04'].endswith('| nolink'))
        self.assertIn('empty train', line['5A05'])
        self.assertTrue(line['5A05'].endswith('| nothing') and line['1A08'].endswith('| nothing'))
        self.assertIn('LNER: 2 of 7 have details', got.stdout)              # 1A10 is looked up as the engine does it
        for not_listed in ('1A01', '1A06', '1A10', '2L07'):                 # has details; finished; a company that sends none
            self.assertNotIn(not_listed, line)
        self.assertIn('"Unknown" company trains: no code passenger 1', got.stdout)

    def test_says_so_when_a_file_is_not_there(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = self.run_check(tmp)
        self.assertEqual(got.returncode, 1)
        self.assertIn('could not finish (nothing was changed)', got.stdout)
        self.assertIn('COPY TO HERE', got.stdout)


if __name__ == '__main__':
    unittest.main()
