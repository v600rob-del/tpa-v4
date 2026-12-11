"""TPA v4 SHIPS ENGINE 0.1 - separate process, sea lane only (Rob 11 Dec 2026: "So we should be good to add boats").

Data: Open Waters AIS (https://openwaters.io/ais/), personal access (Open Waters, 11 Dec 2026: fine "while it stays
noncommercial and within the published limits"). Our free personal token is TPA_SEA_KEY (sudo bash tpa-setup-ships).
Open Waters passes on ships heard by AISHub, its own volunteer receivers and others.

Rob's choices (11 Dec 2026, tick boxes):
  - which: ships near the UK coast (within 12 nautical miles) and in UK ports, small pleasure boats, navigation marks and
    search-and-rescue aircraft. "UK waters" = data/uk-waters.json (UK land, so rivers and docks count, and 12 nautical
    miles round it; made by tools/make_uk_waters.py from HQ's own outline).
  - box: name and type, speed and status, destination and ETA, a photo or type picture.
    More details: flag and home port, size and year built, owner or operator, IMO, MMSI and call sign.
Left out: anything whose report came from aisstream.io (no published reuse terms; it closes on 31 Dec 2026), AIS base
stations and fishing gear.

How it fetches: the whole of UK waters in 2-degree boxes (a box over 500 ships is asked again in quarters, and
remembered), one request at a time with a gap, a round every ROUND_SECONDS while someone is looking (every IDLE_SECONDS
otherwise). Open Waters' limit is 120 requests a minute; a round is about 30. A ship's details (destination, flag, size,
photo folder) are asked only when its box is opened, and kept for an hour.
Honesty: ships are shown where they last reported; moving ships glide on at their reported speed for at most two
minutes. Moving ships unheard for 30 minutes are dropped; still ones after 6 hours; navigation marks after 7 days.
127.0.0.1 only. Read-only. Standard library only.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import re
import threading
import time
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import Request, urlopen

ENGINE_VERSION = '0.3.0'   # 0.3.0 (Rob 11 Dec 2026 23:27): historic ships that never move (HMS Belfast, Cutty Sark...) shown with the live ones, with their own box and Find a place; 0.2.1 (Rob 11 Dec 2026 23:04): HQ's photo finder also gets where the boat is and its length (same-name sense check); 0.2.0 (Rob 11 Dec 2026 22:46, YARMOUTH BELLE on the Thames): a boat under 45 m gets a small-boat typical photo (never an ocean freighter); the destination said to be as typed by the crew; 0.1.3 (Rob 11 Dec 17:06): port codes said as names (GBSOU -> Southampton), types with a capital letter; 0.1.2 (Rob 11 Dec 16:54-17:00): HQ's photo finder also gets the IMO number (Commons files ships under it); 0.1.1 (live look 11 Dec 16:46): the ETA ships send (month-day hours:minutes) said properly; a past ETA not shown
COMPONENT = 'sea'
CONTRACT = '1.0'
ATTRIBUTION = ('Ships: Open Waters AIS (openwaters.io/ais) - contains information from the Open Waters AIS volunteer '
               'database (ODbL 1.0); Data: AISHub contributors')
_TEST = os.environ.get('TPA_SEA_TEST_URL', '').strip().rstrip('/')
BASE = _TEST or 'https://ais.openwaters.io'
KEY = (os.environ.get('TPA_SEA_KEY') or '').strip()
UA = f'TPA-live-map/sea-{ENGINE_VERSION} (https://tpalive.co.uk; tpaprojectuk@gmail.com)'
ROUND_SECONDS = max(1 if _TEST else 30, int(os.environ.get('TPA_SEA_ROUND_SECONDS', '60') or 60))
IDLE_SECONDS = max(ROUND_SECONDS, int(os.environ.get('TPA_SEA_IDLE_SECONDS', '300') or 300))
DEMAND_WINDOW = 180
GAP = 0.0 if _TEST else 0.6               # seconds between requests (Open Waters: 120 a minute)
CAP = 500                                 # Open Waters' most ships in one answer
MIN_BOX = 0.5                             # degrees: boxes are not split smaller than this
MOVING_KEEP = 30 * 60
STILL_KEEP = 6 * 3600
MARK_KEEP = 7 * 86400
STALE_AFTER = 10 * 60
MAX_PER_VIEW = 700
MAX_VIEW_SPAN = 3.6                       # degrees of latitude: wider views say "Zoom in to see ships"
DETAIL_KEEP = 3600
DETAIL_FAIL_KEEP = 600
GLIDE_SECONDS = 120
PAGE_POLL_MS = 15000
KNOT = 0.514444

HERE = Path(__file__).resolve().parent
WATERS = json.loads((HERE / 'data' / 'uk-waters.json').read_text(encoding='utf-8'))
# 0.3.0 (Rob 11 Dec 2026 23:27, "famous ships docked in the UK that never move ... great to have on the map for tourists"):
# data/historic-ships.json - from Wikidata, each checked against the National Historic Ships UK register (see its "about")
try:
    HISTORIC = [h for h in json.loads((HERE / 'data' / 'historic-ships.json').read_text(encoding='utf-8')).get('ships', [])
                if isinstance(h, dict) and re.fullmatch(r'H\d{1,10}', str(h.get('id'))) and isinstance(h.get('lat'), (int, float))
                and isinstance(h.get('lon'), (int, float)) and isinstance(h.get('name'), str)]
except (OSError, ValueError):
    HISTORIC = []
HISTORIC_BY_ID = {h['id']: h for h in HISTORIC}
HISTORIC_STATUS = {'museum': 'Preserved historic ship, kept here', 'indoors': 'Kept indoors in a museum',
                   'sails': 'Heritage ship that still sails at times (shown live when it does)', 'restoring': 'Being restored'}
LIVE_TWIN_KM = 5   # a heritage ship that sails is not drawn twice: its marker is hidden while it shows live this close
SHIP_PREFIX = re.compile(r'^(hms|hmy|hmas|ss|ps|ts|rrs|rnlb|mv|ms|sy|hqs)\s+')


def plain_name(name) -> str:
    n = re.sub(r'[^a-z0-9 ]', '', str(name or '').lower()).strip()
    return re.sub(r'\s+', ' ', SHIP_PREFIX.sub('', n))


def km(a1, o1, a2, o2) -> float:
    p1, p2 = math.radians(a1), math.radians(a2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(o2 - o1) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(h)))


def live_twin(h, ships, now) -> bool:
    """A heritage ship that sails (kind 'sails') showing live right now: by its MMSI, or its name within LIVE_TWIN_KM."""
    want = plain_name(h['name'])
    for x in ships:
        if now - x['seen'] > (MOVING_KEEP if x['moving'] else STILL_KEEP):
            continue
        if (h.get('mmsi') and x['mmsi'] == h['mmsi']) or (plain_name(x['name']) == want and km(h['lat'], h['lon'], x['lat'], x['lon']) <= LIVE_TWIN_KM):
            return True
    return False


def historic_entities(s, w, n, e, ships, now) -> list:
    out = []
    for h in HISTORIC:
        if not (s <= h['lat'] <= n and w <= h['lon'] <= e):
            continue
        if h.get('kind') == 'sails' and live_twin(h, ships, now):
            continue
        out.append({'id': 'sea:' + h['id'], 'label': h['name'][:80], 'position': {'lon': h['lon'], 'lat': h['lat'], 'headingDeg': None},
                    'quality': 'observed', 'observedAt': iso(now), 'variant': 'historic'})
    return out


def historic_details(eid: str) -> dict:
    h = HISTORIC_BY_ID.get(eid[4:] if eid.startswith('sea:') else eid)
    out = {'component': COMPONENT, 'id': eid, 'rows': []}
    if not h:
        out['note'] = 'Not found.'
        return out
    rows = out['rows']
    what = str(h.get('what') or 'Historic ship')
    rows.append({'label': 'What it is', 'value': what[:120]})
    if h.get('built') and str(h['built']) not in what:
        rows.append({'label': 'Built', 'value': str(h['built'])[:20]})
    rows.append({'label': 'Where', 'value': str(h.get('where') or '')[:80] + (' (position approximate)' if h.get('approx') else '')})
    rows.append({'label': 'Status', 'value': HISTORIC_STATUS.get(h.get('kind'), 'Preserved historic ship')})
    out['picture'] = 'historic'
    out['flickr'] = h['name'][:40]
    if isinstance(h.get('site'), str) and re.fullmatch(r'https://[A-Za-z0-9.-]+(/[^\s"<>]*)?', h['site']):
        out['visit'] = h['site'][:200]
    return out


def search(q: str) -> dict:
    """0.3.0: Find a place - historic ships by name ("belfast" finds HMS Belfast)."""
    q = plain_name(q)[:60]
    if len(q) < 3:
        return {'results': []}
    starts, inside = [], []
    for h in HISTORIC:
        n = plain_name(h['name'])
        if n.startswith(q) or plain_name(h['name']).replace(' ', '').startswith(q.replace(' ', '')):
            starts.append(h)
        elif q in n:
            inside.append(h)
    return {'results': [{'id': 'sea:' + h['id'], 'label': h['name'], 'lat': h['lat'], 'lon': h['lon']}
                        for h in (sorted(starts, key=lambda h: len(h['name'])) + inside)[:8]]}
_STARTS = [[a for a, _ in row] for row in WATERS['spans']]


def in_waters(lat: float, lon: float) -> bool:
    r = int((lat - WATERS['south']) / WATERS['dLat'])
    c = int((lon - WATERS['west']) / WATERS['dLon'])
    if not (0 <= r < WATERS['rows'] and 0 <= c < WATERS['cols']):
        return False
    i = bisect.bisect_right(_STARTS[r], c) - 1
    return i >= 0 and c < WATERS['spans'][r][i][1]


def _tiles() -> list:
    """2-degree boxes (south, west, north, east) holding any UK waters."""
    out = []
    s0, w0 = WATERS['south'], WATERS['west']
    lat = math.floor(s0)
    while lat < s0 + WATERS['rows'] * WATERS['dLat']:
        lon = math.floor(w0)
        while lon < w0 + WATERS['cols'] * WATERS['dLon']:
            r0 = max(0, int((lat - s0) / WATERS['dLat']))
            r1 = min(WATERS['rows'], int((lat + 2 - s0) / WATERS['dLat']) + 1)
            c0, c1 = int((lon - w0) / WATERS['dLon']), int((lon + 2 - w0) / WATERS['dLon']) + 1
            if any(a < c1 and b > c0 for r in range(r0, r1) for a, b in WATERS['spans'][r]):
                out.append((float(lat), float(lon), float(lat + 2), float(lon + 2)))
            lon += 2
        lat += 2
    return out


TILES = _tiles()
LOCK = threading.Lock()
WAKE = threading.Event()
STATE = {'ships': {}, 'fetchedAt': 0.0, 'lastError': '', 'lastDemandAt': 0.0, 'rounds': 0, 'requests': 0,
         'requestsLastRound': 0, 'errorsLastRound': 0, 'roundSeconds': 0.0, 'skipped': {}, 'split': set(), 'full': 0,
         'consecutiveErrors': 0}
DETAILS = {}                              # mmsi -> (at, dict or None)
DETAIL_LOCK = threading.Lock()


# ---------------------------------------------------------------------------------------------------- reading answers
def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace('+00:00', 'Z')


def when(seen):
    """Open Waters' 'seen' (ISO time, or seconds / milliseconds since 1970) -> seconds since 1970, or None."""
    if seen is None or isinstance(seen, bool):
        return None
    try:
        if isinstance(seen, (int, float)):
            t = seen / 1000.0 if seen > 1e12 else float(seen)
        else:
            t = datetime.fromisoformat(str(seen).strip().replace('Z', '+00:00')).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return t if math.isfinite(t) else None


def num(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        return None
    return float(v)


def clean(v, limit=60) -> str:
    s = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(v or '')).replace('@', ' ')
    return re.sub(r'\s+', ' ', s).strip()[:limit]


def ais_type(v):
    try:
        t = int(v)
    except (TypeError, ValueError):
        return None
    return t if 0 <= t <= 99 else None


def variant(kind: str, t) -> str:
    """The ship's map icon and box picture (one word)."""
    if kind == 'aton':
        return 'mark'
    if kind == 'sar':
        return 'rescue-air'
    if t is None:
        return 'other'
    if 70 <= t <= 79:
        return 'cargo'
    if 80 <= t <= 89:
        return 'tanker'
    if 60 <= t <= 69:
        return 'passenger'
    if 40 <= t <= 49:
        return 'fast'
    if t == 30:
        return 'fishing'
    if t in (31, 32, 52):
        return 'tug'
    if t == 37:
        return 'pleasure'
    if t == 36:
        return 'sailing'
    if t == 51:
        return 'rescue'
    if t == 35:
        return 'military'
    if t in (33, 34, 50, 53, 54, 55, 58, 59):
        return 'service'
    return 'other'


TYPE_WORDS = {30: 'Fishing boat', 31: 'Towing', 32: 'Towing (large tow)', 33: 'Dredging or underwater work', 34: 'Diving',
              35: 'Military', 36: 'Sailing boat', 37: 'Pleasure boat', 50: 'Pilot boat', 51: 'Search and rescue vessel',
              52: 'Tug', 53: 'Port tender', 54: 'Anti-pollution vessel', 55: 'Law enforcement', 58: 'Medical transport',
              59: 'Non-combatant ship'}


def type_words(kind: str, t) -> str:
    if kind == 'aton':
        return 'Navigation mark'
    if kind == 'sar':
        return 'Search and rescue aircraft'
    if t is None:
        return ''
    if t in TYPE_WORDS:
        return TYPE_WORDS[t]
    if 20 <= t <= 29:
        return 'Wing-in-ground craft'
    if 40 <= t <= 49:
        return 'High-speed craft'
    if 60 <= t <= 69:
        return 'Passenger ship'
    if 70 <= t <= 79:
        return 'Cargo ship'
    if 80 <= t <= 89:
        return 'Tanker'
    if 90 <= t <= 99:
        return 'Other type of ship'
    return ''


NAV = {0: 'Under way', 1: 'At anchor', 2: 'Not under command', 3: 'Restricted in how it can move',
       4: 'Constrained by its draught', 5: 'Moored', 6: 'Aground', 7: 'Fishing', 8: 'Under way, sailing'}


def nav_code(v):
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if isinstance(v, str):
        s = v.strip().lower()
        if s.isdigit():
            return int(s)
        for k, words in ((1, 'anchor'), (5, 'moored'), (6, 'aground'), (7, 'fishing'), (8, 'sailing'),
                         (2, 'not under command'), (0, 'under way')):
            if words in s:
                return k
    return None


def parse_feature(f, now: float, skipped: dict):
    """One Open Waters GeoJSON feature -> our ship, or None (left out: counted in skipped)."""
    if not isinstance(f, dict):
        return None
    p = f.get('properties') if isinstance(f.get('properties'), dict) else {}
    src = str(p.get('source') or '')
    if 'aisstream' in src.lower():
        skipped['aisstream'] = skipped.get('aisstream', 0) + 1
        return None
    kind = str(p.get('kind') or 'vessel').lower()
    if kind not in ('vessel', 'aton', 'sar'):
        skipped[kind[:12]] = skipped.get(kind[:12], 0) + 1
        return None
    mmsi = re.sub(r'\D', '', str(p.get('mmsi') or f.get('id') or ''))
    if not 7 <= len(mmsi) <= 9:
        return None
    g = f.get('geometry') if isinstance(f.get('geometry'), dict) else {}
    c = g.get('coordinates') if isinstance(g.get('coordinates'), list) else []
    lon = num(c[0], -180, 180) if len(c) >= 2 else None
    lat = num(c[1], -90, 90) if len(c) >= 2 else None
    if lon is None or lat is None or not in_waters(lat, lon):
        skipped['outside'] = skipped.get('outside', 0) + 1
        return None
    seen = when(p.get('seen'))
    if seen is None:
        return None
    seen = min(seen, now)
    sog = num(p.get('sog'), 0, 102.2)
    moving = kind != 'aton' and sog is not None and sog >= 1
    keep = MARK_KEEP if kind == 'aton' else MOVING_KEEP if moving else STILL_KEEP
    if now - seen > keep:
        skipped['old'] = skipped.get('old', 0) + 1
        return None
    cog = num(p.get('cog'), 0, 359.99)
    hdg = num(p.get('heading'), 0, 359)
    t = ais_type(p.get('type'))
    name = clean(p.get('name'), 40)
    return {'mmsi': mmsi, 'kind': kind, 'lat': lat, 'lon': lon, 'seen': seen, 'sog': sog, 'cog': cog, 'heading': hdg,
            'type': t, 'name': name, 'nav': nav_code(p.get('nav_status')), 'moving': moving, 'source': src[:60],
            'variant': variant(kind, t)}


# --------------------------------------------------------------------------------------------------------- fetching
def get_json(path: str, timeout: float = 30):
    headers = {'User-Agent': UA, 'Accept': 'application/json'}
    if KEY:
        headers['Authorization'] = 'Bearer ' + KEY
    with urlopen(Request(BASE + path, headers=headers), timeout=timeout) as r:
        raw = r.read(30_000_001)
    if len(raw) > 30_000_000:
        raise ValueError('too-large')
    return json.loads(raw.decode('utf-8'))


def quarters(b):
    s, w, n, e = b
    ms, mw = (s + n) / 2, (w + e) / 2
    return [(s, w, ms, mw), (s, mw, ms, e), (ms, w, n, mw), (ms, mw, n, e)]


def plan() -> list:
    """The boxes to ask this round: each tile, or its remembered quarters."""
    with LOCK:
        split = set(STATE['split'])
    out, todo = [], list(TILES)
    while todo:
        b = todo.pop(0)
        if b in split and b[2] - b[0] > MIN_BOX:
            todo[:0] = quarters(b)
        else:
            out.append(b)
    return out


def fetch_round() -> None:
    started = time.time()
    ships, skipped, requests, errors, full = {}, {}, 0, 0, 0
    todo = plan()
    new_split = set()
    last_error = ''
    while todo:
        b = todo.pop(0)
        requests += 1
        try:
            data = get_json('/v1/vessels?' + urlencode({'bbox': '%g,%g,%g,%g' % b}))
        except HTTPError as e:
            errors += 1
            last_error = f'http-{e.code}'
            if e.code in (401, 403, 429):
                break                                  # not allowed or asked to slow down: stop this round
            continue
        except (URLError, TimeoutError, OSError, ValueError) as e:
            errors += 1
            last_error = 'network-' + type(e).__name__
            continue
        finally:
            if GAP:
                time.sleep(GAP)
        data = data if isinstance(data, dict) else {}
        feats = data.get('features') if isinstance(data.get('features'), list) else []
        if (data.get('truncated') or len(feats) >= CAP) and b[2] - b[0] > MIN_BOX:
            new_split.add(b)
            todo[:0] = quarters(b)
            continue
        if data.get('truncated') or len(feats) >= CAP:
            full += 1
        now = time.time()
        for f in feats:
            s = parse_feature(f, now, skipped)
            if s and (s['mmsi'] not in ships or s['seen'] > ships[s['mmsi']]['seen']):
                ships[s['mmsi']] = s
    with LOCK:
        STATE['split'] |= new_split
        STATE['requests'] += requests
        STATE['requestsLastRound'], STATE['errorsLastRound'], STATE['full'] = requests, errors, full
        STATE['roundSeconds'] = round(time.time() - started, 1)
        STATE['rounds'] += 1
        if errors and errors >= requests:              # nothing came back: keep the ships we had
            STATE['lastError'] = last_error
            STATE['consecutiveErrors'] += 1
            return
        if errors > requests // 4:                     # too patchy to trust: keep what we had, note why
            STATE['lastError'] = f'{errors} of {requests} areas failed ({last_error})'
            STATE['consecutiveErrors'] += 1
            return
        STATE.update(ships=ships, fetchedAt=started, skipped=skipped, lastError=last_error if errors else '',
                     consecutiveErrors=0)
    print(f'Open Waters OK: {len(ships)} ships in UK waters, {requests} areas, {errors} failed, '
          f'{time.time() - started:.1f}s', flush=True)


def poller() -> None:
    last = 0.0
    while True:
        now = time.time()
        with LOCK:
            watched = now - STATE['lastDemandAt'] < DEMAND_WINDOW
            errs = STATE['consecutiveErrors']
        pace = ROUND_SECONDS if watched else IDLE_SECONDS
        if errs:
            pace = min(pace * 2 ** min(errs, 3), 900)  # after failures, ease off (at most 15 minutes)
        if not KEY and not _TEST:
            WAKE.wait(60)
            WAKE.clear()
            continue
        if now - last >= pace:
            last = now
            try:
                fetch_round()
            except Exception as exc:                   # never stop the engine
                with LOCK:
                    STATE['lastError'] = ('error: ' + type(exc).__name__)[:60]
            continue
        WAKE.wait(min(5.0, pace - (now - last)))
        WAKE.clear()


def note_demand() -> None:
    with LOCK:
        quiet = time.time() - STATE['lastDemandAt'] >= DEMAND_WINDOW
        STATE['lastDemandAt'] = time.time()
    if quiet:
        WAKE.set()


# ------------------------------------------------------------------------------------------------------- the map
def health(now: float):
    if not KEY and not _TEST:
        return 'unavailable', 'Ships not set up on this server yet'
    if not STATE['fetchedAt']:
        return 'ready', 'Loading ships…'
    if now - STATE['fetchedAt'] > max(IDLE_SECONDS, ROUND_SECONDS) * 3 + 120:
        return 'stale', 'Ship positions delayed · showing the last ones'
    return 'ready', ''


def parse_bbox(query: str):
    q = parse_qs(query)
    try:
        w, s, e, n = (float(q[k][0]) for k in ('west', 'south', 'east', 'north'))
    except (KeyError, ValueError, IndexError):
        return None
    if not all(math.isfinite(x) for x in (s, w, n, e)) or not (-90 <= s < n <= 90 and -180 <= w < e <= 180):
        return None
    return s, w, n, e


def snapshot(view) -> dict:
    note_demand()
    now = time.time()
    with LOCK:
        h, notice = health(now)
        ships = list(STATE['ships'].values())
        fetched = STATE['fetchedAt']
    frame = {'component': COMPONENT, 'contractVersion': CONTRACT, 'health': h,
             'observedAt': iso(fetched or now), 'receivedAt': iso(fetched or now), 'expiresAt': iso((fetched or now) + 600),
             'nextPollAfterMs': PAGE_POLL_MS, 'attribution': ATTRIBUTION, 'entities': []}
    if notice:
        frame['notice'] = notice
    if view is None or not fetched:
        return frame
    s, w, n, e = view
    if n - s > MAX_VIEW_SPAN:
        frame['notice'] = 'Zoom in to see ships'
        return frame
    frame['entities'].extend(historic_entities(s, w, n, e, ships, now))      # 0.3.0
    inside = [x for x in ships if s <= x['lat'] <= n and w <= x['lon'] <= e and
              now - x['seen'] <= (MARK_KEEP if x['kind'] == 'aton' else MOVING_KEEP if x['moving'] else STILL_KEEP)]
    if len(inside) > MAX_PER_VIEW:
        # the same ships stay from answer to answer (by their own number), moving ones and rescue first
        inside.sort(key=lambda x: (0 if x['kind'] == 'sar' or x['variant'] == 'rescue' else 1 if x['moving'] else 2,
                                   zlib.crc32(x['mmsi'].encode())))
        frame['notice'] = f'Showing {MAX_PER_VIEW} of {len(inside)} ships · zoom in for all'
        inside = inside[:MAX_PER_VIEW]
    for x in inside:
        direction = x['cog'] if x['moving'] and x['cog'] is not None else x['heading']
        entity = {'id': 'sea:' + x['mmsi'], 'label': (x['name'] or type_words(x['kind'], x['type']) or 'Unnamed vessel')[:80],
                  'position': {'lon': round(x['lon'], 6), 'lat': round(x['lat'], 6), 'headingDeg': direction},
                  'quality': 'stale' if now - x['seen'] > STALE_AFTER and x['kind'] != 'aton' else 'observed',
                  'observedAt': iso(x['seen']), 'variant': x['variant']}
        if not x['moving']:
            entity['still'] = True
        if x['moving'] and direction is not None and now - x['seen'] < GLIDE_SECONDS:
            entity['motion'] = {'mode': 'heading', 'speedMps': round(x['sog'] * KNOT, 2), 'maxSeconds': GLIDE_SECONDS}
        frame['entities'].append(entity)
    return frame


# --------------------------------------------------------------------------------------------------------- the box
FLAGS = {'GB': 'United Kingdom', 'IE': 'Ireland', 'IM': 'Isle of Man', 'GG': 'Guernsey', 'JE': 'Jersey', 'GI': 'Gibraltar',
         'NL': 'Netherlands', 'BE': 'Belgium', 'FR': 'France', 'DE': 'Germany', 'DK': 'Denmark', 'NO': 'Norway',
         'SE': 'Sweden', 'FI': 'Finland', 'ES': 'Spain', 'PT': 'Portugal', 'IT': 'Italy', 'GR': 'Greece', 'MT': 'Malta',
         'CY': 'Cyprus', 'PL': 'Poland', 'LT': 'Lithuania', 'LV': 'Latvia', 'EE': 'Estonia', 'IS': 'Iceland', 'FO': 'Faroe Islands',
         'PA': 'Panama', 'LR': 'Liberia', 'MH': 'Marshall Islands', 'BS': 'Bahamas', 'BB': 'Barbados', 'AG': 'Antigua and Barbuda',
         'SG': 'Singapore', 'HK': 'Hong Kong', 'CN': 'China', 'US': 'United States', 'CA': 'Canada', 'RU': 'Russia',
         'TR': 'Turkey', 'KY': 'Cayman Islands', 'BM': 'Bermuda', 'VC': 'Saint Vincent and the Grenadines', 'BZ': 'Belize',
         'KN': 'Saint Kitts and Nevis', 'TG': 'Togo', 'SL': 'Sierra Leone', 'CK': 'Cook Islands', 'PT-MA': 'Madeira'}


def compass(deg) -> str:
    if deg is None:
        return ''
    return ['north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west'][int((deg + 22.5) // 45) % 8]


def ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 1:
        return 'just now'
    if m < 60:
        return f'{m} min ago'
    h = m // 60
    return f'{h} hour{"s" if h > 1 else ""} ago'


# 0.1.3: the port codes crews most often type as a destination near the UK (UN/LOCODE), said as names
PORTS = {'GBSOU': 'Southampton', 'GBPME': 'Portsmouth', 'GBDVR': 'Dover', 'GBFXT': 'Felixstowe', 'GBHRW': 'Harwich',
         'GBTIL': 'Tilbury', 'GBLGP': 'London Gateway', 'GBLON': 'London', 'GBIMM': 'Immingham', 'GBHUL': 'Hull',
         'GBGSY': 'Grimsby', 'GBTEE': 'Teesport', 'GBLIV': 'Liverpool', 'GBBEL': 'Belfast', 'GBHLY': 'Holyhead',
         'GBABD': 'Aberdeen', 'GBPLY': 'Plymouth', 'GBPOO': 'Poole', 'GBFAL': 'Falmouth', 'GBNHV': 'Newhaven',
         'GBGRG': 'Grangemouth', 'GBMLF': 'Milford Haven', 'NLRTM': 'Rotterdam', 'NLAMS': 'Amsterdam', 'NLVLI': 'Vlissingen',
         'BEANR': 'Antwerp', 'BEZEE': 'Zeebrugge', 'DEHAM': 'Hamburg', 'DEBRV': 'Bremerhaven', 'FRLEH': 'Le Havre',
         'FRCQF': 'Calais', 'FRDKK': 'Dunkirk', 'FRCER': 'Cherbourg', 'FRSML': 'St Malo', 'IEDUB': 'Dublin', 'IEORK': 'Cork',
         'IEROE': 'Rosslare', 'ESBIO': 'Bilbao', 'ESVLC': 'Valencia', 'ESALG': 'Algeciras', 'NOOSL': 'Oslo',
         'DKEBJ': 'Esbjerg', 'DKAAR': 'Aarhus'}


def nice_dest(v) -> str:
    s = clean(v, 40)
    if len(re.sub(r'[^A-Za-z0-9]', '', s)) < 2 or s.count('?') >= 2:
        return ''                                      # e.g. "????????0": nothing useful typed
    code = re.sub(r'[\s>]', '', s.upper())
    return PORTS.get(code, s) if re.fullmatch(r'[A-Z]{2}[A-Z0-9]{3}', code) else s


def nice_eta(v, now=None) -> str:
    """The ETA the crew typed. Ships send it as month-day hours:minutes in UTC, with no year ("12-09 11:00"): the year that
    puts it nearest to now is used. An ETA more than 12 hours ago is left out (an old one, never updated)."""
    now = time.time() if now is None else now
    t = None
    if isinstance(v, str) and re.fullmatch(r'\s*\d\d-\d\d[ T]\d\d:\d\d\s*', v):
        mo, dy, hh, mi = (int(x) for x in re.findall(r'\d\d', v))
        if 1 <= mo <= 12 and 1 <= dy <= 31 and hh <= 23 and mi <= 59:
            y = datetime.fromtimestamp(now, timezone.utc).year
            cands = []
            for yr in (y - 1, y, y + 1):
                try:
                    cands.append(datetime(yr, mo, dy, hh, mi, tzinfo=timezone.utc).timestamp())
                except ValueError:
                    pass
            t = min(cands, key=lambda c: abs(c - now)) if cands else None
    elif not isinstance(v, str) or re.match(r'^\d{4}-\d\d-\d\d', v.strip()):
        t = when(v)
    if t is None or t < now - 12 * 3600:
        return ''
    return datetime.fromtimestamp(t, timezone.utc).strftime('%a %-d %b, %H:%M') + ' UTC'


def fetch_details(mmsi: str):
    """Open Waters' page for one ship (kept DETAIL_KEEP; a failure kept DETAIL_FAIL_KEEP)."""
    now = time.time()
    with DETAIL_LOCK:
        got = DETAILS.get(mmsi)
        if got and now - got[0] <= (DETAIL_KEEP if got[1] is not None else DETAIL_FAIL_KEEP):
            return got[1]
    try:
        d = get_json('/v1/vessels/' + quote(mmsi), timeout=8)
        props = d.get('properties') if isinstance(d, dict) and isinstance(d.get('properties'), dict) else {}
        part = props.get('particulars') if isinstance(props.get('particulars'), dict) else {}
        info = {**{k: v for k, v in props.items() if k != 'particulars'}, **part}
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, AttributeError):
        info = None
    with DETAIL_LOCK:
        DETAILS[mmsi] = (time.time(), info)
        if len(DETAILS) > 3000:
            DETAILS.pop(next(iter(DETAILS)))
    return info


SMALL_M = 45        # 0.2.0: under this length, a small-boat typical photo
SMALL_KIND = {'passenger': 'small-pass', 'cargo': 'small-cargo', 'tanker': 'small-cargo', 'other': 'small-other'}


def photo_kind(var: str, length) -> str:
    """0.2.0 (Rob 11 Dec 2026 22:46, "Size-aware typical photos"): the typical photo shown until (or instead of) the ship's
    own: by type and, for passenger, cargo, tanker and other, by size. YARMOUTH BELLE (28 m, type 99 "other") had been
    shown an ocean freighter."""
    try:
        m = float(length)
    except (TypeError, ValueError):
        return var
    return SMALL_KIND.get(var, var) if 0 < m < SMALL_M else var


def measure(v, unit='m'):
    x = num(v, 0.1, 100000) if not isinstance(v, str) else num(float(v), 0.1, 100000) if re.fullmatch(r'\d+(\.\d+)?', v.strip()) else None
    if x is None:
        return ''
    return f'{x:,.0f} {unit}' if x >= 10 else f'{x:.1f} {unit}'


def details(entity_id: str) -> dict:
    if re.fullmatch(r'(sea:)?H\d{1,10}', entity_id or ''):
        return historic_details(entity_id)                               # 0.3.0
    out = {'component': COMPONENT, 'id': entity_id, 'rows': []}
    mmsi = entity_id[4:] if entity_id.startswith('sea:') else ''
    with LOCK:
        x = STATE['ships'].get(mmsi)
    if x is None:
        out['note'] = 'This vessel is no longer being picked up.'
        return out
    rows = out['rows']

    def add(label, value, more=False):
        if value:
            rows.append({'label': label, 'value': str(value)[:120], **({'more': True} if more else {})})
    info = fetch_details(mmsi) if x['kind'] != 'aton' else None
    info = info or {}
    words = clean(info.get('ship_type'), 40) if isinstance(info.get('ship_type'), str) else ''
    words = words[:1].upper() + words[1:] if words else ''          # 0.1.3: "cruise ship" -> "Cruise ship"
    add('Type', words or type_words(x['kind'], x['type']) or 'Not known')
    now = time.time()
    if x['kind'] != 'aton':
        if x['moving']:
            add('Status', f"Moving at {x['sog']:.0f} knot{'s' if round(x['sog']) != 1 else ''}"
                + (f", heading {compass(x['cog'])}" if x['cog'] is not None else '')
                + (f" ({NAV[x['nav']].lower()})" if x['nav'] in (7, 8) else ''))
        else:
            add('Status', NAV.get(x['nav']) if x['nav'] in (1, 5, 6) else 'Not moving')
        dest = nice_dest(info.get('destination'))
        typed = clean(info.get('destination'), 40)
        # 0.2.0 (Rob 11 Dec 2026 22:46): the crew types it by hand (YARMOUTH BELLE, on the Thames at Kingston, sends
        # "KINGSTON, JAMAICA"), so the box says so; a port code we turned into a name shows what was typed
        add('Destination', (dest + (' (as typed by the crew)' if dest == typed else f' (as typed by the crew: {typed.upper()})'))
            if dest else '')
        if dest:
            add('ETA', nice_eta(info.get('eta')))
    add('Last report', ago(now - x['seen']))
    flag = clean(info.get('flag'), 40)
    add('Flag', FLAGS.get(flag.upper(), flag), True)
    add('Home port', clean(info.get('home_port'), 40).title() if info.get('home_port') else '', True)
    length, beam = measure(info.get('length')), measure(info.get('beam'))
    add('Length', length, True)
    add('Width', beam, True)
    gt = info.get('gross_tonnage')
    add('Gross tonnage', f'{int(gt):,}' if isinstance(gt, (int, float)) and not isinstance(gt, bool) and gt > 0 else '', True)
    yb = info.get('year_built')
    add('Year built', str(int(yb)) if isinstance(yb, (int, float)) and not isinstance(yb, bool) and 1800 < yb < 2100
        else clean(yb, 4) if isinstance(yb, str) and re.fullmatch(r'(18|19|20)\d\d', yb.strip()) else '', True)
    add('Builder', clean(info.get('builder'), 60), True)
    add('Owner', clean(info.get('owner'), 60), True)
    add('Operator', clean(info.get('operator'), 60), True)
    imo = re.sub(r'\D', '', str(info.get('imo') or ''))
    add('IMO', imo if len(imo) == 7 else '', True)
    add('MMSI', mmsi, True)
    add('Call sign', clean(info.get('callsign'), 12).upper(), True)
    src = x['source'].lower()
    add('Heard by', 'AISHub contributors' if 'aishub' in src else 'Open Waters volunteer receivers'
        if src.startswith(('station', 'udp')) else 'BarentsWatch / Norwegian Coastal Administration' if 'barents' in src
        else clean(x['source'], 40), True)
    out['picture'] = photo_kind(x['variant'], info.get('length')) if x['kind'] == 'vessel' else x['variant']   # 0.2.0
    out['flickr'] = x['name'] if x['kind'] == 'vessel' and len(re.sub(r'[^A-Za-z]', '', x['name'])) >= 3 else ''
    if isinstance(info.get('commons_category'), str) and info['commons_category'].strip():
        out['commons'] = 1                             # HQ asks /photo for the folder (never taken from the page)
    return out


def photo_folder(mmsi: str) -> dict:
    """For HQ's ship photo finder: the Commons folder (and picture) Open Waters names for this ship, if it has looked."""
    h = HISTORIC_BY_ID.get(mmsi)
    if h:                                                                  # 0.3.0: a historic ship - its Wikidata item
        return {'mmsi': mmsi, 'category': str(h.get('commons') or '')[:200], 'image': '', 'imo': '', 'name': h['name'],
                'wikidata': h.get('wikidata', ''), 'lat': h['lat'], 'lon': h['lon'], 'length': None, 'historic': True}
    with DETAIL_LOCK:
        got = DETAILS.get(mmsi)
    info = got[1] if got and got[1] else {}
    cat = clean(info.get('commons_category'), 200)
    img = clean(info.get('image'), 300)
    with LOCK:
        x = STATE['ships'].get(mmsi)
    imo = re.sub(r'\D', '', str(info.get('imo') or ''))
    length = num(info.get('length'), 1, 500)
    # 0.2.1 (Rob 11 Dec 2026 23:04): where the boat is and its length, for HQ's same-name sense check
    return {'mmsi': mmsi, 'category': cat, 'image': img, 'imo': imo if len(imo) == 7 else '', 'name': x['name'] if x else '',
            'lat': round(x['lat'], 5) if x else None, 'lon': round(x['lon'], 5) if x else None, 'length': length}


class Handler(BaseHTTPRequestHandler):
    server_version = 'TPA-Sea-Engine'
    sys_version = ''

    def reply(self, status: int, obj: dict) -> None:
        raw = json.dumps(obj, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.client_address[0] != '127.0.0.1':
            return self.reply(403, {'error': 'local only'})
        split = urlsplit(self.path)
        q = parse_qs(split.query)
        if split.path == '/status':
            now = time.time()
            with LOCK:
                h, notice = health(now)
                ships = STATE['ships'].values()
                kinds = {}
                for x in ships:
                    kinds[x['variant']] = kinds.get(x['variant'], 0) + 1
                return self.reply(200, {'component': COMPONENT, 'engine': 'tpa-sea-engine', 'engineVersion': ENGINE_VERSION,
                                        'contractVersion': CONTRACT, 'live': True, 'health': h, 'notice': notice,
                                        'keyConfigured': bool(KEY), 'lastError': STATE['lastError'],
                                        'lastSuccessAt': iso(STATE['fetchedAt']) if STATE['fetchedAt'] else None,
                                        'ships': len(STATE['ships']), 'moving': sum(1 for x in ships if x['moving']),
                                        'kinds': kinds, 'leftOut': STATE['skipped'], 'rounds': STATE['rounds'],
                                        'areasLastRound': STATE['requestsLastRound'], 'failedLastRound': STATE['errorsLastRound'],
                                        'stillFullAfterSplitting': STATE['full'], 'roundSeconds': STATE['roundSeconds'],
                                        'requestsThisRun': STATE['requests'], 'detailsKept': len(DETAILS),
                                        'roundEverySeconds': ROUND_SECONDS, 'idleEverySeconds': IDLE_SECONDS})
        if split.path == '/snapshot':
            return self.reply(200, snapshot(parse_bbox(split.query)))
        if split.path == '/details':
            return self.reply(200, details((q.get('id') or [''])[0][:40]))
        if split.path == '/photo':
            raw = (q.get('mmsi') or [''])[0]
            m = raw if re.fullmatch(r'H\d{1,10}', raw) else re.sub(r'\D', '', raw)[:9]     # 0.3.0: H... = a historic ship
            return self.reply(200, photo_folder(m))
        if split.path == '/search':
            return self.reply(200, search((q.get('q') or [''])[0][:60]))       # 0.3.0
        return self.reply(404, {'error': 'not found'})

    def do_POST(self):  # noqa: N802
        self.reply(405, {'error': 'read only'})

    def log_message(self, fmt, *args):
        pass


def main() -> None:
    port = int(os.environ.get('TPA_SEA_ENGINE_PORT', '8786'))
    threading.Thread(target=poller, daemon=True).start()
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        print('=' * 60, flush=True)
        print(f'TPA SHIPS ENGINE {ENGINE_VERSION} on http://127.0.0.1:{port}/ (this PC only)', flush=True)
        print('Source: Open Waters AIS ' + ('(personal token set).' if KEY else '(NO token set: run sudo bash tpa-setup-ships).'),
              flush=True)
        print(f'UK waters in {len(TILES)} areas; a round every {ROUND_SECONDS}s while watched, {IDLE_SECONDS}s otherwise.', flush=True)
        print('=' * 60, flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
