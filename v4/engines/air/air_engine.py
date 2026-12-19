"""TPA v4 AIRCRAFT ENGINE 0.1 — separate process, air lane only.

Data: ADSB.lol, a free community aircraft-tracking network (data licensed
under the Open Database License, ODbL; credit shown in TPA). No key is needed
today; ADSB.lol has said a key will be required in future (available by
feeding them data). TPA_ADSBLOL_API_KEY is read if set, ready for that day.

How it fetches (like the bus engine's "area" mode):
- asks ADSB.lol once for a circle covering the area being viewed (plus a
  margin, at most 250 nautical miles, the service maximum);
- at most every POLL_SECONDS (default 30 s since 0.7.0), and ONLY while someone is viewing;
- every viewer is served from the same shared copy;
- if ADSB.lol says "slow down" (429) or refuses, it pauses (5 min, longer if it happens again)
  and then asks more slowly until things are calm (0.7.0).

Honesty: aircraft are shown where they last reported (never invented or
animated). Reports over 30 s old are marked stale; over 90 s old they are
dropped (the owner's v3 rule). Ground traffic is labelled "on the ground".
127.0.0.1 only. Read-only. Standard library only.
"""
from __future__ import annotations

import calendar
import csv
import io
import json
import math
import os
import re
import sqlite3
import ssl
import tarfile
import threading
import time
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

ENGINE_VERSION = '0.17.2'   # 0.17.2 (Rob 19 Dec 2026 00:58): 26 more type pictures (757, AW109, H175, ERJ-145, A300, CRJ, Q400, Wedgetail, Osprey...), RC-135W and Wildcat codes
#
COMPONENT = 'air'
CONTRACT = '1.0'
ADSBLOL_POINT = 'https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}'
ATTRIBUTION = 'Aircraft data: ADSB.lol (Open Database License)'

# 0.7.0 (owner 11 Nov 10:26: ADSB.lol said "slow down" and the map had no planes all day): normal pace 30 s (was 20 s).
# Planes still glide smoothly between updates. (Below 10 s is allowed only against the test stand-in.)
_POLL_FLOOR = 1 if os.environ.get('TPA_AIR_TEST_URL', '').strip() else 10
POLL_SECONDS = max(_POLL_FLOOR, int(os.environ.get('TPA_AIR_POLL_SECONDS', '30') or 30))
DEMAND_WINDOW = max(5, int(os.environ.get('TPA_AIR_DEMAND_SECONDS', '180') or 180))
STALE_AFTER = 30
DROP_AFTER = 90              # owner's v3 rule
FRAME_TTL = 60
MAX_DOWNLOAD = 12_000_000
MAX_PER_VIEW = 400
MAX_RADIUS_NM = 250          # ADSB.lol maximum
# 0.3.0 (owner 1 Nov 14:13, #speed panel: aircraft first shown after 5.4 s, everything else within 2.4 s,
# because aircraft were only asked for once someone opened the map): with TPA_AIR_ALWAYS_ON=1 the engine
# keeps one copy of the skies over most of Britain fresh even when nobody is watching, so the first
# visitor sees aircraft at once. One request every IDLE_POLL_SECONDS (30 s) - same kind of load as one viewer.
# 0.7.0 (owner 11 Nov): no longer asks while nobody is watching; TPA_AIR_ALWAYS_ON=1 now only means "ask for the whole UK".
ALWAYS_ON = os.environ.get('TPA_AIR_ALWAYS_ON', '0').strip() == '1'
IDLE_POLL_SECONDS = max(20, int(os.environ.get('TPA_AIR_IDLE_POLL_SECONDS', '30') or 30))
HOME_VIEW = (50.0, -5.7, 55.8, 1.8)   # south, west, north, east: England, Wales and southern Scotland
MAX_VIEW_SPAN = 9.0          # degrees of latitude; wider views ask the user to zoom in
# 0.7.1 (owner 11 Nov 10:57): "could the planes appear one zoom level out from where they do now ... would encompass
# most of the uk and give an impression of how many planes etc are in our airspace". One level out = twice as far
# across. On the server the engine already holds the whole UK (two national circles), so this costs ADSB.lol nothing.
WIDE_VIEW_SPAN = 18.0
COOLDOWN_SECONDS = max(1, int(os.environ.get('TPA_AIR_COOLDOWN_SECONDS', '300') or 300))   # after 401/403/429/451, as in v3
# 0.7.0 back off gently (owner 11 Nov): each "slow down" in a row raises slowLevel (at most 3). The pause grows
# (5, 10, 15 min, or longer if ADSB.lol's Retry-After says so), and afterwards the engine asks at a slower pace:
# every 1 min at level 1, every 2 min at levels 2 and 3. After CALM_SECONDS (10 min) with no "slow down" it steps
# back down one level, until it is at the normal pace again.
SLOW_PACES = tuple(max(1, int(x)) for x in (os.environ.get('TPA_AIR_SLOW_SECONDS', '60,120') or '60,120').split(',') if x.strip().isdigit()) or (60, 120)
CALM_SECONDS = max(1, int(os.environ.get('TPA_AIR_CALM_SECONDS', '600') or 600))
MAX_SLOW_LEVEL = 3
# 0.4.0 (3 Nov load tests: ADSB.lol answered 429 "slow down" while pretend viewers watched twelve cities): on the server
# (always on) the engine asks for the whole UK in two fixed circles each round and serves every viewer from them, so the
# number of requests no longer depends on how many places are watched: 2 per round, at most 6 a minute.
NATIONAL = ((52.3, -2.2, 250), (56.8, -4.0, 250))   # England, Wales and the south / Scotland and Northern Ireland

KEY = (os.environ.get('TPA_ADSBLOL_API_KEY') or '').strip()
_test = os.environ.get('TPA_AIR_TEST_URL', '').strip()
if _test and not re.match(r'^http://127\.0\.0\.1:\d+/.*\{lat\}.*\{lon\}.*\{radius\}', _test):
    raise SystemExit('TPA_AIR_TEST_URL must point at 127.0.0.1 (testing only)')
POINT_URL = _test or ADSBLOL_POINT

# 0.8.0 (owner 11 Nov 12:09, after ADSB.lol's new 500-a-day limit: "I think we have genuinely found our new plane
# provider"): FlyItalyADSB - free key by email, commercial use allowed within the free limits (30 requests a minute,
# 300,000 a month, 500 km radius), data CC BY-SA 4.0 (one attribution line). Same answer format as ADSB.lol (the
# ADS-B Exchange v2 layout). Used first when TPA_FLYITALY_API_KEY is set; ADSB.lol stays as the backup.
FLYITALY_POINT = 'https://api.flyitalyadsb.com/api/aircraft/v2/lat/{lat}/lon/{lon}/dist/{radius}/'
FLY_KEY = (os.environ.get('TPA_FLYITALY_API_KEY') or '').strip()
_fly_test = os.environ.get('TPA_AIR_FLY_TEST_URL', '').strip()
if _fly_test and not re.match(r'^http://127\.0\.0\.1:\d+/.*\{lat\}.*\{lon\}.*\{radius\}', _fly_test):
    raise SystemExit('TPA_AIR_FLY_TEST_URL must point at 127.0.0.1 (testing only)')
FLY_URL = _fly_test or FLYITALY_POINT
FLY_MONTHLY = max(1, int(os.environ.get('TPA_AIR_FLY_MONTHLY', '300000') or 300000))
FLY_BUDGET = int(FLY_MONTHLY * 0.95)          # 5% kept spare
FLY_POLL_SECONDS = max(1 if (_fly_test or _test) else 6, int(os.environ.get('TPA_AIR_FLY_POLL_SECONDS', '10') or 10))
PER_ROUND = 2 if ALWAYS_ON else 1             # requests in one round (the server asks for two UK circles)
ORDER = ('fly', 'lol') if FLY_KEY else ('lol',)
URLS = {'fly': FLY_URL, 'lol': POINT_URL}
NAMES = {'fly': 'FlyItalyADSB', 'lol': 'ADSB.lol'}
CODES = {'fly': 'flyitaly', 'lol': 'adsblol'}
ATTRIBUTIONS = {'fly': 'Aircraft data: FlyItalyADSB (CC BY-SA 4.0)', 'lol': ATTRIBUTION}

# 0.5.0 (owner 4 Nov 22:51, planes sign-off: "we need more plane info when clicked"): airline, flight number, usual
# route, full aircraft name, operator, registration, year built - from Virtual Radar Server's standing data (public
# domain, CC0; https://github.com/vradarserver/standing-data), downloaded by this engine once a month and kept on our
# own server as a small database. Looked up only when a plane is clicked: no outside request per click, no new limits.
_sd = os.environ.get('TPA_AIR_STANDING_URL', '').strip()
if _sd and not _sd.startswith('http://127.0.0.1:'):
    raise SystemExit('TPA_AIR_STANDING_URL must point at 127.0.0.1 (testing only)')
STANDING_URL = _sd or 'https://codeload.github.com/vradarserver/standing-data/tar.gz/refs/heads/main'
_dd = os.environ.get('TPA_AIR_DATA_DIR', '').strip()
DATA_DIR = _dd or ('/var/lib/tpa/air' if os.path.isdir('/var/lib/tpa/air') and os.access('/var/lib/tpa/air', os.W_OK) else '')
STANDING_MAX_AGE = 30 * 86400
STANDING_MAX_DOWNLOAD = 120_000_000
STANDING = {'path': '', 'builtAt': 0.0, 'error': '', 'rows': {}}

LOCK = threading.Lock()
STATE = {'aircraft': [], 'fetchedAt': 0.0, 'circle': None, 'lastAttemptAt': 0.0, 'lastError': '',
         'lastDemandAt': 0.0, 'wanted': None, 'downloadsThisRun': 0, 'downloadBytes': 0,
         'source': ''}


def new_source() -> dict:
    return {'lastError': '', 'consecutiveErrors': 0, 'cooldownUntil': 0.0, 'slowLevel': 0, 'lastSlowDownAt': 0.0,
            'quota': False, 'requests': 0}


SRC = {'fly': new_source(), 'lol': new_source()}


def pace(src: str = 'lol') -> int:
    """0.7.0: seconds between rounds right now (normal, or slower after a "slow down"). Call with LOCK held.
    0.8.0: FlyItalyADSB's normal pace comes from its monthly budget (fly_pace)."""
    base = fly_pace() if src == 'fly' else POLL_SECONDS
    level = SRC[src]['slowLevel']
    if not level:
        return base
    return max(base, SLOW_PACES[min(level, len(SLOW_PACES)) - 1])


def calm_check(src: str, now: float) -> None:
    """0.7.0: after a calm spell with no "slow down", step back towards the normal pace. Call with LOCK held."""
    s = SRC[src]
    if s['slowLevel'] and now - s['lastSlowDownAt'] >= CALM_SECONDS:
        s['slowLevel'] -= 1
        s['lastSlowDownAt'] = now


# 0.8.0: FlyItalyADSB's free key allows 300,000 requests a month (and 30 a minute). The engine keeps 5% spare and
# spreads the rest over what is left of the month: every request is counted (kept on disk, so a restart does not
# forget), and the pace is (requests per round) x (seconds left in the month) / (requests left). Quiet hours, when
# nobody is watching, are saved up and let the pace quicken later - never faster than FLY_POLL_SECONDS a round.
BUDGET = {'month': '', 'used': 0, 'savedUsed': 0, 'watched': 0.0, 'since': 0.0}
# 0.16.0 (Rob 3 Dec 15:24-16:13: since 1 Dec planes came every ~19 s against ~10-12 s in November, because the new month's
# allowance was spread as if someone watched around the clock; and a visitor arriving after a quiet spell was handed
# positions minutes or hours old, so planes hung, then slid and swung round when fresh ones came):
# - the pace is set from how much of the time planes are really watched this month (watchedShare, counted on disk with
#   the budget, a small margin added), after setting aside what the quiet-time refresh below will use. Still never more
#   than the month's budget: every request is counted, and the pace slows by itself if the month runs ahead.
# - while nobody watches, the UK circles are refreshed every IDLE_FRESH_SECONDS (FlyItalyADSB only, never the backup, and
#   none in the last 3% of the month's budget), so the first visitor gets positions under a minute old and a fresh round
#   straight away.
_idle_raw = os.environ.get('TPA_AIR_IDLE_FRESH_SECONDS', '0' if _fly_test else '45').strip()   # 0 = off (tests: off unless set)
IDLE_FRESH_SECONDS = 0 if _idle_raw in ('', '0') else max(1 if _fly_test else 20, int(_idle_raw))
WATCH_LEARN_SECONDS = 6 * 3600      # until this much of the month has passed, assume planes are watched all the time
WATCH_MARGIN = (1.05, 0.02)         # watched share used = measured x 1.05 + 0.02 (never above 1)
IDLE_RESERVE = 0.03                 # no quiet-time refresh in the last 3% of the month's budget
# 0.17.0 (Rob 5 Dec 13:03-13:05: "We literally put that in place to stop it looking crap on first load ... why is it not
# immediately 25 seconds behind and smooth?"; measured 12:59: opening the map after a quiet spell, the positions handed out
# were 12, 17, then 22 s old for the first 17 s, and before that 45 s apart): STEADY - FlyItalyADSB is asked at the same
# even pace all day and night, watched or not (the month's budget left, spread evenly over the time left: about every
# 19 s in December). So a visitor arriving at any time joins planes already being followed every ~19 s, exactly as a
# visitor who has been watching for an hour. The backup (ADSB.lol, 500 a day) is still only asked while someone watches.
STEADY = os.environ.get('TPA_AIR_STEADY', '0' if _fly_test else '1').strip() == '1'


def month_now(now=None):
    t = time.gmtime(now if now is not None else time.time())
    nxt = calendar.timegm((t.tm_year + (t.tm_mon == 12), t.tm_mon % 12 + 1, 1, 0, 0, 0, 0, 0, 0))
    return f'{t.tm_year:04d}-{t.tm_mon:02d}', nxt


def budget_file():
    return os.path.join(DATA_DIR, 'flyitaly-budget.json') if DATA_DIR else ''


def month_start(now=None) -> float:
    t = time.gmtime(now if now is not None else time.time())
    return float(calendar.timegm((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, 0)))


def budget_load() -> None:
    path = budget_file()
    try:
        with open(path) as f:
            saved = json.load(f)
        if isinstance(saved, dict) and isinstance(saved.get('used'), int) and isinstance(saved.get('month'), str):
            BUDGET.update(month=saved['month'][:7], used=max(0, saved['used']), savedUsed=max(0, saved['used']))
            now, start = time.time(), month_start()
            if isinstance(saved.get('watched'), (int, float)) and isinstance(saved.get('since'), (int, float)) and saved['since'] >= start:
                BUDGET.update(watched=max(0.0, float(saved['watched'])), since=float(saved['since']))
            elif BUDGET['month'] == month_now()[0]:
                # 0.16.0: a file from before the watched-time count: the requests already used at the old even pace give
                # roughly how long planes were watched (the old pace spread the budget over the whole month).
                _, end = month_now()
                BUDGET.update(since=start, watched=min(max(0.0, now - start), BUDGET['used'] * (end - start) / max(1, FLY_BUDGET)))
    except (OSError, ValueError, TypeError):
        pass


def budget_save() -> None:
    path = budget_file()
    if not path:
        return
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump({'month': BUDGET['month'], 'used': BUDGET['used'], 'watched': round(BUDGET['watched'], 1),
                       'since': BUDGET['since']}, f)
        os.replace(tmp, path)
        BUDGET['savedUsed'] = BUDGET['used']
    except OSError:
        pass


def budget_roll() -> None:
    month, _ = month_now()
    if BUDGET['month'] != month:
        BUDGET.update(month=month, used=0, watched=0.0, since=month_start())
        budget_save()


def budget_count() -> None:
    """Call with LOCK held."""
    budget_roll()
    BUDGET['used'] += 1
    budget_save()                     # a tiny file; at most one write every few seconds


def budget_left() -> int:
    """Call with LOCK held."""
    budget_roll()
    return FLY_BUDGET - BUDGET['used']


def watched_share(now=None) -> float:
    """0.16.0: the share of this month's time that planes have been watched, with a small margin. Call with LOCK held."""
    now = now if now is not None else time.time()
    budget_roll()
    since = BUDGET['since'] or month_start(now)
    elapsed = now - since
    if elapsed < WATCH_LEARN_SECONDS:
        return 1.0
    return max(0.05, min(1.0, BUDGET['watched'] / elapsed * WATCH_MARGIN[0] + WATCH_MARGIN[1]))


def fly_pace() -> int:
    """Call with LOCK held. 0.16.0: the budget left, less what the quiet-time refresh will use, spread over the time
    planes are expected to be watched for the rest of the month."""
    now = time.time()
    left = max(1, budget_left())
    _, month_end = month_now()
    rest = max(60.0, month_end - now)
    share = watched_share(now) if (ALWAYS_ON and not STEADY) else 1.0     # 0.17.0: steady - as if watched all the time
    idle = PER_ROUND * rest * (1 - share) / IDLE_FRESH_SECONDS if (ALWAYS_ON and IDLE_FRESH_SECONDS and not STEADY) else 0.0
    spend = max(1.0, left - idle)
    per_round = PER_ROUND * rest * share / spend
    return max(FLY_POLL_SECONDS, math.ceil(per_round))


# 0.9.0 (Rob 18 Nov 13:20, the plane Easter egg: "something somewhere that unlocks the uk only view, as our adsb coverage
# should be global"; he chose "wherever you look", this visit only): a page that has the egg unlocked asks with world=1.
# Then, if its view reaches beyond the two UK circles, the engine also fetches one circle (up to 250 nm) round that
# place from FlyItalyADSB, rationed so the UK never suffers:
# - FlyItalyADSB only (never ADSB.lol, whose 500-a-day limit is the UK's backup);
# - one look-round per place every WORLD_GAP_SECONDS, and all places together at most one every WORLD_MIN_GAP seconds
#   (6 a minute at most; the UK uses about 12 of the 30 a minute allowed);
# - at most WORLD_DAILY requests a day, and none at all once less than WORLD_RESERVE of the month's allowance is left.
# World requests are counted in the same monthly budget, so the UK pace already allows for them.
# Places near each other share one circle (centres rounded to whole degrees), so viewers looking at the same city share.
WORLD_GAP_SECONDS = 3 if _fly_test else 30          # shorter only against the test supplier
WORLD_MIN_GAP = 1 if _fly_test else 5     # 0.9.1: was 10 (UK ~12 a minute + world 12 stays under FlyItalyADSB's 30)
WORLD_DAILY = max(0, int(os.environ.get('TPA_AIR_WORLD_DAILY', '600') or 600))
WORLD_RESERVE = 0.10
WORLD_KEEP_SECONDS = 180       # a place nobody has asked about for this long is forgotten
WORLD_WANTED_SECONDS = 15      # a place counts as on screen for this long after the last question (0.9.1: was 60;
                               # pages ask every 5 s, so places scrolled past drop out quickly and cost nothing)
WORLD = {'places': {}, 'wanted': {}, 'day': '', 'usedToday': 0, 'lastAt': 0.0, 'requestsThisRun': 0, 'lastError': ''}


def world_circle(view):
    """The shared circle for a view (centre rounded to whole degrees), or None when the UK circles already cover it."""
    if all(any(nm_between(c[0], c[1], la, lo) <= c[2] for c in NATIONAL)
           for la, lo in ((view[0], view[1]), (view[0], view[3]), (view[2], view[1]), (view[2], view[3]))):
        return None
    clat, clon, _ = circle_for(view)
    return float(round(clat)), float(round(clon)), MAX_RADIUS_NM


def world_covering(view, now: float):
    """0.9.1: a circle already fetched that covers the whole view (the nearest), so a small move needs no new request."""
    corners = ((view[0], view[1]), (view[0], view[3]), (view[2], view[1]), (view[2], view[3]))
    clat, clon = (view[0] + view[2]) / 2, (view[1] + view[3]) / 2
    best = None
    for key, place in WORLD['places'].items():
        if now - place.get('fetchedAt', 0) > WORLD_KEEP_SECONDS:
            continue
        if all(nm_between(la, lo, key[0], key[1]) <= key[2] for la, lo in corners):
            d = nm_between(clat, clon, key[0], key[1])
            if best is None or d < best[0]:
                best = (d, key)
    return best[1] if best else None


def world_day_roll(now: float) -> None:
    """Call with LOCK held."""
    day = time.strftime('%Y-%m-%d', time.gmtime(now))
    if WORLD['day'] != day:
        WORLD.update(day=day, usedToday=0)


def world_allowed(now: float) -> str:
    """'' when a world request may be made now, otherwise why not (words for the map). Call with LOCK held."""
    world_day_roll(now)
    if not FLY_KEY:
        return 'World planes need the FlyItalyADSB key'
    if WORLD['usedToday'] >= WORLD_DAILY or budget_left() < FLY_BUDGET * WORLD_RESERVE:
        return 'World planes are resting until tomorrow'
    if now < SRC['fly']['cooldownUntil']:
        return 'World planes paused for a moment'
    return ''


def world_aircraft(now: float) -> list:
    """Every plane from the places looked at recently. Call with LOCK held."""
    out = []
    for key, place in list(WORLD['places'].items()):
        if now - WORLD['wanted'].get(key, 0) > WORLD_KEEP_SECONDS:
            WORLD['places'].pop(key, None)
            continue
        out.extend(place['aircraft'])
    return out


# 0.13.0 (Rob 24 Nov 2026 16:37-16:42: the world part of the Easter egg - "more interested in military activity"; "that
# sounds perfect"): FlyItalyADSB's GET /v2/mil gives every military aircraft it sees worldwide in ONE answer (measured 17:05:
# 354 aircraft, 182 KB, 0.1 s). With the egg, a view wider than the UK view shows that list. It is asked for at most every
# MIL_GAP_SECONDS and only while such a view is being asked about, from the same monthly allowance as everything else
# (never in the last WORLD_RESERVE of the month), and shared by every viewer.
_mil_test = os.environ.get('TPA_AIR_FLY_MIL_TEST_URL', '').strip()
if _mil_test and not re.match(r'^http://127\.0\.0\.1:\d+/', _mil_test):
    raise SystemExit('TPA_AIR_FLY_MIL_TEST_URL must point at 127.0.0.1 (testing only)')
FLY_MIL_URL = _mil_test or 'https://api.flyitalyadsb.com/v2/mil'
MIL_GAP_SECONDS = 3 if _mil_test else 30
MIL_WANTED_SECONDS = 20          # a world view counts as on screen for this long after the last question
MIL_MAX = 800                    # more than ever measured (354); thinned evenly beyond this
MIL = {'aircraft': [], 'fetchedAt': 0.0, 'wantedAt': 0.0, 'lastAt': 0.0, 'requests': 0, 'lastError': ''}


def fetch_mil():
    """One request for the worldwide military list; the planes, or None after recording the failure (in MIL)."""
    headers = {'User-Agent': f'TPA-Air-Engine/{ENGINE_VERSION} (+mailto:tpaprojectuk@gmail.com)', 'Accept': 'application/json',
               'X-Api-Key': FLY_KEY, 'api-auth': FLY_KEY}
    started = time.time()
    try:
        with urlopen(Request(FLY_MIL_URL, headers=headers), timeout=20, context=context()) as res:
            raw = res.read(MAX_DOWNLOAD + 1)
        if len(raw) > MAX_DOWNLOAD:
            raise ValueError('too-large')
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError('not-an-object')
        return parse(payload, started)
    except HTTPError as exc:
        err = f'flyitaly-mil-http-{exc.code}'
    except (URLError, TimeoutError, OSError) as exc:
        err = 'network-' + type(exc).__name__
    except ValueError as exc:
        err = 'bad-data-' + str(exc)[:30]
    with LOCK:
        MIL['lastError'] = err
    return None


def mil_poller() -> None:
    while True:
        time.sleep(1)
        now = time.time()
        with LOCK:
            due = (bool(FLY_KEY) and now - MIL['wantedAt'] <= MIL_WANTED_SECONDS and now - MIL['lastAt'] >= MIL_GAP_SECONDS
                   and budget_left() >= FLY_BUDGET * WORLD_RESERVE)
            if due:
                MIL['lastAt'] = now
                MIL['requests'] += 1
                budget_count()
        if not due:
            continue
        got = fetch_mil()
        if got is None:
            continue
        with LOCK:
            note_turns(got, now)
            seen = {a['hex'] for a in got}
            kept = [a for a in MIL['aircraft'] if a['hex'] not in seen and now - a['reported'] <= DROP_AFTER]
            MIL.update(aircraft=got + kept, fetchedAt=now, lastError='')
        print(f'Military worldwide OK: {len(got)} aircraft', flush=True)


def world_poller() -> None:
    while True:
        time.sleep(1)
        now = time.time()
        with LOCK:
            for key in [k for k, t in WORLD['wanted'].items() if now - t > WORLD_KEEP_SECONDS]:
                WORLD['wanted'].pop(key, None)
            due = None
            if now - WORLD['lastAt'] >= WORLD_MIN_GAP and not world_allowed(now):
                looked = [k for k, t in WORLD['wanted'].items() if now - t <= WORLD_WANTED_SECONDS
                          and now - WORLD['places'].get(k, {}).get('fetchedAt', 0) >= WORLD_GAP_SECONDS]
                # 0.9.1 (Rob 18 Nov 19:50, "a 30 second wait per scroll"): the place asked about most recently - the one on
                # someone's screen now - goes first (it was the place waiting longest, so places scrolled past came first)
                due = max(looked, key=lambda k: WORLD['wanted'][k], default=None)
            if due:
                WORLD['lastAt'] = now
                WORLD['usedToday'] += 1
                WORLD['requestsThisRun'] += 1
        if not due:
            continue
        part = fetch_part(due, 'fly')
        with LOCK:
            if part is None:
                WORLD['lastError'] = SRC['fly']['lastError']
                continue
            note_turns(part[1], now)                  # 0.10.0
            got = {a['hex']: a for a in part[1]}
            old = WORLD['places'].get(due, {}).get('aircraft', [])
            for a in old:                               # as for the UK: a plane missing from one answer fades as usual
                if a['hex'] not in got and now - a['reported'] <= DROP_AFTER:
                    got[a['hex']] = a
            WORLD['places'][due] = {'aircraft': list(got.values()), 'fetchedAt': now}
            WORLD['lastError'] = ''
        print(f'World planes OK: {len(got)} aircraft within {due[2]} nm of {due[0]:.0f},{due[1]:.0f}', flush=True)


WAKE = threading.Event()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def finite(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def clean(text, limit: int) -> str:
    return re.sub(r'[\x00-\x1f\x7f]+', ' ', str(text or '')).strip()[:limit]


def callsign(text) -> str:
    """0.11.0 (Rob 19 Nov 13:40, a CV-22 shown as flight "00000000"; the 13:46 check also found "@@@@@@@@"): a callsign
    that is one character over and over, or has anything but letters, numbers, spaces and dashes, is no callsign.
    Real airport vehicle names ("LEADER 6", "CUTTER 3") stay."""
    c = clean(text, 10).upper()
    if not c or re.fullmatch(r'(.)\1*', c.replace(' ', '')) or not re.fullmatch(r'[A-Z0-9][A-Z0-9 -]*', c):
        return ''
    return c


def nm_between(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 3440.065 * 2 * math.asin(min(1.0, math.sqrt(a)))


def circle_for(view):
    """Centre and radius (nm) covering the view plus a margin."""
    s, w, n, e = view
    clat, clon = (s + n) / 2, (w + e) / 2
    radius = max(nm_between(clat, clon, s, w), nm_between(clat, clon, n, e)) + 15
    return round(clat, 3), round(clon, 3), int(min(MAX_RADIUS_NM, max(25, math.ceil(radius))))


def circle_covers(circle, view) -> bool:
    if not circle:
        return False
    if circle == 'national':
        return True
    clat, clon, r = circle
    s, w, n, e = view
    return all(nm_between(clat, clon, la, lo) <= r for la, lo in ((s, w), (s, e), (n, w), (n, e)))


def parse(payload: dict, fetched: float) -> list[dict]:
    rows = payload.get('ac') if isinstance(payload.get('ac'), list) else payload.get('aircraft')
    out, seen = [], set()
    for a in rows if isinstance(rows, list) else []:
        if not isinstance(a, dict):
            continue
        lat, lon = finite(a.get('lat')), finite(a.get('lon'))
        hexid = clean(a.get('hex'), 12).lower()
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or not re.fullmatch(r'~?[0-9a-f]{6}', hexid):
            continue
        age = finite(a.get('seen_pos'))
        age = 0.0 if age is None else max(0.0, age)
        if age > DROP_AFTER or hexid in seen:
            continue
        seen.add(hexid)
        alt = a.get('alt_baro', a.get('alt_geom'))
        heading = finite(a.get('track'))
        if heading is None:
            heading = finite(a.get('true_heading'))
        gs = finite(a.get('gs'))   # ground speed, knots
        speed = round(gs * 0.514444, 1) if gs is not None and 0 < gs < 1000 else None
        flags = int(finite(a.get('dbFlags')) or 0)
        row = {'hex': hexid, 'lat': round(lat, 5), 'lon': round(lon, 5), 'speed': speed,
                    'heading': round(heading % 360, 1) if heading is not None else None,
                    'flight': callsign(a.get('flight')), 'reg': clean(a.get('r'), 12), 'type': clean(a.get('t'), 8),
                    'ground': alt == 'ground', 'alt': int(alt) if finite(alt) is not None else None,
                    'reported': fetched - age,
                    # 0.5.0: shown only when the plane is clicked
                    'knots': round(gs) if gs is not None and 0 <= gs < 1000 else None,
                    'climb': finite(a.get('baro_rate', a.get('geom_rate'))),
                    'squawk': clean(a.get('squawk'), 4), 'emergency': clean(a.get('emergency'), 20).lower(),
                    'desc': clean(a.get('desc'), 60), 'operator': clean(a.get('ownOp'), 60), 'year': clean(a.get('year'), 4),
                    'category': clean(a.get('category'), 2).upper(),
                    # 0.6.2 (owner 22:32): ADSB.lol's database flags - 1 military, 4 privacy address (PIA), 8 owner asked trackers
                    # to hide it (LADD) - plus airspeed, the height set on the autopilot and how the position was found
                    'military': bool(flags & 1), 'private': bool(flags & 12),
                    'ias': finite(a.get('ias')), 'tas': finite(a.get('tas')),
                    'selAlt': finite(a.get('nav_altitude_mcp', a.get('nav_altitude_fms'))),
                    'source': clean(a.get('type'), 12).lower(),
                    'turnRate': finite(a.get('track_rate')),   # 0.10.0: degrees a second, when the plane sends it
                    # 0.11.0 (Rob 19 Nov 13:44, for the planes page): flight data the plane sends, shown only on /planes
                    'mach': finite(a.get('mach')), 'windDir': finite(a.get('wd')), 'windKt': finite(a.get('ws')),
                    'oat': finite(a.get('oat')), 'tat': finite(a.get('tat')), 'navHeading': finite(a.get('nav_heading')),
                    'qnh': finite(a.get('nav_qnh')), 'roll': finite(a.get('roll')), 'altGeom': finite(a.get('alt_geom')),
                    'navModes': [clean(m, 12) for m in a.get('nav_modes') or [] if isinstance(m, str)][:8]}
        spot_mark(row)          # 0.14.0: Spotlight, worked out once per report here (never per visitor)
        out.append(row)
    return out


def context():
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


# 0.10.0 (Rob 19 Nov 11:33: curve planes round their turns, "particularly ... the military ones as usually they dont give
# us a lot of information"). Measured first with the look-only v4/server/tpa-plane-turns (two 2-minute looks at ~450 UK
# planes, 19 Nov 11:40 and 11:53), guessing each plane's next report from the one before:
# - planes reporting their own position (ADS-B) with their own turn rate: in turns 164 m out straight on, 60 m using it;
# - their own rate is NOT safe for planes placed by ground receivers (MLAT) or military planes placed that way: worst
#   cases 839-1,416 m, far worse than straight on (the rate is left over from an earlier signal);
# - ADS-B planes with no turn rate (most military ones): half the turn seen between their last two reports was best
#   (military, really turning: 215 m -> 149 m, worst cases no worse; civil 96 -> 76 m, worst 387 -> 259 m);
# - MLAT planes: nothing beat straight on (their heading wobbles from report to report).
TURN_MAX = 8.0           # degrees a second: anything faster is a bad reading
TURN_SECONDS = 15        # the map turns a plane for at most this long after its report, then carries it on straight
TURNS = {}               # hex -> the last report's time and heading, and the turn seen arriving at it
TRAIL_SECONDS = 1800     # 0.11.0 (Rob 19 Nov 13:44, "Trail behind the selected plane"); 0.15.0 (Rob 3 Dec 13:15): 30 minutes
TRAILS = {}              # hex -> [(time, lon, lat, feet or None, m/s or None, heading or None), ...]   (0.15.0: height; 0.17.0: speed, heading)
# 0.17.0: a page opening the map asks once with recent=1, and each plane then comes with its own reports of the last
# RECENT_SECONDS before this one, so the map (drawn 25 s behind) starts already between real reports - smooth from the
# first second instead of guessing where each plane was until enough new reports have come in.
RECENT_SECONDS = 100
RECENT_MAX = 8


def note_turns(aircraft, now: float) -> None:
    """Work out each plane's turn from its previous report (degrees a second, + = right). Call with LOCK held."""
    for a in aircraft:
        prev, t, h = TURNS.get(a['hex']), a['reported'], a.get('heading')
        if prev and t - prev['t'] < 2:
            a['seenTurn'] = prev['seen']           # the same report again, or too soon to measure: keep the older one
            continue
        seen = None
        if prev and h is not None and prev['h'] is not None and 2 <= t - prev['t'] <= 60:
            r = ((h - prev['h'] + 180.0) % 360.0 - 180.0) / (t - prev['t'])
            seen = r if abs(r) <= TURN_MAX else None
        if not prev or t > prev['t']:
            TURNS[a['hex']] = {'t': t, 'h': h, 'seen': seen}
        a['seenTurn'] = seen
    for a in aircraft:                                 # 0.11.0: trails (a report only once, oldest dropped)
        tr = TRAILS.setdefault(a['hex'], [])
        if not tr or a['reported'] - tr[-1][0] >= 2:
            tr.append((a['reported'], a['lon'], a['lat'], 0 if a.get('ground') else a.get('alt'),
                       a.get('speed'), a.get('heading')))      # 0.17.0: with its speed and heading (recent reports)
            while tr and now - tr[0][0] > TRAIL_SECONDS:
                tr.pop(0)
    if len(TURNS) > 5000:
        for k in [k for k, v in TURNS.items() if now - v['t'] > 300]:
            TURNS.pop(k, None)
    if len(TRAILS) > 3000:
        for k in [k for k, v in TRAILS.items() if not v or now - v[-1][0] > TRAIL_SECONDS]:
            TRAILS.pop(k, None)


def turn_rate(a):
    """0.10.0: how fast the map should turn this plane (degrees a second), or None to carry it on straight."""
    src = a.get('source') or ''
    if a.get('ground') or not (src.startswith('adsb') or src.startswith('adsr')):
        return None                                # placed by ground receivers (MLAT) or other: straight on
    # 0.15.1 (Rob 3 Dec 13:50 "planes spinning"; measured: a Boeing 777 (KLM686) and BA 777 (BAW82P) turned on the map at
    # 7.8-8° a second, an ATR at 7.8 - the map carried that for up to TURN_SECONDS (15 s), over 100°, then the next report
    # snapped them back). A turn rate is only used when it is one this kind of aircraft can really fly: airliners and other
    # fixed-wing planes about 3.5° a second (a standard turn is 3), helicopters 6, fast jets 8. Anything faster is a bad
    # reading: carried on straight instead.
    kind = plane_kind(a)[0]
    most = TURN_MAX if kind == 'mil-fighter' else 6.0 if ('heli' in kind or kind in ('police', 'ambulance', 'coastguard')) else 3.5
    own = a.get('turnRate')
    if own is not None and abs(own) <= most:
        r = own
    elif a.get('seenTurn') is not None and abs(a['seenTurn'] / 2) <= most:
        r = a['seenTurn'] / 2
    else:
        return None
    return round(r, 2) if abs(r) >= 0.05 else None


def fetch_national(src: str = 'lol') -> None:
    """0.4.0: both UK circles, merged (aircraft seen in both kept once, freshest report)."""
    got, started, size = {}, time.time(), 0
    for circle in NATIONAL:
        part = fetch_part(circle, src)
        if part is None:
            return                   # failed (already recorded): keep the last good copy
        raw_len, aircraft = part
        size += raw_len
        for a in aircraft:
            if a['hex'] not in got or a['reported'] > got[a['hex']]['reported']:
                got[a['hex']] = a
    for a in got.values():
        plan_landing(a)
    with LOCK:
        note_turns(got.values(), started)             # 0.10.0
        # 0.5.4 (owner 4 Nov 23:44-23:45, Manchester: a plane "vanished then reappeared a couple of times on the runway",
        # "straight down the runway"): near the ground receivers lose planes now and then, and ADSB.lol leaves a plane
        # out of an answer while it has nothing fresh. A plane missing from one answer is kept where it was last
        # reported (fading as usual) until DROP_AFTER (90 s) has passed since that report, instead of vanishing.
        for a in STATE['aircraft']:
            if a['hex'] not in got and started - a['reported'] <= a.get('keep', DROP_AFTER):
                got[a['hex']] = a
        STATE.update(aircraft=list(got.values()), fetchedAt=started, circle='national', downloadBytes=size, source=src)
        succeeded(src)
    print(f'{NAMES[src]} OK: {len(got)} aircraft over the UK, {size//1024} KB', flush=True)
    count_types(list(got.values()))


def fetch_part(circle, src: str = 'lol'):
    """One circle from one source; (bytes, aircraft) or None after recording the failure."""
    clat, clon, radius = circle
    url = URLS[src].format(lat=clat, lon=clon, radius=radius)
    headers = {'User-Agent': f'TPA-Air-Engine/{ENGINE_VERSION} (+mailto:tpaprojectuk@gmail.com)', 'Accept': 'application/json'}
    if src == 'fly':
        headers['X-Api-Key'] = FLY_KEY          # 0.8.0: FlyItalyADSB's key header (its v2 format also takes api-auth)
        headers['api-auth'] = FLY_KEY
    elif KEY:
        headers['api-auth'] = KEY
    started = time.time()
    with LOCK:
        SRC[src]['requests'] += 1
        if src == 'fly':
            budget_count()
    try:
        with urlopen(Request(url, headers=headers), timeout=20, context=context()) as res:
            raw = res.read(MAX_DOWNLOAD + 1)
        if len(raw) > MAX_DOWNLOAD:
            raise ValueError('too-large')
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError('not-an-object')
        return len(raw), parse(payload, started)
    except HTTPError as exc:
        quota = quota_wait(exc)
        _fail(src, f'{CODES[src]}-http-{exc.code}', exc.code in (401, 403, 429, 451), max(retry_after(exc), quota), quota > 0)
    except (URLError, TimeoutError, OSError) as exc:
        _fail(src, 'network-' + type(exc).__name__, False)
    except ValueError as exc:
        _fail(src, 'bad-data-' + str(exc)[:30], False)
    return None


def fetch_once(circle, src: str = 'lol') -> None:
    part = fetch_part(circle, src)
    if part is None:
        return
    raw_len, aircraft = part
    with LOCK:
        note_turns(aircraft, time.time())             # 0.10.0
        STATE.update(aircraft=aircraft, fetchedAt=time.time(), circle=circle, downloadBytes=raw_len, source=src)
        succeeded(src)
    count_types(aircraft)
    print(f'{NAMES[src]} OK: {len(aircraft)} aircraft within {circle[2]} nm, {raw_len//1024} KB', flush=True)


def succeeded(src: str) -> None:
    """Call with LOCK held."""
    s = SRC[src]
    s.update(lastError='', consecutiveErrors=0, quota=False)
    STATE['downloadsThisRun'] += 1
    calm_check(src, time.time())


def retry_after(exc) -> int:
    """0.7.0: the service's own "try again after N seconds", if it sent one (capped at 1 hour)."""
    try:
        value = int(str((exc.headers or {}).get('Retry-After', '')).strip())
    except (TypeError, ValueError, AttributeError):
        return 0
    return max(0, min(3600, value))


def quota_wait(exc) -> int:
    """0.8.0 (owner 11 Nov 11:55: ADSB.lol answered x-ratelimit-limit "500, 500;w=86400", remaining 0, reset 43500):
    when the service says the allowance is used up, the seconds until it is renewed (at most a day and ten minutes)."""
    try:
        headers = exc.headers or {}
        remaining = str(headers.get('x-ratelimit-remaining', '')).split(',')[0].strip()
        reset = str(headers.get('x-ratelimit-reset', '')).split(',')[0].strip()
        if remaining == '0' and reset.isdigit():
            return max(60, min(86400 + 600, int(reset) + 60))
    except (TypeError, ValueError, AttributeError):
        pass
    return 0


def _fail(src: str, code: str, long_pause: bool, wait_asked: int = 0, quota: bool = False) -> None:
    with LOCK:
        s = SRC[src]
        s['lastError'] = code[:60]
        s['consecutiveErrors'] += 1
        if long_pause:
            now = time.time()
            s['slowLevel'] = min(MAX_SLOW_LEVEL, s['slowLevel'] + 1)
            s['lastSlowDownAt'] = now
            s['cooldownUntil'] = now + max(COOLDOWN_SECONDS * s['slowLevel'], wait_asked)
            s['quota'] = quota
    print(f'{NAMES[src]} fetch failed:', code, '(allowance used up: waiting until it is renewed)' if quota else '', flush=True)


def choose(now: float):
    """0.8.0: FlyItalyADSB first (when its key is set and its month's budget is not spent), else ADSB.lol.
    A source that has said "slow down" or "allowance used up" is skipped until its pause ends. Call with LOCK held."""
    for src in ORDER:
        if now < SRC[src]['cooldownUntil']:
            continue
        if src == 'fly' and budget_left() <= 0:
            continue
        return src
    return None


# 0.8.4 (owner 11 Nov 20:55, the plane refresh tweak): the poller looks every second whether a round is due (was every
# 5 s, which could add up to 5 s to each round), and the page asks every 5 s (was 10 s). Visible updates come about every
# 12 s instead of ~18 s. The number of requests to FlyItalyADSB is unchanged: the budget still sets the pace.
POLLER_TICK = 1
PAGE_POLL_MS = 5000


def poller() -> None:
    while True:
        WAKE.wait(timeout=POLLER_TICK)
        WAKE.clear()
        now = time.time()
        if ALWAYS_ON:                          # 0.4.0: the whole UK, at a fixed pace
            with LOCK:
                # 0.7.0 (owner 11 Nov): only while someone is looking at the map - no more asking all day and night.
                viewed = now - STATE['lastDemandAt'] < DEMAND_WINDOW
                budget_roll()
                if viewed:                     # 0.16.0: watched time this month, for the pace
                    BUDGET['watched'] += max(0.0, min(5.0, now - (STATE.get('tickAt') or now)))
                STATE['tickAt'] = now
                src = choose(now)
                go = False
                if src and (viewed or (STEADY and src == 'fly')):     # 0.17.0: steady - FlyItalyADSB, watched or not
                    base = pace(src)
                    errors = SRC[src]['consecutiveErrors']
                    wait = base * min(6, 2 ** max(0, errors - 1)) if errors else base
                    go = now - STATE['lastAttemptAt'] >= wait
                elif (src == 'fly' and IDLE_FRESH_SECONDS and budget_left() > FLY_BUDGET * IDLE_RESERVE
                      and not SRC['fly']['consecutiveErrors']):
                    # 0.16.0: nobody watching - keep the positions fresh for the next visitor
                    go = now - STATE['lastAttemptAt'] >= IDLE_FRESH_SECONDS
                if go:
                    STATE['lastAttemptAt'] = now
            if go:
                fetch_national(src)
            continue
        with LOCK:
            viewed = now - STATE['lastDemandAt'] < DEMAND_WINDOW
            wanted = STATE['wanted'] if viewed else None
            src = choose(now)
            go = False
            if viewed and wanted is not None and src:
                base = pace(src)
                errors = SRC[src]['consecutiveErrors']
                wait = base * min(6, 2 ** max(0, errors - 1)) if errors else base
                due = now - STATE['lastAttemptAt'] >= wait
                uncovered = not circle_covers(STATE['circle'], wanted) and now - STATE['lastAttemptAt'] >= 3
                go = due or uncovered
            circle = circle_for(wanted) if go else None
            if go:
                STATE['lastAttemptAt'] = now
        if go:
            fetch_once(circle, src)


def when(ts: float) -> str:
    """'at 00:01' within a day, otherwise 'on 1 Dec'."""
    try:
        from zoneinfo import ZoneInfo
        t = datetime.fromtimestamp(ts, ZoneInfo('Europe/London'))   # UK time, summer and winter
    except Exception:  # pragma: no cover - no time zone data: the server's own clock
        t = datetime.fromtimestamp(ts)
    return t.strftime('at %H:%M') if ts - time.time() <= 86400 else f"on {t.day} {t.strftime('%b')}"


def health(now: float) -> tuple[str, str]:
    """Call with LOCK held."""
    if all(now < SRC[s]['cooldownUntil'] for s in ORDER):
        s = SRC[ORDER[-1]] if ORDER[-1] == 'lol' and SRC['lol']['quota'] else SRC[ORDER[0]]
        src = ORDER[-1] if s is SRC[ORDER[-1]] else ORDER[0]
        name, until = NAMES[src], s['cooldownUntil']
        if s['quota']:
            msg = f'{name} daily limit reached · back {when(until)}' if src == 'lol' else f'{name} allowance used up · back {when(until)}'
        elif s['lastError'].endswith('-http-429'):
            msg = f'{name} asked us to slow down · paused {max(1, round((until - now) / 60))} min'
        else:
            msg = f'{name} refused the request · paused {max(1, round((until - now) / 60))} min'
        return ('stale' if STATE['fetchedAt'] else 'unavailable'), msg
    if not STATE['fetchedAt']:
        if SRC[ORDER[0]]['consecutiveErrors']:
            return 'unavailable', f'{NAMES[ORDER[0]]} not responding · retrying'
        return 'ready', f'Connecting to {NAMES[ORDER[0]]}…'  # "ready" so HQ sends the viewed area
    if now - STATE['fetchedAt'] > FRAME_TTL:
        return 'stale', 'Aircraft update delayed · showing last positions'
    return 'ready', ''


def note_demand(view=None) -> None:
    with LOCK:
        STATE['lastDemandAt'] = time.time()
        if view is not None:
            STATE['wanted'] = view
    WAKE.set()


WANTED = {'airlines': 'airline', 'airports': 'airport', 'routes': 'route', 'aircraft': 'aircraft',
          'model-type': 'model', 'code-blocks': 'block', 'countries': 'country'}   # 0.11.0: the last three
SCHEMA = """
    CREATE TABLE airline(icao TEXT PRIMARY KEY, name TEXT, iata TEXT);
    CREATE TABLE airport(icao TEXT PRIMARY KEY, name TEXT, iata TEXT, place TEXT, country TEXT, lat REAL, lon REAL);
    CREATE TABLE route(callsign TEXT PRIMARY KEY, number TEXT, airline TEXT, airports TEXT);
    CREATE TABLE aircraft(hex TEXT PRIMARY KEY, reg TEXT, model TEXT, operator TEXT, private INTEGER, year TEXT, type TEXT, maker TEXT);
    CREATE TABLE model(icao TEXT PRIMARY KEY, maker TEXT, model TEXT, engines TEXT, engine_type TEXT, species TEXT, wake TEXT, active INTEGER);
    CREATE TABLE block(start INTEGER, finish INTEGER, mil INTEGER, country TEXT);
    CREATE INDEX block_start ON block(start);
    CREATE TABLE country(iso TEXT PRIMARY KEY, name TEXT);"""
# 0.6.2: v2 adds the maker; 0.11.0: v3 adds type names (model-type), the ICAO code blocks (country, military) and country
# names - all in the same Virtual Radar Server download (CC0). The older file is used until the new one is built.
STANDING_FILE = 'standing-v3.sqlite'


def build_standing(stream, out_path: str) -> dict:
    """Reads the standing-data archive as it downloads (never all in memory) into a small SQLite file."""
    tmp = out_path + '.new'
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    counts = dict.fromkeys(WANTED.values(), 0)
    with tarfile.open(fileobj=stream, mode='r|gz') as tar:
        for m in tar:
            parts = m.name.split('/')
            if not m.isfile() or not m.name.endswith('.csv') or len(parts) < 3 or parts[1] not in WANTED or parts[2] != 'schema-01':
                continue
            kind = WANTED[parts[1]]
            for r in csv.DictReader(io.StringIO(tar.extractfile(m).read(8_000_000).decode('utf-8-sig', 'replace'))):   # one small file at a time
                def g(k, n=80):
                    return (r.get(k) or '').strip()[:n]
                if kind == 'airline' and g('ICAO'):
                    db.execute('INSERT OR REPLACE INTO airline VALUES (?,?,?)', (g('ICAO', 4).upper(), g('Name'), g('IATA', 3)))
                elif kind == 'airport' and g('ICAO'):
                    db.execute('INSERT OR REPLACE INTO airport VALUES (?,?,?,?,?,?,?)', (g('ICAO', 4).upper(), g('Name'), g('IATA', 3), g('Location'),
                               g('CountryISO2', 2), finite(r.get('Latitude')), finite(r.get('Longitude'))))
                elif kind == 'route' and g('Callsign'):
                    db.execute('INSERT OR REPLACE INTO route VALUES (?,?,?,?)',
                               (g('Callsign', 10).upper(), g('Number', 8), g('AirlineCode', 4).upper(), g('AirportCodes', 60).upper()))
                elif kind == 'model' and g('ICAO'):
                    # several rows per code (names, makers): the first active one wins, an inactive one only fills a gap
                    act = 1 if g('IsActive') == '1' else 0
                    db.execute('INSERT INTO model VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(icao) DO UPDATE SET maker=excluded.maker, '
                               'model=excluded.model, engines=excluded.engines, engine_type=excluded.engine_type, species=excluded.species, '
                               'wake=excluded.wake, active=excluded.active WHERE model.active=0 AND excluded.active=1',
                               (g('ICAO', 5).lstrip('-').upper(), g('Manufacturer'), g('Model'), g('Engines', 3), g('EngineTypeCode', 1),
                                g('SpeciesCode', 1), g('WakeTurbulenceCode', 1), act))
                elif kind == 'block' and g('Start'):
                    try:
                        db.execute('INSERT INTO block VALUES (?,?,?,?)', (int(g('Start', 6), 16), int(g('Finish', 6), 16),
                                                                         1 if g('IsMilitary') == '1' else 0, g('CountryISO2', 2).upper()))
                    except ValueError:
                        continue
                elif kind == 'country' and g('ISO'):
                    db.execute('INSERT OR REPLACE INTO country VALUES (?,?)', (g('ISO', 2).upper(), g('Name')))
                elif kind == 'aircraft' and g('ICAO'):
                    db.execute('INSERT OR REPLACE INTO aircraft VALUES (?,?,?,?,?,?,?,?)', (g('ICAO', 6).lower(), g('Registration', 12), g('ManufacturerAndModel'),
                               g('Operator'), 1 if g('IsPrivateOperator') == '1' else 0, g('YearBuilt', 4), g('ModelICAO', 4).upper(), g('Manufacturer', 60)))
                else:
                    continue
                counts[kind] += 1
    db.commit()
    db.close()
    if counts['airline'] < 1 or counts['airport'] < 1:
        os.remove(tmp)
        raise ValueError('standing data looked empty')
    os.replace(tmp, out_path)
    return counts


def standing_keeper() -> None:
    """Keeps the standing data at most a month old; tries again a day later if a download fails."""
    path = os.path.join(DATA_DIR, STANDING_FILE)
    old = next((o for o in (os.path.join(DATA_DIR, 'standing-v2.sqlite'), os.path.join(DATA_DIR, 'standing.sqlite'))
                if os.path.exists(o)), '')
    if not os.path.exists(path) and old:
        STANDING.update(path=old, builtAt=os.path.getmtime(old))      # routes and names keep working while v2 is built
    while True:
        age = time.time() - os.path.getmtime(path) if os.path.exists(path) else None
        if age is not None:
            STANDING.update(path=path, builtAt=os.path.getmtime(path))
        if age is None or age > STANDING_MAX_AGE:
            try:
                req = Request(STANDING_URL, headers={'User-Agent': f'TPA-Air-Engine/{ENGINE_VERSION}'})
                with urlopen(req, timeout=120, context=None if STANDING_URL.startswith('http:') else context()) as r:
                    if int(r.headers.get('Content-Length') or 0) > STANDING_MAX_DOWNLOAD:
                        raise ValueError('standing data too big')
                    counts = build_standing(r, path)
                os.utime(path)
                STANDING.update(path=path, builtAt=time.time(), error='', rows=counts)
                continue
            except Exception as exc:   # aircraft keep working without it, just with fewer details
                STANDING['error'] = (type(exc).__name__ + ': ' + str(exc))[:120]
                time.sleep(86400)
                continue
        time.sleep(min(86400, max(60, STANDING_MAX_AGE - age)))


def lookup_all(sql: str, args: tuple) -> list:
    if not STANDING['path']:
        return []
    try:
        db = sqlite3.connect(f"file:{STANDING['path']}?mode=ro", uri=True, timeout=2)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []


def lookup(sql: str, args: tuple):
    if not STANDING['path']:
        return None
    try:
        db = sqlite3.connect(f"file:{STANDING['path']}?mode=ro", uri=True, timeout=2)
        try:
            return db.execute(sql, args).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None


MODEL_CACHE = {'path': '', 'models': {}, 'blocks': None, 'countries': {}}


def _standing_cache():
    if MODEL_CACHE['path'] != STANDING['path']:
        MODEL_CACHE.update(path=STANDING['path'], models={}, blocks=None, countries={})
    return MODEL_CACHE


def model_of(code: str):
    """0.11.0: (maker, model, engines, engine type, species, wake) for a type code, from the standing data, or None."""
    code = (code or '').upper()
    if not code:
        return None
    c = _standing_cache()['models']
    if code not in c:
        if len(c) > 5000:
            c.clear()
        c[code] = lookup('SELECT maker, model, engines, engine_type, species, wake FROM model WHERE icao=?', (code,))
    return c[code]


def block_of(hexid: str):
    """0.11.0: (country name, military?) of the ICAO code block an aircraft address is in (the most specific block)."""
    try:
        n = int((hexid or '').lstrip('~'), 16)
    except ValueError:
        return None
    c = _standing_cache()
    if c['blocks'] is None:
        c['blocks'] = []
        if STANDING['path']:
            try:
                db = sqlite3.connect(f"file:{STANDING['path']}?mode=ro", uri=True, timeout=2)
                try:
                    c['blocks'] = db.execute('SELECT start, finish, mil, country FROM block ORDER BY finish - start').fetchall()
                    c['countries'] = dict(db.execute('SELECT iso, name FROM country').fetchall())
                finally:
                    db.close()
            except sqlite3.Error:
                c['blocks'] = []
    for start, finish, mil, iso in c['blocks']:
        if start <= n <= finish:
            name = c['countries'].get(iso, '') if iso not in ('ZZ', '') else ''
            return (name, bool(mil)) if name or mil else None
    return None


def airport_name(icao: str) -> str:
    row = lookup('SELECT name, iata, place FROM airport WHERE icao=?', (icao,))
    if not row:
        return icao
    name = re.sub(r'\s+(International\s+)?Airport$', '', row[0] or icao).strip() or icao
    # 0.6.5 (owner 11 Nov 00:42: "Sharm el-Sheikh Sharm El Sheikh"): compared without capitals, hyphens or spaces
    squash = lambda x: re.sub(r'[^a-z]', '', (x or '').lower())
    if row[2] and squash(row[2]) not in squash(name):
        name = f'{row[2]} {name}'
    return f'{name} ({row[1]})' if row[1] else name


ROUTE_SLACK_NM = 80


def off_route_nm(lat, lon, a, b) -> float:
    """How far a point is from the great-circle flight path between two airports (nautical miles)."""
    R = 3440.065
    p1, l1, p2, l2, p3, l3 = (math.radians(x) for x in (a[0], a[1], b[0], b[1], lat, lon))
    def dist(pa, la, pb, lb):
        h = math.sin((pb - pa) / 2) ** 2 + math.cos(pa) * math.cos(pb) * math.sin((lb - la) / 2) ** 2
        return 2 * math.asin(min(1.0, math.sqrt(h)))
    def bearing(pa, la, pb, lb):
        return math.atan2(math.sin(lb - la) * math.cos(pb), math.cos(pa) * math.sin(pb) - math.sin(pa) * math.cos(pb) * math.cos(lb - la))
    d13, d12 = dist(p1, l1, p3, l3), dist(p1, l1, p2, l2)
    xt = math.asin(max(-1.0, min(1.0, math.sin(d13) * math.sin(bearing(p1, l1, p3, l3) - bearing(p1, l1, p2, l2)))))
    at = math.acos(max(-1.0, min(1.0, math.cos(d13) / max(1e-12, math.cos(xt)))))
    if math.cos(bearing(p1, l1, p3, l3) - bearing(p1, l1, p2, l2)) < 0 or at > d12:   # beyond either end: distance to that airport
        return R * min(d13, dist(p2, l2, p3, l3))
    return R * abs(xt)


def route_plausible(lat, lon, stops) -> bool:
    spots = []
    for icao in stops:
        row = lookup('SELECT lat, lon FROM airport WHERE icao=?', (icao,))
        if not row or row[0] is None or row[1] is None:
            return False                 # cannot check it: not shown
        spots.append(row)
    return any(off_route_nm(lat, lon, spots[i], spots[i + 1]) <= ROUTE_SLACK_NM for i in range(len(spots) - 1))


# 0.11.0: autopilot modes as the plane sends them
MODE_WORDS = {'autopilot': 'Autopilot', 'vnav': 'VNAV', 'althold': 'Altitude hold', 'approach': 'Approach', 'lnav': 'LNAV',
              'tcas': 'TCAS'}
# 0.11.0 (Rob 19 Nov 13:44, "Squawk meanings"): UK SSR codes with a fixed meaning (CAA UK SSR Code Allocation Plan, AIP
# ENR 1.6 / NATS digital dataset; checked 19 Nov 2026 against two copies). Emergencies are shown by the Emergency row.
SQUAWK_UK = {'7000': 'Conspicuity code: not under a radar service (usually flying visually)',
             '2000': 'Entering UK airspace without a code yet, or on instruments without one given',
             '7001': 'Military fast jet at low level, or climbing out of low level',
             '7002': 'Flying in a danger area', '7003': 'Red Arrows, transiting or displaying',
             '7004': 'Aerobatics or display flying', '7005': 'High-energy manoeuvres',
             '7006': 'Military operations in a temporary reserved area', '7010': 'Flying circuits at an aerodrome',
             '7400': 'Unmanned aircraft that has lost its control link', '0000': 'Transponder data unreliable',
             '0006': 'British Transport Police air support', '0020': 'Air ambulance (HEMS)',
             '0024': 'Radar flight evaluation or calibration', '0030': 'Pilot unsure of position (FIR lost)',
             '0032': 'Police air support', '0033': 'Parachute dropping',
             '0034': 'Towing: banner, target or glider, or trailing an aerial', '0035': 'Selected helicopter flight',
             '0036': 'Helicopter pipeline or powerline inspection', '0037': 'Royal flight (helicopter)'}

COMPASS = ['north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west']
EMERGENCY = {'7700': 'General emergency (squawking 7700)', '7600': 'Radio failure (squawking 7600)',
             '7500': 'Unlawful interference (squawking 7500)'}


# 0.15.0 (Rob 3 Dec 12:25, Hawk POISN21: "the trails aren't looking as good as adsb"; measured 13:08 with tpa-trackcheck:
# our trail had 23 points in 10 minutes, FlyItalyADSB's own track of the same plane 82 - every 5 s, about 650 m apart - and
# the newest point 6-19 s old; 13:15 chose "Coloured by height" and "Last 30 minutes"). When a box asks with full=1 (the page's
# preview, ?track=1), the plane's full track today is fetched from FlyItalyADSB (GET /v2/history/{icao}/{date}, readsb trace
# format) and our own newer reports are added after its last point. Strictly rationed so ordinary plane updates never
# suffer (FlyItalyADSB allows 30 requests a minute and the UK already uses up to about 26 at busy times): one request per
# plane per TRACK_KEEP_SECONDS (shared by every viewer), at most TRACK_PER_MIN a minute and TRACK_DAILY a day, none in the
# last WORLD_RESERVE of the month's allowance, counted in the month like any other, and paused for TRACK_PAUSE_SECONDS after
# any refusal (429 etc.) without touching the UK's own fetching. Anything wrong: our own trail, as before.
_hist_test = os.environ.get('TPA_AIR_FLY_HISTORY_TEST_URL', '').strip()
if _hist_test and not re.match(r'^http://127\.0\.0\.1:\d+/', _hist_test):
    raise SystemExit('TPA_AIR_FLY_HISTORY_TEST_URL must point at 127.0.0.1 (testing only)')
FLY_HISTORY_URL = _hist_test or 'https://api.flyitalyadsb.com/v2/history/{hex}/{date}'
TRACK_KEEP_SECONDS = 120
TRACK_PER_MIN = 3
TRACK_DAILY = max(0, int(os.environ.get('TPA_AIR_TRACK_DAILY', '500') or 500))
TRACK_PAUSE_SECONDS = 600
TRAIL_MAX = 400
TRACK_LOCK = threading.Lock()
TRACK = {'cache': {}, 'recent': [], 'day': '', 'today': 0, 'pausedUntil': 0.0, 'requests': 0, 'lastError': '', 'served': 0}


def thin(pts, most):
    """Keep at most `most` points, evenly, always keeping the first and the newest."""
    if len(pts) <= most:
        return pts
    step = (len(pts) - 1) / (most - 1)
    return [pts[round(i * step)] for i in range(most)]


def track_allowed(now: float) -> str:
    """'' if a full-track request may be made now, else why not. Call with TRACK_LOCK held."""
    day = time.strftime('%Y-%m-%d', time.gmtime(now))
    if TRACK['day'] != day:
        TRACK.update(day=day, today=0)
    TRACK['recent'] = [t for t in TRACK['recent'] if now - t < 60]
    if not FLY_KEY:
        return 'no key'
    if now < TRACK['pausedUntil']:
        return 'paused'
    if len(TRACK['recent']) >= TRACK_PER_MIN:
        return 'per-minute cap'
    if TRACK['today'] >= TRACK_DAILY:
        return 'daily cap'
    with LOCK:
        if budget_left() < FLY_MONTHLY * WORLD_RESERVE:
            return 'month nearly used'
    return ''


def parse_track(payload: dict, since: float) -> list:
    """readsb trace -> [(time, lon, lat, feet or None)] newer than `since`, oldest first."""
    base = finite(payload.get('timestamp')) if isinstance(payload, dict) else None
    out = []
    for p in (payload.get('trace') if isinstance(payload, dict) and isinstance(payload.get('trace'), list) else [])[-5000:]:
        if not isinstance(p, list) or len(p) < 4:
            continue
        dt, lat, lon = finite(p[0]), finite(p[1]), finite(p[2])
        if dt is None or lat is None or lon is None or base is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        t = base + dt
        if t < since:
            continue
        alt = 0 if p[3] == 'ground' else (int(p[3]) if finite(p[3]) is not None and abs(p[3]) < 100_000 else None)
        out.append((t, round(lon, 5), round(lat, 5), alt))
    out.sort(key=lambda q: q[0])
    return out


def full_track(hexid: str, own: list, now: float) -> list:
    """0.15.0: FlyItalyADSB's track of this plane (last TRAIL_SECONDS), then our own newer reports; else `own`."""
    key = hexid.lstrip('~')
    if hexid.startswith('~') or not re.fullmatch(r'[0-9a-f]{6}', key):
        return own                               # an address the plane does not really have: no history kept for it
    with TRACK_LOCK:
        hit = TRACK['cache'].get(key)
        if hit and now - hit[0] < TRACK_KEEP_SECONDS:
            got = hit[1]
        else:
            why = track_allowed(now)
            if why:
                got = hit[1] if hit else None
            else:
                TRACK['recent'].append(now)
                TRACK['today'] += 1
                TRACK['requests'] += 1
                got = 'fetch'
    if got == 'fetch':
        got = None
        headers = {'User-Agent': f'TPA-Air-Engine/{ENGINE_VERSION} (+mailto:tpaprojectuk@gmail.com)',
                   'Accept': 'application/json', 'X-Api-Key': FLY_KEY, 'api-auth': FLY_KEY}
        url = FLY_HISTORY_URL.format(hex=key, date=time.strftime('%Y-%m-%d', time.gmtime(now)))
        err = ''
        try:
            with urlopen(Request(url, headers=headers), timeout=8, context=context()) as res:
                raw = res.read(MAX_DOWNLOAD + 1)
            if len(raw) > MAX_DOWNLOAD:
                raise ValueError('too-large')
            got = parse_track(json.loads(raw), now - TRAIL_SECONDS)
        except HTTPError as exc:
            err = f'flyitaly-history-http-{exc.code}'
        except (URLError, TimeoutError, OSError) as exc:
            err = 'network-' + type(exc).__name__
        except ValueError as exc:
            err = 'bad-data-' + str(exc)[:30]
        with LOCK:
            budget_count()
        with TRACK_LOCK:
            TRACK['lastError'] = err
            if err:
                if 'http-4' in err or 'http-5' in err:
                    TRACK['pausedUntil'] = now + TRACK_PAUSE_SECONDS
                got = (TRACK['cache'].get(key) or (0, None))[1]
            else:
                if len(TRACK['cache']) > 300:
                    for k in sorted(TRACK['cache'], key=lambda k: TRACK['cache'][k][0])[:100]:
                        TRACK['cache'].pop(k, None)
                TRACK['cache'][key] = (now, got)
    if not got:
        return own
    with TRACK_LOCK:
        TRACK['served'] += 1
    last = got[-1][0]
    return [p for p in got if now - p[0] <= TRAIL_SECONDS] + [p for p in own if p[0] > last]


def details(entity_id: str, full: bool = False) -> dict:
    out = {'component': COMPONENT, 'id': entity_id, 'rows': []}
    hexid = entity_id[4:] if entity_id.startswith('air:') else ''
    with LOCK:
        a = next((x for x in STATE['aircraft'] if x['hex'] == hexid), None)
        if a is None:                            # 0.9.0: a plane from a world look-round
            a = next((x for p in WORLD['places'].values() for x in p['aircraft'] if x['hex'] == hexid), None)
        if a is None:                            # 0.13.0: one from the worldwide military list
            a = next((x for x in MIL['aircraft'] if x['hex'] == hexid), None)
    if a is None:
        out['note'] = 'This aircraft is no longer being picked up.'
        return out
    rows = out['rows']

    # 0.6.0 (owner 10 Nov 21:24: "information available by click, but not all at once, so the casual map user isnt
    # overwhelmed"): rows marked 'more' are for enthusiasts, behind "More details" in the box.
    def add(label, value, more=True):
        if value:
            rows.append({'label': label, 'value': str(value)[:120], **({'more': True} if more else {})})
    sq = a.get('squawk') or ''
    if sq in EMERGENCY:
        add('Emergency', EMERGENCY[sq], more=False)
    elif a.get('emergency') and a['emergency'] != 'none':
        add('Emergency', 'Declared (' + a['emergency'] + ')', more=False)
    call = (a.get('flight') or '').upper()
    route = lookup('SELECT number, airline, airports FROM route WHERE callsign=?', (call,)) if call else None
    code = (route[1] if route and route[1] else call[:3]) if re.match(r'^[A-Z]{3}\d', call) else ''
    airline = lookup('SELECT name, iata FROM airline WHERE icao=?', (code,)) if code else None
    flight_name = call
    if airline:
        add('Airline', airline[0])
        number = route[0] if route and route[0] else call[3:]
        add('Flight', f'{airline[1]} {number} ({call})' if airline[1] and re.match(r'^\d', number) else call)
        if airline[1] and re.match(r'^\d', number):
            flight_name = airline[1] + number
    elif call:
        add('Flight', call)
    shown_route = False
    stops = []
    if route and route[2] and route[2] != 'UNKNOWN':
        stops = [x for x in route[2].split('-') if re.fullmatch(r'[A-Z0-9]{3,4}', x)][:5]
        # 0.5.3 (owner 4 Nov 23:36: TOM4MJ landed at Manchester, the box said Gatwick to Corfu): flight numbers are reused,
        # so the usual route can be out of date. It is shown only if the plane is actually on (or near) that route.
        if len(stops) >= 2 and route_plausible(a['lat'], a['lon'], stops):
            add('From', airport_name(stops[0]))
            if len(stops) > 2:
                add('Via', ', '.join(airport_name(x) for x in stops[1:-1]))
            add('To', airport_name(stops[-1]))
            shown_route = True
    known = lookup('SELECT reg, model, operator, private, year, type FROM aircraft WHERE hex=?', (a['hex'],)) or ('', '', '', 0, '', '')
    if a['type'] and known[5] and known[5] != a['type'].upper():
        known = ('', '', '', 0, '', '')            # out of date: the plane says it is something else
    # ADSB.lol's name is in capitals ("BOEING 777-300ER"): "Boeing 777-300ER", model numbers left alone
    desc = ' '.join(w.capitalize() if w.isalpha() and w.isupper() and len(w) > 2 else w for w in (a.get('desc') or '').split())
    tcode = (a['type'] or known[5] or '').upper()
    mt = model_of(tcode)
    # 0.11.0 (Rob 19 Nov 13:40-13:46: 47 planes showed only their type code, "V22", "B764", "C56X"): the type list's maker
    # and model when nothing better is known; airport towers and vehicles say what they are
    listed = ''
    if mt and mt[1]:
        listed = mt[1] if mt[0] and mt[1].lower().startswith(mt[0].lower()) else ' '.join(x for x in (mt[0], mt[1]) if x)
    ground_kind = plane_kind(a)[0]
    if ground_kind.startswith('ground-'):
        aircraft = KIND_WORDS[ground_kind]
    else:
        aircraft = desc or known[1] or TYPE_NAMES.get(tcode) or listed or a['type']
    add('Aircraft', aircraft, more=False)
    operator = a.get('operator') or ('Private' if known[3] else known[2])
    if operator and not (airline and operator.lower() == airline[0].lower()):
        add('Operator', operator)
    add('Registration', a['reg'] or known[0])
    add('Built', a.get('year') or known[4])
    if a['ground']:
        add('Height', 'On the ground')
    elif a['alt'] is not None:
        climb = a.get('climb')
        how = 'level' if climb is None or abs(climb) < 300 else (f'climbing {abs(climb):,.0f} ft/min' if climb > 0 else f'descending {abs(climb):,.0f} ft/min')
        if a['alt'] < LOW_FEET:
            how = 'descending' if climb is not None and climb <= -300 else 'climbing' if climb is not None and climb >= 300 else ''   # 0.14.3: no "landing" unless told
            add('Height', f'Below {LOW_FEET:,} ft' + (f' · {how}' if how else ''))
        else:
            add('Height', f"{a['alt']:,} ft · {how}")
    if a.get('knots') is not None and (not a['ground'] or a['knots'] >= 10):
        add('Speed', f"{round(a['knots'] * 1.15078):,} mph · {a['knots']:,} knots")
    if a['heading'] is not None and not a['ground']:
        add('Heading', f"{COMPASS[int((a['heading'] + 22.5) % 360 // 45)]} ({round(a['heading']) % 360}°)")
    kind, kind_words, kind_from = plane_kind(a)
    # 0.6.2 (owner 22:32 "For everyone: Kind"): the kind is shown to everyone; where it came from is in More details
    add('Kind', kind_words, more=False)
    if kind_from:
        add('Kind from', kind_from[0].upper() + kind_from[1:])
    add('Type code', (a['type'] or known[5] or '').upper())
    maker = lookup('SELECT maker FROM aircraft WHERE hex=?', (a['hex'],))
    if maker and maker[0] and known[1]:
        add('Manufacturer', maker[0])
    speeds = [f'{round(a[k]):,} knots {k.upper()}' for k in ('ias', 'tas') if a.get(k) is not None and 0 < a[k] < 1000]
    add('Airspeed', ' · '.join(speeds))
    if a.get('selAlt') is not None and 0 < a['selAlt'] < 60000 and not a['ground']:
        add('Selected height', f"{int(round(a['selAlt'] / 100) * 100):,} ft (set on the autopilot)")
    add('Position from', SOURCES.get(a.get('source') or '', ''))
    if a.get('private'):
        add('Privacy', "The owner asked trackers to hide it: shown on this page only")
    if kind:
        out['picture'] = kind
    photo = PHOTO_BY_CODE.get((a['type'] or known[5] or '').upper())
    if kind == 'mil-tanker' and (a['type'] or known[5] or '').upper() in VOYAGER_CODES:
        photo = 'voyager'                                          # 0.14.4: not the airliner picture
    if photo:
        out['photo'], out['photoName'] = photo, PHOTOS[photo][0]      # 0.8.1: TPA's own picture of the type
    add('Squawk', sq)
    add('ICAO code', a['hex'].upper())

    # 0.11.0 (Rob 19 Nov 13:44, for the plane enthusiasts' page /planes: "Full type and variant, Operator and country,
    # Flight data, Squawk meanings"): rows marked 'pro' are shown only there (inside More details). Only what the plane
    # sends or the standing data knows - nothing guessed.
    def pro(label, value):
        if value:
            rows.append({'label': label, 'value': str(value)[:120], 'more': True, 'pro': True})
    blk = block_of(a['hex'])
    if blk:
        pro('Registered in', blk[0] + (' · military aircraft address' if blk[1] else '') if blk[0] else 'Military aircraft address')
        if blk[1] and blk[0] and not any(r['label'] in ('Operator', 'Airline') for r in rows):
            pro('Operator', blk[0] + ' military')
    if mt:
        word = {'J': 'jet', 'T': 'turboshaft' if mt[4] == 'H' else 'turboprop', 'P': 'piston', 'E': 'electric', 'R': 'rocket'}.get(mt[3], '')
        if mt[2] and mt[2].isdigit() and word:
            pro('Engines', f'{mt[2]} × {word}')
        pro('Wake category', {'L': 'Light', 'M': 'Medium', 'H': 'Heavy', 'J': 'Super'}.get(mt[5], ''))
    if not a['ground']:
        m = a.get('mach')
        if m is not None and 0.1 <= m <= 3:
            pro('Mach', f'Mach {m:.2f}')
        if a.get('windKt') is not None and a.get('windDir') is not None and 1 <= a['windKt'] < 300:
            pro('Wind at the plane', f"{a['windKt']:.0f} knots from {round(a['windDir']) % 360:03d}°")
        if a.get('oat') is not None and -90 < a['oat'] < 60:
            pro('Outside air', f"{a['oat']:.0f} °C")
        if a.get('altGeom') is not None and -2000 < a['altGeom'] < 70000:
            pro('GPS height', f"{int(round(a['altGeom'] / 25) * 25):,} ft")
        if a.get('navHeading') is not None and 0 <= a['navHeading'] <= 360:
            pro('Autopilot heading', f"{round(a['navHeading']) % 360:03d}°")
        if a.get('qnh') is not None and 900 < a['qnh'] < 1100:
            pro('Altimeter setting', f"{a['qnh']:.0f} hPa")
        modes = [MODE_WORDS.get(x.lower(), x) for x in a.get('navModes') or []]
        pro('Autopilot modes', ', '.join(modes))
        tr = a.get('turnRate')
        if tr is not None and 0.3 <= abs(tr) <= 30:
            pro('Turning', f"{abs(tr):.1f}° a second to the {'right' if tr > 0 else 'left'}"
                + (f" · banked {abs(a['roll']):.0f}°" if a.get('roll') is not None and abs(a['roll']) < 90 else ''))
    pro('Squawk meaning', SQUAWK_UK.get(sq, ''))
    now_t = time.time()
    with LOCK:
        own = [p for p in TRAILS.get(a['hex'], []) if now_t - p[0] <= TRAIL_SECONDS]
    pts = own if not full else full_track(a['hex'], own, now_t)
    pts = thin(pts, TRAIL_MAX)
    if len(pts) >= 2:
        out['trail'] = [[p[1], p[2]] for p in pts]    # 0.11.0: where it has been ([lon, lat]); 0.15.0: 30 minutes
        out['trailAlt'] = [p[3] if isinstance(p[3], int) and -2000 <= p[3] <= 90_000 else None for p in pts]   # 0.15.0: height (ft)
        out['trailTime'] = [int(p[0] * 1000) for p in pts]   # 0.17.1: when (ms): the map cuts the trail by time, not by nearness
    cat = a.get('category') or ''
    add('Kind code', f'{cat} ({CATEGORY[cat]})' if cat in CATEGORY else cat)
    ago = max(0, round(time.time() - a['reported'])) if a.get('reported') else None
    if ago is not None:
        add('Last report', f'{ago} second{"" if ago == 1 else "s"} ago')
    # 0.6.0: the sentence, what it is doing, and how far along it is - for everyone
    reg = a['reg'] or known[0]
    if airline and flight_name:
        who = f'{airline[0]} flight {flight_name}'
    elif call and call.replace('-', '') != (reg or '').replace('-', ''):
        who = f'flight {call}'
    elif aircraft:
        who = f'{"an" if aircraft[:1].upper() in "AEIOU" else "a"} {aircraft}' + (f' ({reg})' if reg else '')
    else:
        who = f'aircraft {reg or a["hex"].upper()}'
    doing = doing_words(a, stops if shown_route else [])
    trip = ''
    if shown_route:
        # 0.6.6 (owner 11 Nov 01:04, EZY58JU near Bedford: "it just looked strange that it hadn't set off from liverpool but was
        # reporting it did"): the route is the one the flight number usually flies, so it is said that way - unless the plane is
        # plainly on it (just taken off from, coming in to land at, or on the ground at one of its airports).
        ends = {short_airport(stops[0]), short_airport(stops[-1])}
        sure = any(doing.startswith(p) and doing[len(p):] in ends for p in ('Just taken off from ', 'Coming in to land at ', 'On the ground at '))
        trip = (', from ' if sure else ', which usually flies from ') + short_airport(stops[0]) \
            + (f' via {", ".join(short_airport(x) for x in stops[1:-1])}' if len(stops) > 2 else '') + f' to {short_airport(stops[-1])}'
    if kind.startswith('ground-'):                 # 0.8.3: an airport vehicle or tower, not a plane
        out['summary'] = f'This is {"an" if kind_words[:1] in "AEIOU" else "a"} {kind_words.lower()}' + (f' ({call})' if call else '') + '.'
        out['photo'], out['photoName'] = kind[7:], kind_words
        if doing:
            out['doing'] = doing
        return out
    out['summary'] = f'This is {who}{trip}.'
    if doing:
        out['doing'] = doing
    if shown_route and len(stops) == 2 and not a['ground']:
        progress = progress_words(a, stops)
        if progress:
            out['progress'] = progress
    if shown_route:
        out['note'] = 'Route: the one this flight number usually flies (Virtual Radar Server data).'
    return out


# 0.6.1 plane kinds (owner 10 Nov 21:24: "plane kinds"; 22:19 the owner makes the box pictures). Type codes are ICAO's.
WIDEBODY = {'A332', 'A333', 'A338', 'A339', 'A342', 'A343', 'A345', 'A346', 'A359', 'A35K', 'A388', 'B744', 'B748', 'B762', 'B763',
            'B764', 'B772', 'B77L', 'B77W', 'B778', 'B779', 'B788', 'B789', 'B78X', 'MD11', 'A306', 'A30B', 'A310', 'IL96', 'B74S'}
AIRLINER = {'A318', 'A319', 'A320', 'A321', 'A19N', 'A20N', 'A21N', 'B731', 'B732', 'B733', 'B734', 'B735', 'B736', 'B737', 'B738',
            'B739', 'B37M', 'B38M', 'B39M', 'B3XM', 'B752', 'B753', 'B712', 'E170', 'E175', 'E190', 'E195', 'E290', 'E295', 'BCS1',
            'BCS3', 'CRJ1', 'CRJ2', 'CRJ7', 'CRJ9', 'CRJX', 'RJ85', 'RJ1H', 'B461', 'B462', 'B463', 'F70', 'F100', 'E135', 'E145',
            'SU95', 'C919', 'MD82', 'MD83', 'MD87', 'MD88', 'MD90'}
TURBOPROP = {'AT43', 'AT45', 'AT46', 'AT72', 'AT73', 'AT75', 'AT76', 'DH8A', 'DH8B', 'DH8C', 'DH8D', 'SF34', 'SB20', 'JS31', 'JS32',
             'JS41', 'D328', 'B190', 'F50', 'SW4', 'L410', 'DHC6', 'BN2P', 'TRIS', 'C212'}
BIZJET = {'C25A', 'C25B', 'C25C', 'C25M', 'C501', 'C510', 'C525', 'C550', 'C560', 'C56X', 'C650', 'C680', 'C68A', 'C700', 'C750',
          'CL30', 'CL35', 'CL60', 'GL5T', 'GL6T', 'GL7T', 'GLEX', 'GLF4', 'GLF5', 'GLF6', 'G150', 'G280', 'E35L', 'E50P', 'E55P',
          'E545', 'E550', 'F2TH', 'F900', 'FA7X', 'FA8X', 'FA6X', 'FA50', 'LJ35', 'LJ40', 'LJ45', 'LJ60', 'LJ75', 'H25B', 'H25C',
          'PC24', 'PRM1', 'HDJT', 'SF50', 'BE40', 'ASTR', 'GALX'}
# 0.14.5 (Rob 3 Dec 12:08, microlight G-CBZH): ULAC ("microlight") and SSDR (single-seat deregulated) are light aircraft;
# a microlight that sent only its code had no kind at all, so the map drew it as an airliner
LIGHT = {'ULAC', 'SSDR', 'C150', 'C152', 'C162', 'C170', 'C172', 'C177', 'C182', 'C206', 'C210', 'C208', 'PA18', 'PA22', 'PA24', 'PA28', 'P28A',
         'P28B', 'P28R', 'P28T', 'PA32', 'PA34', 'PA38', 'PA44', 'PA46', 'DA20', 'DA40', 'DA42', 'DA62', 'SR20', 'SR22', 'BE33',
         'BE35', 'BE36', 'BE55', 'BE58', 'BE9L', 'BE20', 'B350', 'PC12', 'TBM7', 'TBM8', 'TBM9', 'AA5', 'RV6', 'RV7', 'RV8', 'RV9',
         'RV10', 'C42', 'EV97', 'TOBA', 'TB20', 'TAMP', 'M20P', 'M20T', 'J3', 'CUB', 'DR40', 'AP22', 'P92', 'SIRA', 'G115'}
HELICOPTER = {'EC20', 'EC30', 'EC35', 'EC45', 'EC55', 'EC75', 'EC25', 'AS50', 'AS55', 'AS65', 'AS32', 'A109', 'A119', 'A139', 'A149',
              'A169', 'A189', 'AW09', 'B06', 'B407', 'B429', 'B412', 'R22', 'R44', 'R66', 'S76', 'S92', 'H160', 'H175', 'NH90',
              'EH10', 'MI8', 'GAZL', 'LYNX', 'H64', 'H47', 'H60', 'EXPL', 'B505'}
GLIDER = {'GLID', 'DG80', 'DUOD', 'ASK2', 'ASW2', 'LS8', 'DISC', 'VENT'}
CARGO_AIRLINES = {'DHK', 'BCS', 'DAE', 'DHX', 'FDX', 'UPS', 'CLX', 'GTI', 'ABX', 'ATN', 'ABR', 'SWN', 'BOX', 'GEC', 'CKS', 'NCA',
                  'MPH', 'TAY', 'QAC', 'CAO', 'CKK', 'KZR', 'ICV', 'AHK', 'LCO', 'MSX', 'NPT', 'EXS'}
# 0.6.3 (owner 10 Nov 23:21: "Split for military please and include military helicopters. I would also like police/air
# ambulance/coastguard under a seperate filter"). Military by type code; emergency services by the callsigns the CAA gives
# them (CAP 413 / SARG policy 130): Police UKP, Helimed HLE, Coastguard SRD, British Rescue SRG.
MIL_FIGHTER = {'EUFI', 'F35', 'F35A', 'F35B', 'F35C', 'TOR', 'F16', 'F15', 'F15E', 'F18H', 'F18S', 'F22', 'HAWK', 'T45', 'RFAL', 'A10',
               'JAS39', 'GRIF', 'M2000', 'M346', 'L39', 'F5', 'F4', 'MIR2', 'AJET', 'T38', 'F2', 'SU27', 'MG29', 'L159'}   # 0.14.4: L159 (Rob 12:00)
MIL_TANKER = {'K35R', 'K35E', 'KC10', 'K46', 'KC46', 'A332', 'A3ST', 'MRTT', 'KC2', 'K767', 'B762'}
MIL_TRANSPORT = {'A400', 'C17', 'C130', 'C30J', 'C295', 'CN35', 'C160', 'C5M', 'C5', 'C27J', 'KC39', 'C2', 'B462', 'B752', 'D228',
                 'BE20', 'B350', 'C750', 'GLF5', 'GLEX', 'A319', 'A320', 'A321', 'B737', 'B738', 'C40', 'C32', 'A124', 'IL76', 'C12'}
MIL_SURVEILLANCE = {'E3TF', 'E3CF', 'E737', 'E7', 'P8', 'RC35', 'R135', 'U2', 'RQ4', 'Q4', 'MQ9', 'Q9', 'E8', 'P3', 'E2', 'SHAD', 'E6',
                    'GLF4', 'G550', 'MQ1', 'HRON', 'WK45', 'PROT'}
SERVICES = {'UKP': ('police', 'Police'), 'HLE': ('ambulance', 'Air ambulance'), 'SRD': ('coastguard', 'Coastguard'),
            'SRG': ('coastguard', 'Coastguard')}
KIND_WORDS = {'military': 'Military', 'mil-fighter': 'Military fast jet', 'mil-tanker': 'Military tanker',
              'mil-transport': 'Military transport', 'mil-helicopter': 'Military helicopter', 'mil-surveillance': 'Military surveillance', 'cargo': 'Cargo plane', 'helicopter': 'Helicopter', 'glider': 'Glider', 'widebody': 'Large airliner',
              'airliner': 'Airliner', 'turboprop': 'Propeller airliner', 'bizjet': 'Business jet', 'light': 'Light aircraft',
              'ground-emer': 'Airport fire and rescue vehicle', 'ground-gnd': 'Airport service vehicle',
              'ground-twr': 'Airport tower transmitter',
              # 0.11.0 (Rob 19 Nov 13:40: a CV-22 Osprey was "Military helicopter" with a Chinook picture): from the type
              # list's aircraft class (T = tiltrotor, G = gyroplane); the box shows no "typical" picture for these
              'mil-tiltrotor': 'Military tiltrotor', 'tiltrotor': 'Tiltrotor', 'gyroplane': 'Gyroplane'}


# 0.8.3 (owner 11 Nov 15:45 count: TWR 8, GND 7, EMER 4 "planes"; 16:31 option B): airport towers, service vehicles and fire
# engines carry transmitters too. They are their own kinds: never counted or drawn as planes; the map shows them only close in.
GROUND = {'EMER': 'ground-emer', 'GND': 'ground-gnd', 'TWR': 'ground-twr', 'C1': 'ground-emer', 'C2': 'ground-gnd', 'C3': 'ground-twr'}


def plane_kind(a) -> tuple:
    """(kind, words, where it came from) - or ('', 'Not known', '') when there is nothing to go on. Never a guess."""
    t, cat, call = (a.get('type') or '').upper(), a.get('category') or '', (a.get('flight') or '').upper()
    if t in GROUND or cat in GROUND:
        kind = GROUND[t] if t in GROUND else GROUND[cat]
        return kind, KIND_WORDS[kind], 'from its type code' if t in GROUND else 'from what it reports'
    if re.match(r'^[A-Z]{3}\d', call) and call[:3] in SERVICES:
        # 0.6.4 (owner 23:53: "the police for example use planes and helicopters"): a plane gets "-plane" (its own icon)
        kind, words = SERVICES[call[:3]]
        if cat != 'A7' and t not in HELICOPTER and (t or cat):
            kind, words = kind + '-plane', words + ' plane'
        return kind, words, 'from its callsign'
    reported = 'from what it reports'
    species = (model_of(t) or ('',) * 6)[4] if t else ''      # 0.11.0: L plane, H helicopter, T tiltrotor, G gyroplane
    if species == 'T':
        kind = 'mil-tiltrotor' if a.get('military') else 'tiltrotor'
        return kind, KIND_WORDS[kind], 'from the aircraft database and its type code' if a.get('military') else 'from its type code'
    if species == 'G':
        return 'gyroplane', KIND_WORDS['gyroplane'], 'from its type code'
    # 0.14.4 (Rob 3 Dec 12:00, L-159 COUGAR13 / G-DKND "showing as non military"): civil-registered fast jets flown by
    # the companies that train the armed forces (adversary training) are not marked military in the database. A type that
    # is only ever a fast jet or jet trainer is drawn and filtered as a military fast jet anyway, and the box says why.
    # (L-39 left out: several fly in private hands as display jets.)
    if not a.get('military') and t in MIL_FIGHTER and t != 'L39':
        return 'mil-fighter', KIND_WORDS['mil-fighter'], 'from its type code (a fast jet type; civil registered, usually a company training the armed forces)'
    if a.get('military'):
        if cat == 'A7' or t in HELICOPTER or species == 'H':
            kind = 'mil-helicopter'
        else:
            kind = next((k for k, codes in (('mil-fighter', MIL_FIGHTER), ('mil-surveillance', MIL_SURVEILLANCE),
                                            ('mil-tanker', MIL_TANKER), ('mil-transport', MIL_TRANSPORT)) if t in codes), '')
            kind = kind or ('mil-fighter' if cat == 'A6' else 'military')
        return kind, KIND_WORDS[kind], 'from the aircraft database' + (' and its type code' if t and kind != 'military' else '')
    if cat == 'A7' or t in HELICOPTER or species == 'H':
        return 'helicopter', KIND_WORDS['helicopter'], reported if cat == 'A7' else 'from its type code'
    if cat == 'B1' or t in GLIDER:
        return 'glider', KIND_WORDS['glider'], reported if cat == 'B1' else 'from its type code'
    if cat == 'B2':
        return 'balloon', 'Balloon', reported          # 0.6.4: the owner's balloon icon
    if cat in ('B6', 'B7'):
        return 'other', {'B6': 'Drone', 'B7': 'Space vehicle'}[cat], reported
    if cat == 'B4':
        return 'light', 'Microlight', reported
    if re.match(r'^[A-Z]{3}\d', call) and call[:3] in CARGO_AIRLINES:
        return 'cargo', KIND_WORDS['cargo'], 'cargo airline'
    for kind, codes in (('widebody', WIDEBODY), ('airliner', AIRLINER), ('turboprop', TURBOPROP), ('bizjet', BIZJET), ('light', LIGHT)):
        if t in codes:
            return kind, KIND_WORDS[kind], 'from its type code'
    by_cat = {'A1': 'light', 'A3': 'airliner', 'A4': 'airliner', 'A5': 'widebody'}.get(cat)
    if by_cat:
        return by_cat, KIND_WORDS[by_cat], reported
    return '', 'Not known', ''


# 0.14.0 Spotlight (Rob 3 Dec 2026: "pick out and highlight interesting planes, with an 'only interesting ones' filter and a
# small 'up right now' list ... Tag on the server from callsigns and plane types, keeping processor cost low"). Four groups:
# emergency (coastguard / rescue, air ambulance, police, and any plane squawking 7500 / 7600 / 7700), historic and display
# (warbirds and classics, the Red Arrows, display flying), rare visitors (Beluga, the giant Antonovs, oddities) and
# military. Each plane is tagged once, when its report is read (parse), from what it sends: callsign, type code, squawk,
# the database's military flag and operator, and the year it was built. Nothing is guessed: no match, no tag.
SPOT_ORDER = ('emergency', 'historic', 'rare', 'military')
SPOT_WORDS = {'emergency': 'Emergency', 'historic': 'Historic and display', 'rare': 'Rare visitor', 'military': 'Military'}
# UK squawks (the CAA's code plan, already in SQUAWK_UK) that say what an emergency-service flight is doing
SPOT_SERVICE_SQUAWKS = {'0020': 'Air ambulance', '0032': 'Police', '0006': 'British Transport Police'}
SPOT_SERVICE_WORDS = {'police': 'Police helicopter', 'police-plane': 'Police plane', 'ambulance': 'Air ambulance',
                      'ambulance-plane': 'Air ambulance plane', 'coastguard': 'Coastguard helicopter',
                      'coastguard-plane': 'Coastguard plane'}
# the operator's name in the aircraft database (lower case words): only these plain, unmistakable ones
SPOT_OPERATORS = (('air ambulance', 'Air ambulance'), ('coastguard', 'Coastguard'), ('police', 'Police'))
# historic types (ICAO type codes, as the trackers use them; the same codes as the map's top-down shapes)
SPOT_HISTORIC = {'SPIT': 'Supermarine Spitfire', 'HURI': 'Hawker Hurricane', 'LANC': 'Avro Lancaster', 'DC3': 'Douglas Dakota',
                 'C47': 'Douglas Dakota', 'P51': 'P-51 Mustang', 'CAT': 'Consolidated Catalina', 'T6': 'North American Harvard',
                 'HUNT': 'Hawker Hunter', 'JPRO': 'BAC Jet Provost', 'FURY': 'Hawker Sea Fury', 'B17': 'B-17 Flying Fortress',
                 'B25': 'B-25 Mitchell', 'ME09': 'Messerschmitt Bf 109', 'CORS': 'Vought Corsair', 'P40': 'P-40 Warhawk',
                 'P47': 'P-47 Thunderbolt', 'DH82': 'De Havilland Tiger Moth', 'DHC1': 'De Havilland Chipmunk',
                 'VAMP': 'De Havilland Vampire', 'GNAT': 'Folland Gnat', 'DH89': 'De Havilland Dragon Rapide',
                 'B29': 'B-29 Superfortress', 'MOSQ': 'De Havilland Mosquito'}
SPOT_OLD_YEAR = 1960            # built this year or before: historic, whatever the type
# rare visitors: outsize freighters and old or unusual big types seldom seen over the UK
SPOT_RARE = {'A3ST': 'Airbus Beluga', 'A337': 'Airbus BelugaXL', 'A124': 'Antonov An-124 Ruslan', 'A225': 'Antonov An-225 Mriya',
             'AN22': 'Antonov An-22', 'AN12': 'Antonov An-12', 'IL76': 'Ilyushin Il-76', 'BLCF': 'Boeing 747 Dreamlifter',
             'SGUP': 'Aero Spacelines Super Guppy', 'B74S': 'Boeing 747SP', 'DC10': 'McDonnell Douglas DC-10',
             'IL62': 'Ilyushin Il-62', 'T154': 'Tupolev Tu-154', 'T204': 'Tupolev Tu-204'}
SPOT_HIGH_FT = 55_000           # higher than airliners and business jets go (U-2, Global Hawk, balloons)
SPOT_MIL_ORDER = ('mil-fighter', 'mil-tanker', 'mil-transport', 'mil-surveillance', 'mil-tiltrotor', 'mil-helicopter')
# 0.14.2 (Rob 3 Dec 11:37, ticked "Exciting ones only"): about 30 of 40 military planes up were RAF trainers (Tutor, Prefect,
# Juno helicopters), so green rings covered England. Spotlight now keeps fast jets, tankers, transports, spy and patrol
# planes, tiltrotors and the big helicopters below; trainers and other military stay under the Military button.
SPOT_BIG_HELIS = {'H47', 'EH10', 'H64', 'PUMA', 'AS32', 'H60', 'S70', 'NH90', 'LYNX', 'MI8', 'MI17', 'H53', 'S61', 'CH53', 'A129'}
SPOT_AREA = (49.8, -8.7, 61.0, 2.1)   # south, west, north, east: the UK and its seas, for the "Up right now" list
SPOT_MAX = 40                   # rows in the list (the counts are always the full ones)
SPOT_LIST = {'at': None, 'list': [], 'counts': {}}


def _type_name(a) -> str:
    t = (a.get('type') or '').upper()
    return TYPE_NAMES.get(t) or (a.get('desc') or '').title()


def spot_of(a) -> tuple:
    """0.14.0: (group, why in a few words, order within the group) or ('', '', 0). Cheap: no network, at most one
    cached database look-up (plane_kind, which the map answer makes anyway)."""
    t, call, sq = (a.get('type') or '').upper(), (a.get('flight') or '').upper(), a.get('squawk') or ''
    if sq in EMERGENCY:
        return 'emergency', 'Squawking ' + sq + ': ' + {'7700': 'general emergency', '7600': 'radio failure',
                                                         '7500': 'unlawful interference'}[sq], 0
    kind = plane_kind(a)[0]
    if kind in SPOT_SERVICE_WORDS:
        return 'emergency', SPOT_SERVICE_WORDS[kind], 1
    if sq in SPOT_SERVICE_SQUAWKS and not kind.startswith('ground'):
        return 'emergency', SPOT_SERVICE_SQUAWKS[sq] + ' (squawking ' + sq + ')', 1
    op = (a.get('operator') or '').lower()
    if op and not kind.startswith('ground'):
        for word, words in SPOT_OPERATORS:
            if word in op:
                return 'emergency', words + ' (' + a['operator'][:30] + ')', 2
    if sq == '7003' or (a.get('military') and len(call) <= 5 and call[:3] == 'RED' and call[3:].isdigit()):
        return 'historic', 'Red Arrows', 0
    if t in SPOT_HISTORIC:
        return 'historic', SPOT_HISTORIC[t], 1
    if sq == '7004':
        return 'historic', 'Display or aerobatic flying (squawking 7004)', 2
    year = a.get('year') or ''
    if len(year) == 4 and year.isdigit() and 1900 <= int(year) <= SPOT_OLD_YEAR and not kind.startswith('ground'):
        name = _type_name(a)
        return 'historic', ('Vintage ' + name if name else 'Vintage aircraft')[:44] + ', built ' + year, 3
    if t in SPOT_RARE:
        return 'rare', SPOT_RARE[t], 0
    if kind == 'balloon':
        return 'rare', 'Balloon or airship', 1
    if a.get('category') == 'B7':
        return 'rare', 'Space vehicle', 1
    if kind == 'tiltrotor':                 # 0.14.2 (Rob 11:37): gyroplanes are common enough in the UK - not rare
        return 'rare', KIND_WORDS[kind], 2
    alt = a.get('alt')
    if not a.get('ground') and isinstance(alt, int) and SPOT_HIGH_FT <= alt <= 90_000:
        return 'rare', f'Flying very high ({alt:,} ft)', 2
    if kind in SPOT_MIL_ORDER and (kind != 'mil-helicopter' or t in SPOT_BIG_HELIS):
        k = kind
        name = _type_name(a)
        return 'military', (KIND_WORDS[k] + (' · ' + name if name else ''))[:60], 1 + SPOT_MIL_ORDER.index(k)
    return '', '', 0


def spot_mark(a) -> None:
    group, why, rank = spot_of(a)
    if group:
        a['spot'], a['spotWhy'], a['spotRank'] = group, why[:60], rank


def spotlight(aircraft, fetched: float, now: float) -> tuple:
    """0.14.0: the "Up right now" list - the interesting planes over the UK and its seas - and the count in each group.
    Made once per round of reports (a few hundred planes) and shared by every answer until the next round."""
    if SPOT_LIST['at'] == fetched:
        return SPOT_LIST['list'], SPOT_LIST['counts']
    s, w, n, e = SPOT_AREA
    rows, counts = [], {g: 0 for g in SPOT_ORDER}
    for a in aircraft:
        if not a.get('spot') or a.get('private') or now - a['reported'] > a.get('keep', DROP_AFTER):
            continue
        if not (s <= a['lat'] <= n and w <= a['lon'] <= e):
            continue
        counts[a['spot']] += 1
        item = {'id': 'air:' + a['hex'], 'label': label_for(a)[:80], 'spot': a['spot'], 'why': a['spotWhy'],
                'lat': round(a['lat'], 5), 'lon': round(a['lon'], 5)}
        if a.get('ground'):
            item['altFt'] = 0
        elif a.get('alt') is not None and 0 <= a['alt'] <= 90_000:
            item['altFt'] = int(round(a['alt'] / 100.0) * 100)
        rows.append((SPOT_ORDER.index(a['spot']), a.get('spotRank', 9), item['label'], item))
    rows.sort(key=lambda r: r[:3])
    SPOT_LIST.update(at=fetched, list=[r[3] for r in rows[:SPOT_MAX]], counts=counts)
    return SPOT_LIST['list'], counts


# 0.6.5 (owner 11 Nov 00:42: "Aircraft A20N"): names for the commonest type codes, when the plane sends none
TYPE_NAMES = {'V22': 'Bell Boeing V-22 Osprey', 'C5M': 'Lockheed C-5M Super Galaxy', 'C5': 'Lockheed C-5 Galaxy',   # 0.11.0
              'A318': 'Airbus A318', 'A319': 'Airbus A319', 'A320': 'Airbus A320', 'A321': 'Airbus A321', 'A19N': 'Airbus A319neo',
              'A20N': 'Airbus A320neo', 'A21N': 'Airbus A321neo', 'BCS1': 'Airbus A220-100', 'BCS3': 'Airbus A220-300',
              'A332': 'Airbus A330-200', 'A333': 'Airbus A330-300', 'A339': 'Airbus A330-900neo', 'A359': 'Airbus A350-900',
              'A35K': 'Airbus A350-1000', 'A388': 'Airbus A380', 'B737': 'Boeing 737-700', 'B738': 'Boeing 737-800',
              'B739': 'Boeing 737-900', 'B38M': 'Boeing 737 MAX 8', 'B39M': 'Boeing 737 MAX 9', 'B752': 'Boeing 757-200',
              'B763': 'Boeing 767-300', 'B772': 'Boeing 777-200', 'B77W': 'Boeing 777-300ER', 'B788': 'Boeing 787-8',
              'B789': 'Boeing 787-9', 'B78X': 'Boeing 787-10', 'B744': 'Boeing 747-400', 'B748': 'Boeing 747-8',
              'E190': 'Embraer E190', 'E195': 'Embraer E195', 'E75L': 'Embraer E175', 'E290': 'Embraer E190-E2',
              'E295': 'Embraer E195-E2', 'DH8D': 'De Havilland Dash 8-400', 'AT76': 'ATR 72-600', 'AT75': 'ATR 72-500',
              'AT45': 'ATR 42-500', 'SF34': 'Saab 340', 'CRJ9': 'Bombardier CRJ900', 'C172': 'Cessna 172', 'PA28': 'Piper PA-28',
              'EC35': 'Airbus H135', 'EC45': 'Airbus H145', 'A139': 'Leonardo AW139', 'A169': 'Leonardo AW169',
              'A189': 'Leonardo AW189', 'S92': 'Sikorsky S-92', 'EUFI': 'Eurofighter Typhoon', 'A400': 'Airbus A400M Atlas',
              'C17': 'Boeing C-17 Globemaster III', 'C30J': 'Lockheed C-130J Hercules', 'H47': 'Boeing CH-47 Chinook',
              'P8': 'Boeing P-8 Poseidon', 'E3TF': 'Boeing E-3 Sentry', 'K35R': 'Boeing KC-135 Stratotanker',
              # 0.8.1 (owner's count 11 Nov 15:45: these showed as bare codes)
              'C150': 'Cessna 150', 'C152': 'Cessna 152', 'C182': 'Cessna 182', 'P28A': 'Piper PA-28 Cherokee',
              'P28R': 'Piper PA-28R Arrow', 'P28B': 'Piper PA-28 Cherokee', 'PA38': 'Piper PA-38 Tomahawk',
              'G115': 'Grob Tutor', 'G12T': 'Grob G120TP Prefect', 'TEX2': 'Beechcraft Texan T1', 'GLEX': 'Bombardier Global',
              'B350': 'Beechcraft King Air 350', 'BE20': 'Beechcraft King Air 200', 'FA20': 'Dassault Falcon 20',
              'L159': 'Aero L-159', 'H64': 'Boeing AH-64 Apache', 'R22': 'Robinson R22', 'R44': 'Robinson R44',
              'DA42': 'Diamond DA42', 'DA40': 'Diamond DA40', 'CL60': 'Bombardier Challenger', 'B77L': 'Boeing 777-200LR/F',
              'S22T': 'Cirrus SR22T', 'SR22': 'Cirrus SR22', 'C42': 'Ikarus C42', 'DHC6': 'De Havilland Canada Twin Otter',
              'LYNX': 'Leonardo Wildcat', 'A109': 'Leonardo AW109', 'PC12': 'Pilatus PC-12', 'HAWK': 'BAE Hawk',
              'F35': 'Lockheed Martin F-35 Lightning', 'A320': 'Airbus A320', 'B733': 'Boeing 737-300', 'B734': 'Boeing 737-400',
              'B736': 'Boeing 737-600', 'B773': 'Boeing 777-300', 'AT72': 'ATR 72', 'AT43': 'ATR 42-300'}

# 0.8.1 (owner 11 Nov 15:43: "I would like to add plane pictures ... static ones"): TPA's own picture of a plane type
# (made by the owner with one fixed prompt, neutral colours, no logos), for the type codes each one honestly shows.
# Other planes get none for now (kind pictures come next) - never a picture of the wrong type.
PHOTOS = {'a320': ('Airbus A320 family', ('A318', 'A319', 'A320', 'A321', 'A19N', 'A20N', 'A21N')),
          'b737': ('Boeing 737', ('B733', 'B734', 'B735', 'B736', 'B737', 'B738', 'B739', 'B37M', 'B38M', 'B39M', 'B3XM')),
          'b787': ('Boeing 787 Dreamliner', ('B788', 'B789', 'B78X')),
          'b777': ('Boeing 777', ('B772', 'B773', 'B77L', 'B77W', 'B778', 'B779')),
          'a220': ('Airbus A220', ('BCS1', 'BCS3')),
          'atr72': ('ATR 42 / 72', ('AT43', 'AT44', 'AT45', 'AT46', 'AT72', 'AT73', 'AT75', 'AT76')),
          'tutor': ('Grob Tutor', ('G115',)),
          'prefect': ('Grob G120TP Prefect', ('G12T',)),
          'cessna': ('Cessna high-wing light aircraft', ('C150', 'C152', 'C170', 'C172', 'C182', 'C72R')),
          'piper': ('Piper PA-28', ('P28A', 'P28B', 'P28R', 'P28T')),
          'typhoon': ('Eurofighter Typhoon', ('EUFI',)),
          # 0.11.1 (Rob 19 Nov 14:57): his pictures of five military types
          'chinook': ('Boeing CH-47 Chinook', ('H47',)), 'a400m': ('Airbus A400M Atlas', ('A400',)),
          'c17': ('Boeing C-17 Globemaster III', ('C17',)), 'c5m': ('Lockheed C-5M Super Galaxy', ('C5M', 'C5')),
          'falcon900': ('Dassault Falcon 900', ('F900',)),
          'kingair': ('Beechcraft King Air', ('BE20', 'BE30', 'B350', 'BE9L', 'BE9T')),
          # 0.8.2: the owner's third batch (11 Nov 17:05)
          'a330': ('Airbus A330', ('A332', 'A333', 'A338', 'A339')),
          'a350': ('Airbus A350', ('A359', 'A35K')),
          'embraer': ('Embraer E-Jet', ('E170', 'E75L', 'E75S', 'E190', 'E195', 'E290', 'E295')),
          'robinson': ('Robinson helicopter', ('R22', 'R44', 'R66')),
          'trainer': ('BAE Hawk', ('HAWK',)),
          # 0.8.3: the owner's fourth batch (11 Nov 18:13)
          'a380': ('Airbus A380', ('A388',)),
          'b747': ('Boeing 747', ('B741', 'B742', 'B743', 'B744', 'B748', 'B74S', 'B74F')),
          'b767': ('Boeing 767', ('B762', 'B763', 'B764')),
          'apache': ('Boeing AH-64 Apache', ('H64',)),
          'wildcat': ('Leonardo Wildcat', ('LYNX', 'WCAT')),   # 0.17.2: WCAT too
          'twinotter': ('De Havilland Canada Twin Otter', ('DHC6',)),
          'global': ('Bombardier Global', ('GLEX', 'GL5T', 'GL7T')),
          'falcon': ('Dassault Falcon 20', ('FA20',)),
          'texan': ('Beechcraft Texan T1', ('TEX2',)),
          'l159': ('Aero L-159', ('L159',)),
          # 0.14.4 (Rob 3 Dec 11:58, "TPA Aircraft Next 10", from the 11:30 tidy-up: "some planes arent recognised, like
          # military tankers, so there's no pic"). The Voyager picture is for military A330s only (see voyager_photo).
          'h135': ('Airbus H135', ('EC35',)), 'aw139': ('Leonardo AW139', ('A139',)),
          'merlin': ('AgustaWestland AW101 Merlin', ('EH10',)), 'kc135': ('Boeing KC-135 Stratotanker', ('K35R', 'K35E')),
          'p8': ('Boeing P-8 Poseidon', ('P8',)), 'phenom': ('Embraer Phenom 100', ('E50P',)),
          'c130': ('Lockheed C-130 Hercules', ('C30J', 'C130')), 'f35': ('Lockheed Martin F-35 Lightning II', ('F35', 'F35A', 'F35B', 'F35C')),
          'viking': ('Grob G103 Viking glider', ('G103',)),
          'voyager': ('Airbus A330 MRTT Voyager', ()),
          # 0.16.1 (Rob 5 Dec 11:25-11:59, "TPA Aircraft ... REBUILT": the most common types without their own picture in a
          # live sample - helicopters first, as police, air ambulance and coastguard aircraft show in Spotlight - plus the
          # Battle of Britain Memorial Flight, the Hunter, RC-135, Beluga XL and A340. Citation Excel and Lancaster remade
          # (12:13): the Excel's tailplane part-way up the fin, the Lancaster with its rear turret)
          'h145': ('Airbus H145', ('EC45',)), 's92': ('Sikorsky S-92', ('S92',)),
          'aw169': ('Leonardo AW169', ('A169',)), 'aw189': ('Leonardo AW189', ('A189',)),
          'challenger': ('Bombardier Challenger 600 series', ('CL60',)),
          'learjet45': ('Learjet 45 family', ('LJ40', 'LJ45', 'LJ70', 'LJ75')),
          'gulfstream': ('Gulfstream G550 / G650 family', ('GLF5', 'GLF6', 'GA6C', 'GA7C', 'GA8C')),
          'phenom300': ('Embraer Phenom 300', ('E55P',)), 'pc12': ('Pilatus PC-12', ('PC12',)),
          'da40': ('Diamond DA40', ('DA40',)), 'da42': ('Diamond DA42 Twin Star', ('DA42',)),
          'a340': ('Airbus A340', ('A342', 'A343', 'A345', 'A346')), 'belugaxl': ('Airbus Beluga XL', ('A337',)),
          'rc135': ('Boeing RC-135 Rivet Joint (RAF Airseeker)', ('R135', 'RC35', 'W135')), 'hunter': ('Hawker Hunter', ('HUNT',)),
          'spitfire': ('Supermarine Spitfire', ('SPIT',)), 'hurricane': ('Hawker Hurricane', ('HURI',)),
          'dakota': ('Douglas Dakota (C-47)', ('DC3', 'C47')), 'chipmunk': ('De Havilland Chipmunk', ('DHC1',)),
          'lancaster': ('Avro Lancaster', ('LANC',)), 'citationxls': ('Cessna Citation Excel / XLS', ('C56X',)),
          # 0.17.2 (Rob 19 Dec 2026 00:58, made with ChatGPT from Claude's brief, the types seen most without a picture and the rare ones)
          'b757': ('Boeing 757', ('B752', 'B753')),
          'aw109': ('Leonardo AW109', ('A109',)),
          'h175': ('Airbus H175', ('EC75',)),
          'erj145': ('Embraer ERJ-135 / 145', ('E145', 'E135')),
          'a300f': ('Airbus A300', ('A306', 'A30B')),
          'crj': ('Bombardier CRJ', ('CRJ1', 'CRJ2', 'CRJ7', 'CRJ9', 'CRJX')),
          'q400': ('De Havilland Dash 8 Q400', ('DH8D',)),
          'saab340': ('Saab 340', ('SF34',)),
          's76': ('Sikorsky S-76', ('S76',)),
          'h160': ('Airbus H160', ('H160',)),
          'dauphin': ('Airbus Dauphin', ('AS65', 'EC55')),
          'wedgetail': ('Boeing E-7 Wedgetail', ('E737',)),
          'osprey': ('Bell Boeing V-22 Osprey', ('V22',)),
          'cn235': ('CASA CN-235', ('CN35',)),
          'c295': ('Airbus C295', ('C295',)),
          'nh90': ('NH Industries NH90', ('NH90',)),
          'gazelle': ('Westland Gazelle', ('GAZL',)),
          'puma': ('Westland Puma', ('PUMA', 'AS32')),
          'blackhawk': ('Sikorsky UH-60 Black Hawk', ('H60',)),
          'an124': ('Antonov An-124 Ruslan', ('A124',)),
          'an26': ('Antonov An-26', ('AN26',)),
          'belugast': ('Airbus Beluga', ('A3ST',)),
          'pc21': ('Pilatus PC-21', ('PC21',)),
          'pc9': ('Pilatus PC-9 / PC-7', ('PC9', 'PC7')),
          'tigermoth': ('De Havilland Tiger Moth', ('DH82',)),
          'harvard': ('North American Harvard', ('T6',))}
VOYAGER_CODES = {'A332', 'A333', 'A330', 'MRTT'}   # 0.14.4: an A330 that is a military tanker (kind mil-tanker)
PHOTO_BY_CODE = {code: key for key, (_name, codes) in PHOTOS.items() for code in codes}

# 0.8.1 (owner 11 Nov 16:16: "for the first couple of weeks a daily scan should be done, that way we can capture what aircraft
# will be seen more and have them better represented graphically"): every plane seen is counted once a day by its type code
# (from what the engine already downloads - no extra requests). Kept 21 days in DATA_DIR/type-counts.json; /types shows it.
TYPE_DAYS = 21
TYPES = {'today': '', 'seen': {}, 'past': {}, 'savedAt': 0.0}   # seen: code -> set of hex (today); past: day -> {code: count}


def types_file():
    return os.path.join(DATA_DIR, 'type-counts.json') if DATA_DIR else ''


def types_load() -> None:
    try:
        with open(types_file()) as f:
            saved = json.load(f)
        TYPES['past'] = {d: {c: int(n) for c, n in v.items()} for d, v in saved.get('past', {}).items()}
        if saved.get('today') == time.strftime('%Y-%m-%d', time.gmtime()):
            TYPES['today'] = saved['today']
            TYPES['seen'] = {c: set(v) for c, v in saved.get('seen', {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def types_save() -> None:
    path = types_file()
    if not path:
        return
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump({'today': TYPES['today'], 'seen': {c: sorted(v) for c, v in TYPES['seen'].items()}, 'past': TYPES['past']}, f)
        os.replace(tmp, path)
    except OSError:
        pass


TYPES_LOCK = threading.Lock()


def count_types(aircraft) -> None:
    """Its own lock, so looking up types never holds up the map."""
    with TYPES_LOCK:
        _count_types(aircraft)


def _count_types(aircraft) -> None:
    day = time.strftime('%Y-%m-%d', time.gmtime())
    if TYPES['today'] != day:
        if TYPES['today'] and TYPES['seen']:
            TYPES['past'][TYPES['today']] = {c: len(v) for c, v in TYPES['seen'].items()}
        for old in sorted(TYPES['past'])[:-TYPE_DAYS]:
            TYPES['past'].pop(old, None)
        TYPES.update(today=day, seen={})
    known = set().union(*TYPES['seen'].values()) if TYPES['seen'] else set()
    for a in aircraft:
        if a['hex'] in known:
            continue
        code = (a.get('type') or '').upper()
        if not code:
            row = lookup('SELECT type FROM aircraft WHERE hex=?', (a['hex'],)) if STANDING['path'] else None
            code = (row[0] or '').upper() if row else ''
        TYPES['seen'].setdefault(code or '?', set()).add(a['hex'])
        known.add(a['hex'])
    if time.time() - TYPES['savedAt'] > 300:
        TYPES['savedAt'] = time.time()
        types_save()


def types_report(days: int) -> dict:
    """Call with TYPES_LOCK held."""
    days = max(1, min(TYPE_DAYS, days))
    per_day = dict(TYPES['past'])
    if TYPES['today']:
        per_day[TYPES['today']] = {c: len(v) for c, v in TYPES['seen'].items()}
    chosen = sorted(per_day)[-days:]
    totals = {}
    for d in chosen:
        for c, n in per_day[d].items():
            totals[c] = totals.get(c, 0) + n
    order = sorted(totals, key=lambda c: -totals[c])
    return {'days': chosen, 'planesPerDay': {d: sum(per_day[d].values()) for d in chosen},
            'types': [{'code': c, 'count': totals[c], 'name': TYPE_NAMES.get(c, ''), 'picture': PHOTO_BY_CODE.get(c, '')}
                      for c in order[:150]]}


# ADS-B "emitter category" (what kind of aircraft the plane says it is)
CATEGORY = {'A1': 'light aircraft', 'A2': 'small aircraft', 'A3': 'large aircraft', 'A4': 'large aircraft, strong wake',
            'A5': 'heavy aircraft', 'A6': 'high performance', 'A7': 'helicopter', 'B1': 'glider', 'B2': 'balloon',
            'B3': 'parachutists', 'B4': 'microlight', 'B6': 'drone', 'B7': 'space vehicle', 'C1': 'emergency vehicle',
            'C2': 'airport vehicle', 'C3': 'obstacle'}
NEAR_AIRPORT_NM = 12
SOURCES = {'adsb_icao': "The plane's own GPS (ADS-B)", 'adsb_icao_nt': "The plane's own GPS (ADS-B)", 'adsb_other': "The plane's own GPS (ADS-B)",
           'mlat': 'Worked out by ground stations (MLAT)', 'tisb_icao': 'Passed on by air traffic radar (TIS-B)', 'tisb_other': 'Passed on by air traffic radar (TIS-B)',
           'tisb_trackfile': 'Passed on by air traffic radar (TIS-B)', 'adsr_icao': 'Relayed (ADS-R)', 'adsr_other': 'Relayed (ADS-R)',
           'adsc': 'By satellite (ADS-C)', 'mode_s': 'No position from the plane itself', 'other': ''}


def short_airport(icao: str) -> str:
    return re.sub(r' \([A-Z0-9]{3}\)$', '', airport_name(icao))


def airport_spot(icao: str):
    row = lookup('SELECT lat, lon FROM airport WHERE icao=?', (icao,))
    return row if row and row[0] is not None and row[1] is not None else None


# 0.14.1 (Rob 3 Dec 11:26, Typhoon WTN10 low over Morecambe Bay boxed "Coming in to land at Barrow-in-Furness Barrow Walney
# Island": "Typhoons dont land at normal airports"). Any plane under 4,000 ft and coming down within 12 nm of an airport was
# taken to be landing there - in words (doing_words) AND on the map (plan_landing eased it to a stop on that runway). A
# military fast jet (Typhoon, F-35, Hawk...) low down is usually flying low or testing, and lands only at a military
# airfield or a maker's own one. For fast jets, only those count: names saying so in the standing data ("RAF Coningsby",
# "RNAS Yeovilton", "... Air Base") and BAE Warton, home of the WTN test Typhoons.
JET_FIELD_WORDS = re.compile(r'\b(RAF|RNAS|RAAF|RCAF|AFB|AB|NAS|MoD|MOD|Air ?Base|Airbase|Air Force|Naval Air|Military|Base A[ée]rienne|'
                             r'Fliegerhorst|Vliegbasis|Flyvestation|Base A[ée]rea)\b')
JET_FIELDS = {'EGNO'}           # BAE Warton


def fast_jet(a) -> bool:
    return plane_kind(a)[0] == 'mil-fighter'


def jet_field(icao: str, name: str) -> bool:
    return icao in JET_FIELDS or bool(JET_FIELD_WORDS.search(name or ''))


def nearest_airport(lat, lon, within_nm, prefer=(), jets=False):
    """(icao) of a passenger airport within reach: one of `prefer` (the flight's own airports) first, else the nearest.
    jets=True (0.14.1): only airfields where military fast jets land."""
    for icao in prefer:
        spot = airport_spot(icao)
        if spot and nm_between(lat, lon, spot[0], spot[1]) <= within_nm * 2 and \
                (not jets or jet_field(icao, (lookup('SELECT name FROM airport WHERE icao=?', (icao,)) or ('',))[0])):
            return icao
    k = math.cos(math.radians(lat)) ** 2
    rows = lookup_all("SELECT icao, lat, lon, name FROM airport WHERE iata != '' AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
                      "ORDER BY (lat - ?) * (lat - ?) + (lon - ?) * (lon - ?) * ? LIMIT 8",
                      (lat - 0.5, lat + 0.5, lon - 0.8, lon + 0.8, lat, lat, lon, lon, k))
    for row in rows:
        if jets and not jet_field(row[0], row[3]):
            continue
        if row[1] is not None and nm_between(lat, lon, row[1], row[2]) <= within_nm:
            return row[0]
        return None
    return None


def on_approach(a) -> bool:
    """0.14.3: the plane itself says its autopilot is flying an approach (ADS-B nav_modes)."""
    return 'approach' in (a.get('navModes') or [])


def told_airport(a, ends):
    """0.14.3: the airport at this end of the plane's own route, when the plane is within reach of it; else None."""
    for icao in ends:
        spot = airport_spot(icao)
        if spot and nm_between(a['lat'], a['lon'], spot[0], spot[1]) <= NEAR_AIRPORT_NM * 2:
            return icao
    return None


def route_end(a):
    """0.14.3: (lat, lon) of where the plane's own route ends, when it is plausibly flying that route; else None.
    Looked up only for the few planes low down and coming down (see plan_landing)."""
    call = (a.get('flight') or '').strip()
    row = lookup('SELECT airports FROM route WHERE callsign=?', (call,)) if call else None
    if not row or not row[0] or row[0] == 'UNKNOWN':
        return None
    stops = [x for x in row[0].split('-') if re.fullmatch(r'[A-Z0-9]{3,4}', x)][:5]
    if len(stops) < 2 or not route_plausible(a['lat'], a['lon'], stops):
        return None
    return airport_spot(stops[-1])


def doing_words(a, stops) -> str:
    """0.6.0: what the plane is doing, in words: cruising, climbing, coming in to land at ..., on the ground at ..."""
    alt, climb = a['alt'], a.get('climb')
    if a['ground']:
        here = nearest_airport(a['lat'], a['lon'], 3)
        return f'On the ground at {short_airport(here)}' if here else 'On the ground'
    if alt is None:
        return ''
    up, down = climb is not None and climb >= 300, climb is not None and climb <= -300
    if alt < APPROACH_FEET and (up or down):
        # 0.14.3 (Rob 3 Dec 11:48, Apache UGLY50 low over Salisbury Plain boxed "Coming in to land at Upavon Aerodrome":
        # "Unless it has told us it is coming in to land it's best we avoid saying it is"; 11:50 chose: the flight's own
        # route, or its autopilot in approach mode). Taking off / landing is only said for the airport the plane has told
        # us about: the start or end of its own route (when it is near it), or, for landing, the nearest suitable airfield
        # while its autopilot reports approach mode. Never just "the nearest airport".
        if up:
            here = told_airport(a, stops[:1])
        else:
            here = told_airport(a, stops[-1:]) or (nearest_airport(a['lat'], a['lon'], NEAR_AIRPORT_NM, jets=fast_jet(a))
                                                   if on_approach(a) else None)
        if here:
            return f'Just taken off from {short_airport(here)}' if up else f'Coming in to land at {short_airport(here)}'
    if alt < LOW_FEET:
        return f'Flying low, below {LOW_FEET:,} ft'
    if up:
        return f'Climbing through {alt:,} ft'
    if down:
        return f'Descending through {alt:,} ft'
    return f'Cruising at {alt:,} ft' if alt >= 20000 else f'Flying level at {alt:,} ft'


def _miles(nm: float) -> str:
    m = nm * 1.15078
    if m < 5:
        return 'under 5'
    return f'{int(round(m / (10 if m >= 100 else 5)) * (10 if m >= 100 else 5)):,}'


def progress_words(a, stops) -> str:
    """0.6.0: "About halfway: 210 miles flown, 190 to go" (straight-line miles from and to the two airports)."""
    start, end = airport_spot(stops[0]), airport_spot(stops[-1])
    if not start or not end:
        return ''
    flown, left = nm_between(start[0], start[1], a['lat'], a['lon']), nm_between(a['lat'], a['lon'], end[0], end[1])
    if flown + left <= 0:
        return ''
    f = flown / (flown + left)
    for limit, words in ((0.1, 'Just set off'), (0.3, 'About a quarter of the way'), (0.43, 'About a third of the way'),
                         (0.57, 'About halfway'), (0.7, 'About two-thirds of the way'), (0.9, 'About three-quarters of the way'),
                         (2, 'Nearly there')):
        if f < limit:
            break
    return f'{words}: {_miles(flown)} miles flown, {_miles(left)} to go'


LOW_FEET = 1000
APPROACH_FEET = 4000


def near_ground(a) -> bool:
    return a['ground'] or (a['alt'] is not None and a['alt'] < LOW_FEET)


def airports_near_home() -> list:
    """Airports with passenger codes in and around the British Isles (from the standing data), kept in memory."""
    if STANDING.get('nearFor') != STANDING['path']:
        rows = []
        if STANDING['path']:
            try:
                db = sqlite3.connect(f"file:{STANDING['path']}?mode=ro", uri=True, timeout=2)
                rows = db.execute("SELECT lat, lon, icao, name FROM airport WHERE iata != '' AND lat BETWEEN 48 AND 62 AND lon BETWEEN -12 AND 4").fetchall()
                db.close()
            except sqlite3.Error:
                rows = []
        rows = [r for r in rows if r[0] is not None and r[1] is not None]
        STANDING.update(near=[(r[0], r[1]) for r in rows], nearJets=[(r[0], r[1]) for r in rows if jet_field(r[2], r[3])],
                        nearFor=STANDING['path'])
    return STANDING.get('near') or []


def airfields_for(a) -> list:
    """0.14.1: where this plane might land - only military airfields (and BAE Warton) for a military fast jet."""
    near = airports_near_home()
    return (STANDING.get('nearJets') or []) if fast_jet(a) else near


def plan_landing(a) -> None:
    """0.5.5 (owner 4 Nov 23:51, EZY29QN at Manchester: "seemed to land but not slow down, then vanished for a couple of
    seconds and returned" - its last report was low on the approach, then nothing for two minutes). A plane low down,
    coming down and heading for an airport is carried on at its speed to the airport and eased to a stop just past
    the middle of the airfield, as a landing plane does, instead of flying on through it. It is kept there (fading)
    until it is heard again, for up to 5 minutes."""
    if 'landing' in a:
        return
    a['landing'] = None
    # 0.5.6 (owner 23:59, DHK457 into East Midlands: last heard at "2,200 ft" about 3 miles out, then "stayed at 160mph until
    # the end of the runway"): the height planes send is set for standard air pressure, so on a low-pressure night a plane
    # on its final approach can read well over 1,000 ft. Any plane under APPROACH_FEET coming down towards an airport counts.
    climb = a.get('climb')
    # 0.5.7 (owner 5 Nov 00:05, RYR2CF at Liverpool: "exact to the runway, ran to end at 131mph then appeared again mid
    # runway"): last heard just as it touched down - levelling off (not "coming down" any more), and already over the
    # airfield. Very low and not climbing counts as landing too, and an airfield just behind still counts.
    coming_down = climb is not None and climb <= -300
    touching = a['alt'] is not None and a['alt'] < LOW_FEET and (climb is None or climb <= 0)
    if a['ground'] or a['alt'] is None or a['alt'] >= APPROACH_FEET or not (coming_down or touching) \
            or a['heading'] is None or not a.get('speed') or a['speed'] < 30:
        return
    # 0.14.3 (Rob 3 Dec 11:48: "Unless it has told us it is coming in to land it's best we avoid saying it is"): the map
    # eases a plane to a stop only at an airport it has told us about - the end of its own route, or (autopilot in approach
    # mode) the airfields it could use. A helicopter or a jet flying low past an airfield carries on.
    fields = []
    end = route_end(a)
    if end:
        fields.append(end)
    if on_approach(a):
        fields += airfields_for(a)
    if not fields:
        return
    h = math.radians(a['heading'])
    best = None
    for lat, lon in fields:
        if abs(lat - a['lat']) > 0.25 or abs(lon - a['lon']) > 0.4:
            continue
        north = (lat - a['lat']) * 111195
        east = (lon - a['lon']) * 111195 * math.cos(math.radians(a['lat']))
        along = east * math.sin(h) + north * math.cos(h)
        across = abs(east * math.cos(h) - north * math.sin(h))
        reach = 22000 if coming_down else 3000     # levelling off: only right over the airfield
        if -2500 < along < reach and across < max(1500, along * 0.25) and (best is None or abs(along) < abs(best)):
            best = along
    if best is None:
        return
    # the roll ends a little past the middle of the airfield - or, already past it, after braking (about 1.5 m/s each second)
    length = max(best + 600, a['speed'] ** 2 / 3.0)
    R = 6371000
    end = [round(a['lon'] + length * math.sin(h) / (R * math.cos(math.radians(a['lat']))) * 180 / math.pi, 6),
           round(a['lat'] + length * math.cos(h) / R * 180 / math.pi, 6)]
    hold = round(6 * length / (5 * a['speed']), 1)     # steady for two-thirds of it, then easing to a stop at the end
    a['landing'] = {'mode': 'path', 'points': [[a['lon'], a['lat']], end], 'arriveAt': iso(a['reported'] + hold),
                    'maxSeconds': hold, 'speedMps': a['speed'], 'slowToStop': True}
    a['keep'] = min(300, max(DROP_AFTER, hold + 60))


def label_for(a) -> str:
    # 0.5.8 (owner 5 Nov 00:32-00:38: the title said 34,550 ft while the box below said 26,550 ft - "do we need the
    # altitude in the title?"): the title is just who the plane is. Height, speed and the full aircraft name are in the
    # box, which stays up to date while it is open.
    name = a['flight'] or a['reg'] or a['hex'].upper()
    parts = [name]
    if a['reg'] and a['reg'] != name:
        parts.append(a['reg'])
    return ' · '.join(parts)


# 0.12.0 (Rob 24 Nov 2026 15:52: "if any report 7500, 7600, and 7700 a pop up box should appear in planes only view, with
# links to click and be taken to those flights"): every map answer lists the planes squawking an emergency code anywhere
# the engine holds (not only in the view asked about), so the page can say so and take you there.
ALERT_SQUAWKS = ('7500', '7600', '7700')
MAX_ALERTS = 20


def squawk_alerts(aircraft, now: float) -> list:
    out = []
    for a in aircraft:
        sq = a.get('squawk') or ''
        if sq in ALERT_SQUAWKS and now - a['reported'] <= a.get('keep', DROP_AFTER) and a.get('lat') is not None:
            item = {'id': 'air:' + a['hex'], 'label': label_for(a)[:80], 'squawk': sq,
                    'lat': round(a['lat'], 5), 'lon': round(a['lon'], 5), 'observedAt': iso(a['reported'])}
            if a.get('alt') is not None and 0 <= a['alt'] <= 60000:
                item['altFt'] = int(round(a['alt'] / 100.0) * 100)
            out.append(item)
    out.sort(key=lambda x: (ALERT_SQUAWKS.index(x['squawk']), x['id']))   # hijack first, then radio failure, then emergency
    return out[:MAX_ALERTS]


def snapshot(view, world=False, recent=False) -> dict:
    now = time.time()
    span = view[2] - view[0] if view is not None else None
    small = span is not None and span <= (WIDE_VIEW_SPAN if ALWAYS_ON else MAX_VIEW_SPAN)
    wide = span is not None and span > MAX_VIEW_SPAN
    mil_view = bool(world and ALWAYS_ON and span is not None and not small)   # 0.13.0: zoomed out past the UK, with the egg
    if small:                       # 0.7.0: a zoomed-out map shows no planes, so it does not count as watching
        note_demand(view)
    with LOCK:
        aircraft, fetched, circle, source = STATE['aircraft'], STATE['fetchedAt'], STATE['circle'], STATE['source']
        h, notice = health(now)
        alerts = squawk_alerts(aircraft, now)                               # 0.12.0: always the UK's
        spots, spot_counts = spotlight(aircraft, fetched, now)               # 0.14.0: always the UK's too
        if mil_view:
            MIL['wantedAt'] = now
            aircraft, fetched = list(MIL['aircraft']), MIL['fetchedAt']
        if world and small and ALWAYS_ON:         # 0.9.0: the Easter egg - planes beyond the UK, where the visitor looks
            place = world_circle(view)
            if place:
                place = world_covering(view, now) or place         # 0.9.1: inside a circle already fetched: use that
                WORLD['wanted'][place] = now
                why = world_allowed(now)
                if why and place not in WORLD['places']:
                    notice = notice or why
            extra = world_aircraft(now)
            # 0.13.1 (Rob 24 Nov 19:22, egg over America: "the planes vanish at some levels of zoom"): zoomed in with the
            # egg, the military aircraft already known stay in the answer while that area's all-planes look-round loads,
            # and the military list keeps being refreshed while looking beyond the UK's own circle (same pace and allowance
            # rules as the world view)
            if not circle_covers(circle, view):
                MIL['wantedAt'] = now
            extra = extra + [a for a in MIL['aircraft'] if a['hex'] not in {x['hex'] for x in extra}] if MIL['aircraft'] else extra
            if extra:
                merged = {a['hex']: a for a in aircraft}
                for a in extra:
                    if a['hex'] not in merged or a['reported'] > merged[a['hex']]['reported']:
                        merged[a['hex']] = a
                aircraft = list(merged.values())
                fetched = fetched or now
    received = fetched or now
    frame = {'component': COMPONENT, 'contractVersion': CONTRACT, 'health': h,
             'observedAt': iso(received), 'receivedAt': iso(received), 'expiresAt': iso(received + FRAME_TTL),
             'nextPollAfterMs': PAGE_POLL_MS if small else 10000, 'attribution': ATTRIBUTIONS[source or ORDER[0]], 'entities': []}
    frame['alerts'] = alerts                                                # 0.12.0
    frame['spotlight'] = {'counts': spot_counts, 'planes': spots}           # 0.14.0
    if mil_view:
        frame['notice'] = (f'Military aircraft worldwide ({len(aircraft)})' if fetched else 'Loading military aircraft worldwide…')
        if not fetched:
            return frame
    elif not small:
        frame['notice'] = 'Zoom in to see aircraft'
        return frame
    if notice:
        frame['notice'] = notice
    if not fetched:
        return frame
    s, w, n, e = view
    clat, clon = (s + n) / 2, (w + e) / 2
    inside = []
    for a in aircraft:
        age = now - a['reported']
        if age > a.get('keep', DROP_AFTER) or not (s <= a['lat'] <= n and w <= a['lon'] <= e):
            continue
        inside.append(((a['lat'] - clat) ** 2 + (a['lon'] - clon) ** 2, a, age))
    inside.sort(key=lambda t: t[0])
    if mil_view:                             # 0.13.0: all of them (thinned evenly only past MIL_MAX)
        chosen = inside if len(inside) <= MIL_MAX else [inside[int(i * len(inside) / MIL_MAX)] for i in range(MIL_MAX)]
    elif len(inside) > MAX_PER_VIEW:
        # 0.13.2 (Rob 24 Nov 20:28: "why are they still disappearing on certain zoom levels and not staying visible";
        # measured over America: 464-618 in view, a different 400 each answer, 11-14 military left out): a busy sky keeps
        # every military aircraft, then a FIXED share of the rest (by each plane's own address, so it is spread right
        # across the view). The same planes stay from answer to answer as they move, and zooming in only ever adds
        # planes. (0.7.1 took every so many by distance from the middle, which changed as the planes moved.)
        def keep_order(t):
            a = t[1]
            return (0 if a.get('military') or plane_kind(a)[0].startswith('mil') else 1, zlib.crc32(a['hex'].encode()))
        chosen = sorted(inside, key=keep_order)[:MAX_PER_VIEW]
    else:
        chosen = inside
    trails = {}
    if recent:                                # 0.17.0: copied once, under the lock
        with LOCK:
            trails = {a['hex']: list(TRAILS.get(a['hex'], ())) for _, a, _ in chosen}
    for _, a, age in chosen:
        entity = {'id': 'air:' + a['hex'], 'label': label_for(a)[:160],
                  'position': {'lon': a['lon'], 'lat': a['lat'], 'headingDeg': a['heading']},
                  'quality': 'stale' if age > STALE_AFTER else 'observed', 'observedAt': iso(a['reported'])}
        if recent:                            # 0.17.0: its reports just before this one (see RECENT_SECONDS)
            before = [p for p in trails.get(a['hex'], ()) if a['reported'] - RECENT_SECONDS <= p[0] < a['reported'] - 1]
            if before:
                entity['recent'] = [[int(p[0] * 1000), round(p[1], 5), round(p[2], 5),
                                     round(p[4], 1) if len(p) > 4 and isinstance(p[4], (int, float)) and p[4] >= 0 else None,
                                     round(p[5], 1) if len(p) > 5 and isinstance(p[5], (int, float)) else None]
                                    for p in before[-RECENT_MAX:]]
        kind = plane_kind(a)[0]
        if kind:
            entity['variant'] = kind          # 0.6.1: its own map icon
        # 0.8.5 (Rob 18 Nov 12:05-12:20, HQ 4.84.0): the map draws unusual types (Spitfire, Hunter, Typhoon...) as their own
        # top-down shape, and gives every plane a shadow that sits further away the higher it flies. Only what the plane
        # itself reports; no database look-up here, so the snapshot costs no more to make.
        if a.get('type'):
            entity['typeCode'] = a['type'].upper()[:4]
        if a['ground']:
            entity['altFt'] = 0
        elif a['alt'] is not None and 0 <= a['alt'] <= 60000:
            entity['altFt'] = int(round(a['alt'] / 100.0) * 100)
        if a.get('spot'):
            entity['spot'], entity['spotWhy'] = a['spot'], a['spotWhy']   # 0.14.0: Spotlight
        if a.get('private'):
            entity['private'] = True          # 0.6.2 (owner 22:32): not drawn on the public page; the owner's /full shows it
        # 0.2.0: speed + track let the map carry the aircraft forward smoothly between
        # reports (shown as "estimated"), for at most a minute after the real report.
        if a['heading'] is not None and a.get('speed') and a['speed'] >= 5:
            if a.get('landing'):
                entity['motion'] = a['landing']
            elif a['ground']:
                # 0.5.1 (owner 4 Nov 23:21, Newcastle: after landing it "reversed a bit up the runway"): a plane landing
                # brakes hard, so carrying it on at its last speed put it too far down the runway, then pulled it back.
                # On the runway (25 m/s or more): eased to a stop about where a braking plane stops. Taxiing: steady, easing
                # off only near the end. A plane that is really further on is caught up forwards; one behind is waited for.
                # 0.5.2 (owner 23:28: "it keeps stopping for a couple of seconds under 1000ft"): planes still in the air
                # are carried on at their speed as before - only the ground roll is eased.
                hold = max(6.0, min(25.0, round(0.3 * a['speed'], 1))) if a['speed'] >= 25 else 25.0
                entity['motion'] = {'mode': 'heading', 'speedMps': a['speed'], 'maxSeconds': hold, 'slowToStop': True}
            else:
                entity['motion'] = {'mode': 'heading', 'speedMps': a['speed'], 'maxSeconds': 60}
                turn = turn_rate(a)                   # 0.10.0: curve it round its turn (see TURN_SECONDS)
                if turn is not None:
                    entity['motion'].update(turnDegPerSec=turn, turnSeconds=TURN_SECONDS)
        frame['entities'].append(entity)
    if mil_view:
        pass                                     # 0.13.0: the notice says what this is
    elif not frame['entities'] and not circle_covers(circle, view) and not notice:
        frame['notice'] = 'Loading aircraft for this area…'
    elif len(inside) > MAX_PER_VIEW and not notice:
        frame['notice'] = f'Showing {MAX_PER_VIEW} of {len(inside)} planes · zoom in for all'
    return frame


def parse_bbox(query: str):
    q = parse_qs(query)
    try:
        w, s, e, n = (float(q[k][0]) for k in ('west', 'south', 'east', 'north'))
    except (KeyError, ValueError, IndexError):
        return None
    if not all(math.isfinite(x) for x in (s, w, n, e)) or not (-90 <= s < n <= 90 and -180 <= w < e <= 180):
        return None
    return s, w, n, e


class Handler(BaseHTTPRequestHandler):
    server_version = 'TPA-Air-Engine'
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
        if split.path == '/status':        # 0.7.0: a health check is not a visitor watching planes
            now = time.time()
            with LOCK:
                h, notice = health(now)
                main_src = SRC[ORDER[0]]
                sources = {NAMES[k]: {'inUse': k in ORDER, 'lastError': v['lastError'], 'slowLevel': v['slowLevel'],
                                      'pausedForSeconds': max(0, round(v['cooldownUntil'] - now)), 'allowanceUsedUp': v['quota'],
                                      'requestsThisRun': v['requests'], 'pollingEverySeconds': pace(k)} for k, v in SRC.items()}
                sources['FlyItalyADSB'].update(keyConfigured=bool(FLY_KEY), month=BUDGET['month'], usedThisMonth=BUDGET['used'],
                                               monthlyBudget=FLY_BUDGET, watchedShare=round(watched_share(now), 3),
                                               quietRefreshSeconds=0 if STEADY else IDLE_FRESH_SECONDS,   # 0.16.0
                                               steady=STEADY)                         # 0.17.0
                world_day_roll(now)
                world = {'usedToday': WORLD['usedToday'], 'dailyMax': WORLD_DAILY, 'placesKept': len(WORLD['places']),
                         'placesLookedAt': len(WORLD['wanted']), 'requestsThisRun': WORLD['requestsThisRun'],
                         'lastError': WORLD['lastError'], 'resting': world_allowed(now)}
                return self.reply(200, {'component': COMPONENT, 'engine': 'tpa-air-engine', 'engineVersion': ENGINE_VERSION,
                                        'contractVersion': CONTRACT, 'live': True, 'health': h, 'notice': notice,
                                        'source': NAMES.get(STATE['source'], ''), 'sources': sources,
                                        'keyConfigured': bool(KEY), 'lastError': main_src['lastError'],
                                        'lastSuccessAt': iso(STATE['fetchedAt']) if STATE['fetchedAt'] else None,
                                        'aircraftInLastDownload': len(STATE['aircraft']), 'lastDownloadKB': STATE['downloadBytes'] // 1024,
                                        'world': world, 'military': {'requestsThisRun': MIL['requests'], 'kept': len(MIL['aircraft']),
                                                                     'lastError': MIL['lastError']},
                                        'tracks': {'requestsThisRun': TRACK['requests'], 'today': TRACK['today'], 'served': TRACK['served'],
                                                   'lastError': TRACK['lastError'], 'paused': time.time() < TRACK['pausedUntil']},   # 0.15.0
                                        'adsblolRequestsThisRun': STATE['downloadsThisRun'], 'pollSeconds': POLL_SECONDS, 'alwaysOn': ALWAYS_ON,
                                        'slowLevel': main_src['slowLevel'], 'pollingEverySeconds': pace(ORDER[0]),
                                        'standingData': {'ready': bool(STANDING['path']), 'builtAt': iso(STANDING['builtAt']) if STANDING['builtAt'] else None,
                                                         'error': STANDING['error'], 'rows': STANDING['rows']}})
        if split.path == '/snapshot':
            q = parse_qs(split.query)
            return self.reply(200, snapshot(parse_bbox(split.query), (q.get('world') or [''])[0] == '1',
                                            (q.get('recent') or [''])[0] == '1'))      # 0.17.0: recent=1
        if split.path == '/types':               # 0.8.1: the daily count of plane types (look-only)
            try:
                days = int((parse_qs(split.query).get('days') or ['14'])[0])
            except ValueError:
                days = 14
            with TYPES_LOCK:
                report = types_report(days)
            return self.reply(200, report)
        if split.path == '/details':
            q = parse_qs(split.query)
            return self.reply(200, details((q.get('id') or [''])[0][:140], full=(q.get('full') or [''])[0] == '1'))
        return self.reply(404, {'error': 'not found'})

    def do_POST(self):  # noqa: N802
        self.reply(405, {'error': 'read only'})

    def log_message(self, fmt, *args):
        pass


def main() -> None:
    port = int(os.environ.get('TPA_AIR_ENGINE_PORT', '8783'))
    budget_load()
    types_load()
    threading.Thread(target=poller, daemon=True).start()
    if ALWAYS_ON:
        threading.Thread(target=world_poller, daemon=True).start()     # 0.9.0: the Easter egg's world planes
        threading.Thread(target=mil_poller, daemon=True).start()       # 0.13.0: the egg's worldwide military aircraft
    if DATA_DIR:
        threading.Thread(target=standing_keeper, daemon=True).start()
    with ThreadingHTTPServer(('127.0.0.1', port), Handler) as server:
        print('=' * 60, flush=True)
        print(f'TPA AIRCRAFT ENGINE {ENGINE_VERSION} on http://127.0.0.1:{port}/ (this PC only)', flush=True)
        print('Source: ' + (f'FlyItalyADSB (key set; {FLY_BUDGET:,} requests a month), ADSB.lol as backup.' if FLY_KEY
                            else 'ADSB.lol (no FlyItalyADSB key set).'), flush=True)
        print(f'Asks ADSB.lol at most every {POLL_SECONDS}s, only while someone is looking at the map'
              + (' (the whole UK in two circles).' if ALWAYS_ON else '.') + ' Slows down further if ADSB.lol asks.', flush=True)
        print('Keep this window open. Close it to stop aircraft only.', flush=True)
        print('=' * 60, flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
