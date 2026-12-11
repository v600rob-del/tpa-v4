"""HQ 4.144.0 (Rob 11 Dec 2026 23:04, ticked "Name match with sense check" and "Hand-checked London list"): a boat's photo
found by its exact name only when its size or the photo's place fits, and the hand-checked MMSI list. Pretend Commons and
Wikidata; nothing leaves this PC."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PACKAGE = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('photos_n', PACKAGE / 'v4/hq/photos.py')
photos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(photos)

JPEG = b'\xff\xd8\xff\xe0' + b'0' * 200
TEDDINGTON = (51.426, -0.333)
THAMES_CITY = (51.507, -0.100)
CARIBBEAN = (17.0, -61.8)


def page(title, pid, where=None):
    p = {'title': title, 'pageid': pid,
         'imageinfo': [{'thumburl': 'https://upload.test/' + str(pid), 'mime': 'image/jpeg', 'descriptionurl': 'https://c.test/' + title,
                        'timestamp': '2021-01-01T00:00:00Z', 'extmetadata': {'LicenseShortName': {'value': 'CC BY-SA 2.0'},
                                                                              'Artist': {'value': 'Someone'}}}]}
    if where:
        p['coordinates'] = [{'lat': where[0], 'lon': where[1]}]
    return p


class Commons:
    """folders: name -> {'files': [(title, where)], 'q': Q-id or None}; loose: [(title, where)]; wd: Q -> facts rows"""
    def __init__(self, folders, loose=(), wd=None):
        self.folders, self.loose, self.wd, self.asked = folders, list(loose), wd or {}, []
        self.pid = {}
        n = 100
        for name, f in folders.items():
            for t, w in f['files']:
                n += 1
                self.pid[n] = (t, w)
                f.setdefault('ids', []).append(n)
        for t, w in self.loose:
            n += 1
            self.pid[n] = (t, w)

    def __call__(self, url, limit):
        self.asked.append(url)
        if url.startswith('https://upload.test/'):
            return JPEG
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if url.startswith(photos.WIKIDATA):
            rows = []
            for qid, facts in self.wd.items():
                if 'wd:' + qid in q['query']:
                    rows.append({'s': {'value': 'http://www.wikidata.org/entity/' + qid}, **{k: {'value': v} for k, v in facts.items()}})
            return json.dumps({'results': {'bindings': rows}}).encode()
        out = {}
        if q.get('list') == 'search':                          # folders by name
            want = q['srsearch'].split('"')[1].lower()
            out = {'query': {'search': [{'title': 'Category:' + n} for n in self.folders if want in n.lower()]}}
        elif q.get('generator') == 'search':                   # loose files by name
            want = q['gsrsearch'].split('"')[1].lower()
            pages = []
            for pid, (t, w) in self.pid.items():
                if want in t.lower() and not any(pid in f.get('ids', []) for f in self.folders.values()):
                    pages.append(page(t, pid, w))
            out = {'query': {'pages': pages}}
        elif q.get('generator') == 'categorymembers':
            f = self.folders.get(q['gcmtitle'][9:], {})
            out = {'query': {'pages': [page(self.pid[i][0], i) for i in f.get('ids', [])]}}
        elif q.get('prop') == 'pageprops':
            pages = []
            for t in q['titles'].split('|'):
                f = self.folders.get(t[9:], {})
                pages.append({'title': t, **({'pageprops': {'wikibase_item': f['q']}} if f.get('q') else {})})
            out = {'query': {'pages': pages}}
        elif q.get('prop') == 'coordinates':
            out = {'query': {'pages': [page(self.pid[int(i)][0], int(i), self.pid[int(i)][1]) for i in q['pageids'].split('|')]}}
        elif q.get('titles') and 'imageinfo' in q.get('prop', ''):
            out = {'query': {'pages': [page(q['titles'], 999)]}}
        elif q.get('list') == 'categorymembers':
            out = {'query': {'categorymembers': []}}
        return json.dumps(out).encode()


METRE = 'http://www.wikidata.org/entity/Q11573'


class NameMatch(unittest.TestCase):
    def finder(self, commons, got):
        self.tmp = tempfile.TemporaryDirectory()
        return photos.ShipFinder(self.tmp.name, fetch=commons, start=False, folder_for=lambda m: dict(got, mmsi=m))

    def tearDown(self):
        self.tmp.cleanup()

    def star_clipper(self):
        return Commons({'Star Clipper (ship, 1991)': {'files': [('File:Star Clipper at Tower Pier.jpg', THAMES_CITY)], 'q': 'Q10'},
                        'Star Clipper (ship, 1992)': {'files': [('File:Star Clipper in Antigua.jpg', CARIBBEAN)], 'q': 'Q11'}},
                       wd={'Q10': {'amt': '25', 'unit': METRE}, 'Q11': {'amt': '115.5', 'unit': METRE}})

    def test_same_name_picks_the_one_whose_size_fits(self):
        f = self.finder(self.star_clipper(), {'name': 'STAR CLIPPER', 'lat': 51.5, 'lon': -0.08, 'length': 26})
        rec = f.find('S235000101')
        self.assertEqual(rec['state'], 'found')
        self.assertEqual(rec['title'], 'File:Star Clipper at Tower Pier.jpg')
        self.assertEqual(rec['probably'], 'same name and size')
        self.assertTrue(f.public('S235000101', rec)['like'].startswith('Probably this boat'))

    def test_the_cruise_ship_gets_its_own(self):
        f = self.finder(self.star_clipper(), {'name': 'STAR CLIPPER', 'lat': 50.1, 'lon': -5.0, 'length': 115})
        self.assertEqual(f.find('S249000102')['title'], 'File:Star Clipper in Antigua.jpg')

    def test_place_check_when_no_size_is_known(self):
        c = Commons({'Hurricane Clipper (ship, 2001)': {'files': [('File:Hurricane Clipper at Greenwich.jpg', (51.48, -0.01))], 'q': None}})
        f = self.finder(c, {'name': 'HURRICANE CLIPPER', 'lat': 51.50, 'lon': -0.05, 'length': None})
        rec = f.find('S235000103')
        self.assertEqual(rec['probably'], 'same name, photographed nearby')

    def test_no_check_passes_no_photo(self):
        c = Commons({'Hurricane Clipper (ship, 2001)': {'files': [('File:Hurricane Clipper.jpg', None)], 'q': None}})
        f = self.finder(c, {'name': 'HURRICANE CLIPPER', 'lat': 51.50, 'lon': -0.05, 'length': None})
        self.assertEqual(f.find('S235000104')['state'], 'none')

    def test_wikidata_says_another_boat(self):
        c = Commons({'Hurricane Clipper (ship, 2001)': {'files': [('File:Hurricane Clipper.jpg', THAMES_CITY)], 'q': 'Q12'}},
                    wd={'Q12': {'mmsi': '235999999', 'amt': '38', 'unit': METRE}})
        f = self.finder(c, {'name': 'HURRICANE CLIPPER', 'lat': 51.50, 'lon': -0.05, 'length': 38})
        self.assertEqual(f.find('S235000105')['state'], 'none')

    def test_loose_photo_taken_nearby(self):
        c = Commons({}, loose=[('File:Yarmouth Belle - geograph.org.uk - 2588944.jpg', TEDDINGTON),
                               ('File:Yarmouth Belle at Great Yarmouth 1905.jpg', (52.6, 1.73))])
        f = self.finder(c, {'name': 'YARMOUTH BELLE', 'lat': 51.413, 'lon': -0.309, 'length': 28})
        rec = f.find('S235058408')
        self.assertEqual(rec['title'], 'File:Yarmouth Belle - geograph.org.uk - 2588944.jpg')
        self.assertEqual(rec['probably'], 'same name, photographed nearby')

    def test_loose_photo_far_away_is_not_used(self):
        c = Commons({}, loose=[('File:Yarmouth Belle at Great Yarmouth 1905.jpg', (52.6, 1.73))])
        f = self.finder(c, {'name': 'YARMOUTH BELLE', 'lat': 51.413, 'lon': -0.309, 'length': 28})
        self.assertEqual(f.find('S235058408')['state'], 'none')

    def test_one_word_names_get_no_loose_photo(self):
        c = Commons({}, loose=[('File:Dover harbour.jpg', (51.12, 1.31))])
        f = self.finder(c, {'name': 'DOVER', 'lat': 51.12, 'lon': 1.32, 'length': 30})
        self.assertEqual(f.find('S235000106')['state'], 'none')

    def test_name_must_match_exactly(self):
        c = Commons({'Star Clipper II (ship, 2005)': {'files': [('File:Star Clipper II.jpg', THAMES_CITY)], 'q': None}})
        f = self.finder(c, {'name': 'STAR CLIPPER', 'lat': 51.5, 'lon': -0.1, 'length': 26})
        self.assertEqual(f.find('S235000107')['state'], 'none')

    def test_hand_checked_list_wins(self):
        c = Commons({'Celestial Clipper (ship 2023)': {'files': [('File:Celestial Clipper.jpg', None)], 'q': None}})
        old = dict(photos.SHIP_LIST)
        photos.SHIP_LIST['235000108'] = {'name': 'CELESTIAL CLIPPER', 'category': 'Celestial Clipper (ship 2023)'}
        try:
            f = self.finder(c, {'name': 'CELESTIAL CLIPPER', 'lat': None, 'lon': None, 'length': None})
            rec = f.find('S235000108')
            self.assertEqual(rec['title'], 'File:Celestial Clipper.jpg')
            self.assertNotIn('probably', rec)                  # checked by hand: no "Probably" label
        finally:
            photos.SHIP_LIST.clear()
            photos.SHIP_LIST.update(old)


class Historic(unittest.TestCase):
    # 4.145.0 (Rob 11 Dec 2026 23:27): historic ships' photos through their Wikidata item
    def test_historic_photo_through_wikidata(self):
        c = Commons({'HMS Belfast (ship, 1938)': {'files': [('File:HMS Belfast from Tower Bridge.jpg', None)], 'q': None}},
                    wd={'Q757178': {'cat': 'HMS Belfast (ship, 1938)'}})
        with tempfile.TemporaryDirectory() as d:
            f = photos.ShipFinder(d, fetch=c, start=False, folder_for=lambda m: {'mmsi': m, 'category': '', 'wikidata': 'Q757178',
                                                                                   'name': 'HMS Belfast', 'historic': True})
            self.assertEqual(f.key('H757178'), 'H757178')
            rec = f.find('H757178')
            self.assertEqual(rec['state'], 'found')
            self.assertEqual(rec['file'], 'H757178.jpg')
            self.assertNotIn('probably', rec)
            self.assertIsNotNone(f.image('H757178.jpg'))
            self.assertIsNone(f.image('H75717x.jpg'))

    def test_main_picture_first(self):
        # 4.145.1: the folder's newest file was a wide Tower Bridge view (sky when cropped) - the main picture wins
        c = Commons({'HMS Belfast (ship, 1938)': {'files': [('File:Tower Bridge and the River Thames with HMS Belfast.jpg', None)], 'q': None}},
                    wd={'Q757178': {'cat': 'HMS Belfast (ship, 1938)', 'img': 'http://commons.wikimedia.org/wiki/Special:FilePath/HMS%20Belfast%20main.jpg'}})
        with tempfile.TemporaryDirectory() as d:
            f = photos.ShipFinder(d, fetch=c, start=False, folder_for=lambda m: {'mmsi': m, 'category': '', 'wikidata': 'Q757178', 'name': 'HMS Belfast'})
            self.assertEqual(f.find('H757178')['title'], 'File:HMS Belfast main.jpg')

    def test_hand_added_folder(self):
        c = Commons({'Tattershall Castle (ship, 1934)': {'files': [('File:Tattershall Castle.jpg', None)], 'q': None}})
        with tempfile.TemporaryDirectory() as d:
            f = photos.ShipFinder(d, fetch=c, start=False, folder_for=lambda m: {'mmsi': m, 'category': 'Tattershall Castle (ship, 1934)',
                                                                                   'wikidata': '', 'name': 'Tattershall Castle'})
            self.assertEqual(f.find('H900001')['title'], 'File:Tattershall Castle.jpg')

class ShipList(unittest.TestCase):
    def test_the_london_list_loads(self):
        lst = photos.load_ship_list()
        self.assertGreaterEqual(len(lst), 48)
        self.assertEqual(lst['235058408']['category'], 'Yarmouth Belle (ship, 1892)')
        self.assertTrue(all(v.get('category') and '(' in v['category'] for v in lst.values()))

if __name__ == '__main__':
    unittest.main()
