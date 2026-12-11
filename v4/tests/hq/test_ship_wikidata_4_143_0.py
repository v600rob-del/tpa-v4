"""HQ 4.143.0 (Rob 11 Dec 2026 22:46, "Wikidata exact match"): a ship's own photo found through Wikidata by its IMO number
(always trusted) or its MMSI (trusted only when the name agrees: an MMSI can pass to another boat). Pretend Wikidata and
Commons; nothing leaves this PC."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PACKAGE = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('photos_t', PACKAGE / 'v4/hq/photos.py')
photos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(photos)

JPEG = b'\xff\xd8\xff\xe0' + b'0' * 200


def page(title):
    return {'title': title, 'imageinfo': [{'thumburl': 'https://upload.test/' + title, 'mime': 'image/jpeg',
                                           'descriptionurl': 'https://commons.test/' + title, 'timestamp': '2020-01-01T00:00:00Z',
                                           'extmetadata': {'LicenseShortName': {'value': 'CC BY-SA 4.0'},
                                                           'Artist': {'value': 'A. Photographer'}}}]}


class Fake:
    def __init__(self, wikidata_rows, folders):
        self.rows, self.folders, self.asked = wikidata_rows, folders, []

    def __call__(self, url, limit):
        self.asked.append(url)
        if url.startswith('https://upload.test/'):
            return JPEG
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if url.startswith(photos.WIKIDATA):
            return json.dumps({'results': {'bindings': self.rows}}).encode()
        if q.get('generator') == 'categorymembers':
            cat = q['gcmtitle'][9:]
            return json.dumps({'query': {'pages': [page(f) for f in self.folders.get(cat, [])]}}).encode()
        if q.get('list') == 'categorymembers':
            return json.dumps({'query': {'categorymembers': []}}).encode()
        if q.get('titles'):
            return json.dumps({'query': {'pages': [page(q['titles'])]}}).encode()
        return b'{}'


def v(x):
    return {'value': x}


class ShipWikidata(unittest.TestCase):
    def finder(self, rows, folders, got):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = Fake(rows, folders)
        return photos.ShipFinder(self.tmp.name, fetch=self.fake, start=False, folder_for=lambda m: got)

    def tearDown(self):
        self.tmp.cleanup()

    def test_mmsi_match_with_the_same_name(self):
        f = self.finder([{'s': v('Q1'), 'cat': v('Wight Light (ship, 2008)'), 'label': v('Wight Light')}],
                        {'Wight Light (ship, 2008)': ['File:Wight Light at Lymington.jpg']},
                        {'category': '', 'image': '', 'imo': '', 'name': 'WIGHT LIGHT'})
        rec = f.find('S235060255')
        self.assertEqual(rec['state'], 'found')
        self.assertEqual(rec['title'], 'File:Wight Light at Lymington.jpg')
        self.assertEqual(rec['shiprules'], photos.SHIP_RULES)
        self.assertTrue(any('P587' in u and '235060255' in u for u in self.fake.asked))

    def test_mmsi_match_with_another_name_is_not_used(self):
        f = self.finder([{'s': v('Q2'), 'cat': v('Old Boat (ship, 1960)'), 'label': v('Old Boat')}],
                        {'Old Boat (ship, 1960)': ['File:Old Boat.jpg']},
                        {'category': '', 'image': '', 'imo': '', 'name': 'YARMOUTH BELLE'})
        self.assertEqual(f.find('S235058408')['state'], 'none')

    def test_imo_match_is_trusted_whatever_the_name(self):
        f = self.finder([{'s': v('Q3'), 'byimo': v('1'), 'img': v('http://commons.wikimedia.org/wiki/Special:FilePath/Pride%20of%20Kent.jpg'),
                          'label': v('Spirit of Britain')}], {},
                        {'category': '', 'image': '', 'imo': '9524231', 'name': 'PRIDE OF KENT'})
        rec = f.find('S235082191')
        self.assertEqual(rec['state'], 'found')
        self.assertEqual(rec['title'], 'File:Pride of Kent.jpg')

    def test_nothing_known(self):
        f = self.finder([], {}, {'category': '', 'image': '', 'imo': '', 'name': 'NOBODY'})
        self.assertEqual(f.find('S235000001')['state'], 'none')

    def test_older_no_photo_answers_are_looked_up_again(self):
        f = self.finder([], {}, {})
        self.assertFalse(f.fresh({'state': 'none', 'at': 9e12}))
        self.assertTrue(f.fresh({'state': 'none', 'at': 9e12, 'shiprules': photos.SHIP_RULES}))

    def test_small_boat_typicals(self):
        for k in ('small-pass', 'small-cargo', 'small-other'):
            self.assertIn(k, photos.SHIP_TYPICAL)
            self.assertLessEqual(len(k), 12)                    # the photo address allows up to 12 letters
        f = self.finder([], {}, {})
        self.assertIsNone(f.image('T_small-cargo.jpg'))         # a valid name (not kept yet), not refused


if __name__ == '__main__':
    unittest.main()
