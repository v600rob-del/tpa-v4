"""TPA road engine 0.6.0 - Traffic Scotland (Transport Scotland's Public Restricted API).

Rob 18 Dec 2026 ("i want the live cameras the same as london ... yes to anything else. Let's see how much we can show"),
chose, all inside the Road traffic layer: bridges, snow gates, road weather stations, Park and Ride sites, tonight's
gritting routes and Police Scotland travel warnings; Scottish traffic camera signs now, their pictures once the separate
Live Traffic Cameras licence is approved ("Picture coming soon" until then).

How it works
- One worker asks Traffic Scotland for each feed on its own gentle timetable (every 5 minutes at the most, a second
  apart), shared by every viewer. Nothing is asked when a visitor moves the map.
- The Client ID and Key come from the environment (road.env, typed in with sudo tpa-setup-scotland); never logged,
  never in an answer.
- Traffic Scotland's incidents and roadworks are NOT used: TomTom already shows them, and one crash would show twice.
- Terms (Public Restricted API): data owned by Transport Scotland, acknowledged with a link and the Traffic Scotland
  logo (the credits panel); no negative publicity; polled gently (abuse can end access at once).
Standard library only.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE = os.environ.get('TPA_TS_URL', 'https://public-api.trafficscotland.org/rest/1.0/').strip()
if not (BASE.startswith('https://public-api.trafficscotland.org/') or re.match(r'^http://127\.0\.0\.1:\d+/', BASE)):
    raise SystemExit('TPA_TS_URL must be Traffic Scotland (or 127.0.0.1 for tests)')
if not BASE.endswith('/'):
    BASE += '/'
CLIENT_ID = (os.environ.get('TPA_TS_CLIENT_ID') or '').strip().strip('"')
CLIENT_KEY = (os.environ.get('TPA_TS_CLIENT_KEY') or '').strip().strip('"')
ON = bool(CLIENT_ID and CLIENT_KEY)
# 0.7.0 (Rob 18 Dec 2026 23:11 "happy to add for all"): shown to everyone; a page may still ask without (scotland=0).
# TPA_TS_FOR_ALL=0 puts it back on the test address only (?scotland=1).
FOR_ALL = os.environ.get('TPA_TS_FOR_ALL', '1').strip() != '0'
TEST = BASE.startswith('http://127.')
ATTRIBUTION = 'Scottish roads: Traffic Scotland (Transport Scotland)'
SCOTLAND = (54.6, -8.7, 61.0, -0.6)     # south, west, north, east (a little generous)

# feed -> seconds between asks
FEEDS = {'bridgeresponsepoints': 300, 'snowgateresponsepoints': 300, 'policetravelwarningstage': 300,
         'weatherstation': 600, 'ptptreatmentplan': 900, 'liveeyeviewcameragroup': 3600, 'liveeyeviewcamera': 3600,
         'parkandride': 6 * 3600, 'ptproutesegment': 6 * 3600}
if TEST:
    FEEDS = {k: 2 for k in FEEDS}

LOCK = threading.Lock()
DATA: dict = {'bridges': {}, 'gates': {}, 'weather': {}, 'parkride': {}, 'cams': {}, 'grit': {}, 'routes': {},
              'warning': None}
STATE = {'requests': 0, 'lastError': '', 'lastSuccessAt': 0.0, 'consecutiveErrors': 0, 'pausedUntil': 0.0,
         'feeds': {}}
WAKE = threading.Event()


def wanted(flag) -> bool:
    """flag: True (the page asked with scotland=1), False (scotland=0: without Scotland), None (not said)."""
    return ON and (flag if flag is not None else FOR_ALL)


# ---- small helpers --------------------------------------------------------------------------------------------------
def clean(v, n=80) -> str:
    s = re.sub(r'<[^>]{0,200}>', ' ', str(v if v is not None else ''))
    s = s.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&ndash;', '-').replace('&rsquo;', "'")
    return re.sub(r'\s+', ' ', re.sub(r'[\u0000-\u001f\u007f]', ' ', s)).strip()[:n]


def num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def point(lat, lon):
    lat, lon = num(lat), num(lon)
    if lat is None or lon is None or not (SCOTLAND[0] <= lat <= SCOTLAND[2] and SCOTLAND[1] <= lon <= SCOTLAND[3]):
        return None
    return round(lat, 6), round(lon, 6)


def when(stamp) -> float | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    s = stamp.strip().replace('Z', '+00:00')
    s = re.sub(r'([+-]\d\d)(\d\d)$', r'\1:\2', s)        # +0000 -> +00:00
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.timestamp()


def uk_time(ts: float | None, day=False) -> str:
    if ts is None:
        return ''
    try:
        from zoneinfo import ZoneInfo
        t = datetime.fromtimestamp(ts, ZoneInfo('Europe/London'))
        today = datetime.now(ZoneInfo('Europe/London')).date()
    except Exception:  # pragma: no cover
        t = datetime.fromtimestamp(ts, timezone.utc)
        today = datetime.now(timezone.utc).date()
    if not day or t.date() == today:
        return t.strftime('%H:%M')
    if (t.date() - today).days == 1:
        return 'tomorrow ' + t.strftime('%H:%M')
    return f"{t.day} {t.strftime('%b %H:%M')}"


def mph(v) -> str:
    v = num(v)
    return f'{round(v)} mph' if v is not None else ''


def deg(v) -> str:
    v = num(v)
    return f'{v:.1f}°C' if v is not None else ''


def words(v) -> str:
    s = clean(v, 40)
    s = re.sub(r'\b x \b', ' by ', s, flags=re.I)        # 0.6.1: Traffic Scotland writes "South x Southeast" for south by south-east
    return '' if s.lower() in ('', 'not available', 'n/a', 'unknown', 'none') else s


def fit(items: list, n=110) -> str:
    """0.6.1 (Rob 18 Dec 23:07, a Park and Ride box: "text formatting is a bit pants"): a list that fits a box row
    whole - never cut mid-word ("Vehicle Charging Poin"); what doesn't fit becomes "and 2 more"."""
    out = []
    for i, it in enumerate(items):
        rest = len(items) - i - 1
        tail = f' and {rest} more' if rest else ''
        if len(', '.join(out + [it])) + len(tail) > n:
            return ', '.join(out) + f' and {len(items) - i} more'
        out.append(it)
    return ', '.join(out)


def first_sentence(text: str, n=120) -> str:
    """0.6.1: the first whole sentence, if it is short enough for a box row; otherwise nothing."""
    m = re.match(r'(.+?[.!?])(\s|$)', text or '')
    s = m.group(1) if m else ''
    return s if 10 <= len(s) <= n else ''


def decode_polyline(text: str) -> list:
    """Google's encoded polyline (5 decimal places) -> [(lat, lon), ...]"""
    text = re.sub(r'\s+', '', text or '')
    pts, i, lat, lon = [], 0, 0, 0
    try:
        while i < len(text):
            for which in (0, 1):
                shift = result = 0
                while True:
                    b = ord(text[i]) - 63; i += 1
                    result |= (b & 0x1F) << shift
                    shift += 5
                    if b < 0x20:
                        break
                d = ~(result >> 1) if result & 1 else result >> 1
                if which == 0:
                    lat += d
                else:
                    lon += d
            pts.append((lat / 1e5, lon / 1e5))
    except IndexError:
        pass
    return pts


def simplify(pts: list, tol: float) -> list:
    """Douglas-Peucker (degrees, longitude halved for Scotland's latitude). Keeps first and last."""
    if len(pts) < 3 or tol <= 0:
        return list(pts)
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (ay, ax), (by, bx) = pts[a], pts[b]
        ax, bx = ax * 0.55, bx * 0.55
        dx, dy = bx - ax, by - ay
        ln = dx * dx + dy * dy
        best, at = -1.0, -1
        for k in range(a + 1, b):
            py, px = pts[k][0], pts[k][1] * 0.55
            if ln == 0:
                d = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / ln))
                d = (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2
            if d > best:
                best, at = d, k
        if at > 0 and best > tol * tol:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [p for p, k in zip(pts, keep) if k]


# ---- reading each feed ----------------------------------------------------------------------------------------------
def kind_of(status: str) -> str:
    s = status.lower()
    if 'clos' in s:
        return 'closed'
    if s.startswith('open') and 'restrict' not in s:
        return 'open'
    return 'restricted'


def read_weather(p: dict) -> dict:
    return {'air': deg(p.get('weatherStationDataAirTemp')), 'surface': deg(p.get('weatherStationDataSurfaceTemp')),
            'state': words(p.get('weatherStationSurfaceStateDescription')),
            'rain': words(p.get('weatherStationRainStateDescription')),
            'wind': mph(p.get('weatherStationDataWindSpeedMPH')), 'gust': mph(p.get('weatherStationDataMaxWindSpeedMPH')),
            'from': words(p.get('weatherStationDataWindDirection16Point')),
            'at': when(p.get('weatherStationDataLastUpdated'))}


def read_bridges(items):
    out = {}
    for p in items:
        if not isinstance(p, dict) or not isinstance(p.get('responsePointId'), int):
            continue
        at = point(p.get('latitude'), p.get('longitude'))
        if not at:
            continue
        status = clean(p.get('currentStatus'), 60) or 'Not known'
        out['tsb-%d' % p['responsePointId']] = {
            'name': clean(p.get('location'), 60) or 'Bridge', 'lat': at[0], 'lon': at[1], 'status': status,
            'kind': kind_of(status), 'route': clean(p.get('route'), 20), 'dir': clean(p.get('direction'), 40),
            'changed': when(p.get('lastUpdated')), 'weather': read_weather(p)}
    return out


def read_gates(items):
    out = {}
    for p in items:
        if not isinstance(p, dict) or not isinstance(p.get('responsePointId'), int):
            continue
        at = point(p.get('latitude'), p.get('longitude'))
        if not at:
            continue
        status = clean(p.get('currentStatus'), 60) or 'Not known'
        out['tsg-%d' % p['responsePointId']] = {
            'name': clean(p.get('realWorldLocation'), 60) or 'Snow gate', 'lat': at[0], 'lon': at[1], 'status': status,
            'kind': 'closed' if 'clos' in status.lower() else 'open', 'route': clean(p.get('route'), 20),
            'dir': clean(p.get('direction'), 40)}
    return out


def read_weather_stations(items):
    out = {}
    for p in items:
        if not isinstance(p, dict) or not isinstance(p.get('weatherStationId'), int):
            continue
        at = point(p.get('latitude'), p.get('longitude'))
        if not at:
            continue
        out['tsw-%d' % p['weatherStationId']] = {
            'name': clean(p.get('weatherStationName'), 60) or 'Road weather station', 'lat': at[0], 'lon': at[1],
            'route': clean(p.get('weatherStationRoad'), 20), 'area': clean(p.get('displayRegionName'), 60),
            'weather': read_weather(p)}
    return out


def read_parkride(items):
    out = {}
    for it in items:
        p = it.get('parkAndRide') if isinstance(it, dict) else None
        if not isinstance(p, dict) or not isinstance(p.get('parkAndRideId'), int):
            continue
        at = point(p.get('latitude'), p.get('longitude'))
        if not at:
            continue
        link = str(p.get('internetLink') or '').strip()
        facilities = [clean(f.get('name'), 30) for f in it.get('parkAndRideFacilities') or [] if isinstance(f, dict)]
        spaces = p.get('totalSpaces')
        out['tsp-%d' % p['parkAndRideId']] = {
            'name': clean(p.get('parkAndRideName'), 60) or 'Park and Ride', 'lat': at[0], 'lon': at[1],
            'spaces': spaces if isinstance(spaces, int) and 0 < spaces < 100000 else None,
            'onward': clean(p.get('onwardTravelTypeName'), 40), 'council': clean(p.get('localAuthorityName'), 40),
            'facilities': [f for f in facilities if f][:16], 'about': clean(p.get('description'), 400),
            'link': link[:200] if re.fullmatch(r'https?://[A-Za-z0-9.-]+(/[^\s<>"]*)?', link) else ''}
    return out


def read_camera(c: dict, out: dict) -> None:
    cid = c.get('liveEyeViewCameraId')
    if not isinstance(cid, int):
        return
    at = point(c.get('latitude'), c.get('longitude'))
    if not at:
        return
    views = []
    for s in c.get('staticImages') or []:
        if isinstance(s, dict) and words(s.get('staticImageDirection')):
            views.append(words(s.get('staticImageDirection')))
    for k in ('staticImage1Direction', 'staticImage2Direction'):
        if words(c.get(k)):
            views.append(words(c.get(k)))
    key = 'TS_%d' % cid
    old = out.get(key, {})
    out[key] = {'id': key, 'name': clean(c.get('presentationName') or c.get('name'), 80) or 'Traffic camera',
                'lat': at[0], 'lon': at[1], 'route': clean(c.get('roadName'), 20),
                'area': clean(c.get('regionName'), 60), 'number': clean(c.get('number'), 10),
                'views': list(dict.fromkeys(old.get('views', []) + views))[:4]}


def read_warning(items):
    """Police Scotland travel warnings. Each stage lists council areas; an area is at a stage when its own priority
    matches the stage's. The lowest stage ("No Current Police Travel Warnings") is not a warning."""
    stages = [s for s in items if isinstance(s, dict) and isinstance(s.get('warningStagePriority'), int)]
    if not stages:
        return None
    low = min(s['warningStagePriority'] for s in stages)
    found = []
    for s in sorted(stages, key=lambda s: -s['warningStagePriority']):
        name = clean(s.get('messageName'), 80)
        if s['warningStagePriority'] == low or 'no current' in name.lower():
            continue
        areas = [clean(a.get('unitaryAuthorityName'), 40) for a in s.get('policeTravelWarningUnitaryAuthorities') or []
                 if isinstance(a, dict) and a.get('warningStagePriority') == s['warningStagePriority']]
        areas = [a for a in areas if a]
        if areas:
            found.append({'stage': name or 'Travel warning', 'areas': areas[:40],
                          'details': clean(s.get('messageDetails'), 400)})
    return found or None


def read_grit(items):
    """Tonight's gritting: the plans whose status is "Treatment Planned" and that have not finished."""
    now = time.time()
    by_route = {}
    for p in items:
        if not isinstance(p, dict) or not isinstance(p.get('ptpRouteId'), int):
            continue
        if clean(p.get('ptpTreatmentStatusDescription'), 40).lower() != 'treatment planned':
            continue
        start, end = when(p.get('ptpTreatmentPlanStartTime')), when(p.get('ptpTreatmentPlanEndTime'))
        if end is not None and end < now - 600:
            continue                                     # finished
        if start is not None and start > now + 18 * 3600:
            continue                                     # not tonight
        vehicles = p.get('ptpTreatmentPlanNoOfVehicles')
        plan = {'start': start, 'end': end, 'route': clean(p.get('ptpRouteDescription'), 80),
                'treatment': clean(p.get('ptpRouteCategoryDescription'), 100),
                'area': clean(p.get('ptpRegionDescription'), 40), 'company': clean(p.get('ptpOperatingCompanyDescription'), 60),
                'vehicles': vehicles if isinstance(vehicles, int) and 0 < vehicles < 100 else None}
        by_route.setdefault(p['ptpRouteId'], []).append(plan)
    for plans in by_route.values():
        plans.sort(key=lambda q: q['start'] or 0)
    return by_route


def read_routes(items):
    routes = {}
    for s in items:
        if not isinstance(s, dict) or not isinstance(s.get('ptpRouteId'), int) or not isinstance(s.get('encodedRoute'), str):
            continue
        pts = [p for p in decode_polyline(s['encodedRoute']) if point(*p)]
        if len(pts) >= 2:
            routes.setdefault(s['ptpRouteId'], []).append(simplify(pts, 0.00015))
    return routes


# ---- asking Traffic Scotland ----------------------------------------------------------------------------------------
def fetch(feed: str):
    auth = 'Basic ' + base64.b64encode(f'{CLIENT_ID}:{CLIENT_KEY}'.encode()).decode()
    req = Request(BASE + feed, headers={'Authorization': auth, 'Accept': 'application/json',
                                        'User-Agent': 'TPA live map (tpalive.co.uk; tpaprojectuk@gmail.com)'})
    with urlopen(req, timeout=40) as res:
        raw = res.read(30_000_000)
    data = json.loads(raw.decode('utf-8-sig'))
    if isinstance(data, dict):
        data = next((v for v in data.values() if isinstance(v, list)), [data])
    if not isinstance(data, list):
        raise ValueError('not a list')
    return data


def take(feed: str, items: list) -> None:
    if feed == 'bridgeresponsepoints':
        new = read_bridges(items)
        with LOCK:
            DATA['bridges'] = new or DATA['bridges']
    elif feed == 'snowgateresponsepoints':
        new = read_gates(items)
        with LOCK:
            DATA['gates'] = new or DATA['gates']
    elif feed == 'weatherstation':
        new = read_weather_stations(items)
        with LOCK:
            DATA['weather'] = new or DATA['weather']
    elif feed == 'parkandride':
        new = read_parkride(items)
        with LOCK:
            DATA['parkride'] = new or DATA['parkride']
    elif feed == 'policetravelwarningstage':
        new = read_warning(items)
        with LOCK:
            DATA['warning'] = new
    elif feed == 'ptptreatmentplan':
        new = read_grit(items)
        with LOCK:
            DATA['grit'] = new
    elif feed == 'ptproutesegment':
        new = read_routes(items)
        with LOCK:
            DATA['routes'] = new or DATA['routes']
    elif feed in ('liveeyeviewcameragroup', 'liveeyeviewcamera'):
        with LOCK:
            cams = dict(DATA['cams'])
        for it in items:
            if not isinstance(it, dict):
                continue
            if feed == 'liveeyeviewcameragroup':
                for c in it.get('liveEyeViewCameraInGroups') or []:
                    if isinstance(c, dict):
                        read_camera(c, cams)
            else:
                read_camera(it, cams)
        with LOCK:
            DATA['cams'] = cams


def worker() -> None:
    due = {f: 0.0 for f in FEEDS}
    while True:
        now = time.time()
        if now < STATE['pausedUntil']:
            WAKE.wait(min(60, STATE['pausedUntil'] - now)); WAKE.clear()
            continue
        feed = min(due, key=due.get)
        if due[feed] > now:
            WAKE.wait(due[feed] - now); WAKE.clear()
            continue
        STATE['requests'] += 1
        try:
            items = fetch(feed)
            take(feed, items)
            STATE.update(lastError='', lastSuccessAt=time.time(), consecutiveErrors=0)
            STATE['feeds'][feed] = {'items': len(items), 'at': time.time()}
            due[feed] = time.time() + FEEDS[feed]
        except HTTPError as exc:
            STATE['lastError'] = f'{feed}: http-{exc.code}'
            STATE['consecutiveErrors'] += 1
            if exc.code in (401, 403):
                STATE['pausedUntil'] = time.time() + (5 if TEST else 6 * 3600)   # wrong key: stop asking
            elif exc.code == 429:
                STATE['pausedUntil'] = time.time() + (5 if TEST else 1800)
            due[feed] = time.time() + min(FEEDS[feed], 60 * STATE['consecutiveErrors'])
            print('Traffic Scotland feed failed:', STATE['lastError'], flush=True)   # never the key
        except (URLError, OSError, ValueError) as exc:
            STATE['lastError'] = f'{feed}: {type(exc).__name__}'
            STATE['consecutiveErrors'] += 1
            due[feed] = time.time() + min(FEEDS[feed], 60 * STATE['consecutiveErrors'])
        time.sleep(0 if TEST else 1.0)                                                    # a second between asks


def start() -> None:
    if ON:
        threading.Thread(target=worker, daemon=True).start()


# ---- answers for the map --------------------------------------------------------------------------------------------
def in_scotland(view) -> bool:
    s, w, n, e = view
    return not (n < SCOTLAND[0] or s > SCOTLAND[2] or e < SCOTLAND[1] or w > SCOTLAND[3])


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def grit_now(plans):
    """The plan that matters now: one under way, else the next one."""
    now = time.time()
    for q in plans:
        if (q['start'] or 0) <= now <= (q['end'] or now + 1):
            return q, True
    return plans[0], False


def entities(view, now: float) -> tuple[list, list]:
    """(map signs, lines) for this view."""
    if view is None or not in_scotland(view):
        return [], []
    s, w, n, e = view
    span = n - s
    inside = lambda it: s <= it['lat'] <= n and w <= it['lon'] <= e   # noqa: E731
    out, lines = [], []
    stamp = iso(now)
    with LOCK:
        bridges, gates = list(DATA['bridges'].items()), list(DATA['gates'].items())
        weather = list(DATA['weather'].items()) if span <= 1.6 else []
        parkride = list(DATA['parkride'].items()) if span <= 1.0 else []
        grit = dict(DATA['grit']) if span <= 3.2 else {}
        routes = DATA['routes']
        for rid, plans in grit.items():
            segs = routes.get(rid) or []
            seen = [seg for seg in segs if any(s <= la <= n and w <= lo <= e for la, lo in seg[::4] + [seg[-1]])]
            if not seen:
                continue
            q, now_on = grit_now(plans)
            tol = span / 700
            for k, seg in enumerate(seen[:60]):
                pts = simplify(seg, tol) if tol > 0.00015 else seg
                lines.append({'id': f'road:tsr-{rid}-{k}', 'kind': 'gritting', 'now': now_on,
                              'pts': [[round(lo, 5), round(la, 5)] for la, lo in pts[:400]]})
            longest = max(seen, key=len)
            mid = longest[len(longest) // 2]
            out.append({'id': f'road:tsr-{rid}', 'label': ('Gritting now: ' if now_on else 'Gritting planned: ') + (q['route'] or 'trunk road'),
                        'variant': 'gritting', 'quality': 'observed', 'observedAt': stamp,
                        'position': {'lon': round(mid[1], 5), 'lat': round(mid[0], 5), 'headingDeg': None}})
    for key, b in bridges:
        if inside(b):
            out.append({'id': 'road:' + key, 'label': f"{b['name']}: {b['status']}", 'variant': 'bridge-' + b['kind'],
                        'quality': 'observed', 'observedAt': stamp, 'position': {'lon': b['lon'], 'lat': b['lat'], 'headingDeg': None}})
    for key, g in gates:
        if inside(g):
            out.append({'id': 'road:' + key, 'label': f"Snow gate, {g['name']}: {g['status']}", 'variant': 'snowgate-' + g['kind'],
                        'quality': 'observed', 'observedAt': stamp, 'position': {'lon': g['lon'], 'lat': g['lat'], 'headingDeg': None}})
    for key, st in weather:
        if inside(st):
            wx = st['weather']
            label = st['name'] + (f" · road {wx['surface']}" if wx['surface'] else f" · {wx['air']}" if wx['air'] else '')
            icy = any(k in (wx['state'] + ' ' + wx['rain']).lower() for k in ('ice', 'icy', 'frost', 'snow'))
            out.append({'id': 'road:' + key, 'label': label, 'variant': 'weather-icy' if icy else 'weather',
                        'quality': 'observed', 'observedAt': stamp, 'position': {'lon': st['lon'], 'lat': st['lat'], 'headingDeg': None}})
    for key, p in parkride:
        if inside(p):
            out.append({'id': 'road:' + key, 'label': p['name'], 'variant': 'parkride', 'quality': 'observed',
                        'observedAt': stamp, 'position': {'lon': p['lon'], 'lat': p['lat'], 'headingDeg': None}})
    # keep the points sent to a sensible number (the busiest view: all of Scotland's gritting at once)
    total, kept = 0, []
    for ln in sorted(lines, key=lambda x: -x['now']):
        total += len(ln['pts'])
        if total > 9000:
            break
        kept.append(ln)
    return out, kept


def warning_notice(view) -> str:
    if view is None or not in_scotland(view):
        return ''
    with LOCK:
        w = DATA['warning']
    if not w:
        return ''
    first = w[0]
    areas = first['areas']
    text = f"Police Scotland: {first['stage']} · " + ', '.join(areas[:4]) + (f' and {len(areas) - 4} more' if len(areas) > 4 else '')
    return text[:120]


def weather_rows(wx: dict, rows: list) -> None:
    if wx['surface']:
        rows.append({'label': 'Road surface', 'value': wx['surface'] + (f" · {wx['state']}" if wx['state'] else '')})
    elif wx['state']:
        rows.append({'label': 'Road surface', 'value': wx['state']})
    if wx['air']:
        rows.append({'label': 'Air', 'value': wx['air']})
    if wx['rain']:
        rows.append({'label': 'Rain or snow', 'value': wx['rain']})
    if wx['wind']:
        rows.append({'label': 'Wind', 'value': wx['wind'] + (f" from the {wx['from'].lower()}" if wx['from'] else '')
                     + (f", gusts {wx['gust']}" if wx['gust'] and wx['gust'] != wx['wind'] else '')})
    if wx['at']:
        rows.append({'label': 'Measured', 'value': uk_time(wx['at'], True)})


SOURCE = {'label': 'Source', 'value': 'Traffic Scotland (Transport Scotland)', 'more': True}


def details(eid: str) -> dict | None:
    """The box for a Traffic Scotland sign, or None if it isn't one."""
    key = eid[5:] if eid.startswith('road:') else eid
    if not re.fullmatch(r'ts[bgwpr]-\d{1,9}', key):
        return None
    with LOCK:
        b, g = DATA['bridges'].get(key), DATA['gates'].get(key)
        st, p = DATA['weather'].get(key), DATA['parkride'].get(key)
        plans = DATA['grit'].get(int(key[4:])) if key.startswith('tsr-') else None
    rows = []
    if b:
        rows.append({'label': 'Status', 'value': b['status']})
        if b['route']:
            rows.append({'label': 'Route', 'value': b['route']})
        if b['dir']:
            rows.append({'label': 'Direction', 'value': b['dir']})
        if b['changed']:
            rows.append({'label': 'Status since', 'value': uk_time(b['changed'], True)})
        weather_rows(b['weather'], rows)
        rows.append(SOURCE)
        summary = {'open': f"{b['name']} is open.", 'closed': f"{b['name']} is closed.",
                   'restricted': f"{b['name']}: {b['status']}."}[b['kind']]
        return {'id': eid, 'summary': summary, 'rows': rows}
    if g:
        rows += [{'label': 'Status', 'value': g['status']}]
        if g['route']:
            rows.append({'label': 'Route', 'value': g['route']})
        if g['dir']:
            rows.append({'label': 'Direction', 'value': g['dir']})
        rows.append(SOURCE)
        return {'id': eid, 'summary': f"The snow gate at {g['name']} is {g['status'].lower()}.", 'rows': rows}
    if st:
        if st['route']:
            rows.append({'label': 'Route', 'value': st['route']})
        weather_rows(st['weather'], rows)
        if st['area']:
            rows.append({'label': 'Area', 'value': st['area'], 'more': True})
        rows.append(SOURCE)
        return {'id': eid, 'summary': 'A roadside weather station.', 'rows': rows}
    if p:
        if p['spaces']:
            rows.append({'label': 'Spaces', 'value': f"{p['spaces']:,}"})
        if p['onward']:
            rows.append({'label': 'Onward travel', 'value': p['onward']})
        if p['facilities']:
            rows.append({'label': 'Facilities', 'value': fit(p['facilities'])})
        if first_sentence(p['about']):      # 0.6.1: one short sentence, not a paragraph cut mid-word
            rows.append({'label': 'Getting there', 'value': first_sentence(p['about']), 'more': True})
        if p['link']:                       # 0.6.1: the website's name only (a long address stretched the box)
            rows.append({'label': 'Website', 'value': re.sub(r'^https?://', '', p['link']).split('/')[0][:60], 'more': True})
        rows.append(SOURCE)
        return {'id': eid, 'summary': 'A Park and Ride site' + (f" in {p['council']}." if p['council'] else '.'), 'rows': rows}
    if plans:
        q, now_on = grit_now(plans)
        if q['start'] or q['end']:
            rows.append({'label': 'Gritting now' if now_on else 'Planned', 'value': f"{uk_time(q['start'], True)} to {uk_time(q['end'], True)}".strip()})
        if q['treatment']:
            rows.append({'label': 'Treatment', 'value': q['treatment'].replace('Gritting or other treatment method of ', '').capitalize()})
        if q['vehicles']:
            rows.append({'label': 'Gritters', 'value': str(q['vehicles'])})
        later = [x for x in plans if x is not q][:3]
        if later:
            rows.append({'label': 'Also planned', 'value': ', '.join(f"{uk_time(x['start'], True)} to {uk_time(x['end'])}" for x in later)})
        if q['area']:
            rows.append({'label': 'Area', 'value': q['area'], 'more': True})
        if q['company']:
            rows.append({'label': 'Operator', 'value': q['company'], 'more': True})
        rows.append({'label': 'Note', 'value': 'The planned route, not where the gritters are right now', 'more': True})
        rows.append(SOURCE)
        return {'id': eid, 'summary': (q['route'] or 'A trunk road route') + (' is being gritted now.' if now_on else ' is planned for gritting.'),
                'rows': rows}
    return {'id': eid, 'rows': []}


# ---- cameras (the separate "cameras" layer) -------------------------------------------------------------------------
def cameras_in(view) -> list:
    if view is None or not in_scotland(view):
        return []
    s, w, n, e = view
    with LOCK:
        return [c for c in DATA['cams'].values() if s <= c['lat'] <= n and w <= c['lon'] <= e]


def camera(cid: str) -> dict | None:
    with LOCK:
        return DATA['cams'].get(cid)


def status() -> dict:
    with LOCK:
        counts = {k: len(v) for k, v in DATA.items() if isinstance(v, dict)}
        warn = bool(DATA['warning'])
    return {'on': ON, 'forAll': FOR_ALL, 'requestsThisRun': STATE['requests'], 'lastError': STATE['lastError'],
            'lastSuccessAt': iso(STATE['lastSuccessAt']) if STATE['lastSuccessAt'] else None,
            'pausedForSeconds': max(0, round(STATE['pausedUntil'] - time.time())), 'counts': counts,
            'policeWarning': warn}
