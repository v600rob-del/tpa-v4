"""Makes engines/sea/data/uk-waters.json (ships layer, Rob 11 Dec 2026: "only coastal or docked vessels"; ticked "ships
near the UK coast" (within 12 nautical miles, UK territorial waters) and "ships in UK ports").

A grid over the UK (0.02 deg of latitude x 0.03 deg of longitude, about 2 km): a cell is "UK waters" when it is over UK
land (so rivers, docks and harbours count) or within 12 nautical miles of it. UK land = the UK's islands in HQ's own
public-domain outline (GSHHG / NOAA, hq/data/uk-geography.json) plus Northern Ireland (the island of Ireland north-east of
the border line in the same file) plus the Isle of Man. Not the Channel Islands (they sit against France).
Run here, by hand, when the outline changes:  python3 make_uk_waters.py   (needs numpy and scipy; the engine does not)."""
import json
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

HERE = Path(__file__).resolve().parent
GEO = HERE.parents[2] / 'hq' / 'data' / 'uk-geography.json'
OUT = HERE.parent / 'data' / 'uk-waters.json'
S, N, W, E = 49.0, 61.6, -9.6, 2.6
DLAT, DLON = 0.02, 0.03
NM12_KM = 12 * 1.852

geo = json.loads(GEO.read_text())
land = geo['land']


def bbox(p):
    xs, ys = [q[0] for q in p], [q[1] for q in p]
    return min(xs), min(ys), max(xs), max(ys)


def is_uk(p):
    w, s, e, n = bbox(p)
    cx, cy = (w + e) / 2, (s + n) / 2
    if e > 2.0 or cy > 61.2:            # the Continent, the Faroes
        return False
    if cy < 49.6:                        # the Channel Islands
        return False
    if w < -9.9:                         # Ireland's western islands
        return False
    return True


IRELAND = max((p for p in land if bbox(p)[0] < -9.9 and bbox(p)[2] > -6), key=len)
uk_polys = [p for p in land if p is not IRELAND and is_uk(p)]
# Northern Ireland: Ireland's land on the north-east side of the border (border runs Lough Foyle -> Carlingford Lough),
# closed round the sea to the north-east; the lough mouths are added so Donegal stays outside.
border = max(geo['borders'], key=lambda b: bbox(b)[0] < -7 and len(b))
if border[0][1] < border[-1][1]:
    border = border[::-1]                # from Lough Foyle (north) to Carlingford (south)
ni_side = [[-6.90, 55.32], [-7.06, 55.18]] + border + [[-6.08, 54.02], [-4.9, 54.02], [-4.9, 55.7], [-6.90, 55.7]]

rows = int(round((N - S) / DLAT))
cols = int(round((E - W) / DLON))
lats = S + (np.arange(rows) + 0.5) * DLAT
lons = W + (np.arange(cols) + 0.5) * DLON


def fill(poly, grid):
    """Scanline: mark the cells whose centre is inside the polygon."""
    pts = np.array(poly, dtype=float)
    x1, y1 = pts[:-1, 0], pts[:-1, 1]
    x2, y2 = pts[1:, 0], pts[1:, 1]
    for r, lat in enumerate(lats):
        m = (y1 <= lat) != (y2 <= lat)
        if not m.any():
            continue
        xs = np.sort(x1[m] + (lat - y1[m]) * (x2[m] - x1[m]) / (y2[m] - y1[m]))
        for a, b in zip(xs[0::2], xs[1::2]):
            c0 = int(np.ceil((a - W) / DLON - 0.5))
            c1 = int(np.floor((b - W) / DLON - 0.5))
            if c1 >= c0:
                grid[r, max(0, c0):min(cols, c1 + 1)] = True


uk = np.zeros((rows, cols), bool)
for p in uk_polys:
    fill(p, uk)
ire = np.zeros((rows, cols), bool)
fill(IRELAND, ire)
ni = np.zeros((rows, cols), bool)
fill(ni_side, ni)
uk |= ire & ni

# distance from every cell to the nearest UK land cell, on the sphere (km)
def xyz(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    return np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], axis=-1)

LA, LO = np.meshgrid(lats, lons, indexing='ij')
land_pts = xyz(LA[uk], LO[uk])
tree = cKDTree(land_pts)
chord, _ = tree.query(xyz(LA.ravel(), LO.ravel()), distance_upper_bound=0.01)
km = 2 * 6371.0 * np.arcsin(np.clip(chord / 2, 0, 1))
near = (km <= NM12_KM + 1.0).reshape(rows, cols)      # +1 km: half a cell, so the edge errs towards keeping a ship
mask = uk | near

spans = []
for r in range(rows):
    row, out, c = mask[r], [], 0
    while c < cols:
        if row[c]:
            c0 = c
            while c < cols and row[c]:
                c += 1
            out.append([c0, c])
        else:
            c += 1
    spans.append(out)
OUT.write_text(json.dumps({'what': 'UK waters: UK land and 12 nautical miles round it (TPA ships layer)',
                           'source': 'Made by tools/make_uk_waters.py from hq/data/uk-geography.json (GSHHG / NOAA, public domain)',
                           'south': S, 'west': W, 'dLat': DLAT, 'dLon': DLON, 'rows': rows, 'cols': cols, 'spans': spans},
                          separators=(',', ':')))
print(f'{OUT.name}: {rows}x{cols} cells, UK land {int(uk.sum())}, UK waters {int(mask.sum())}, {OUT.stat().st_size // 1024} KB')
