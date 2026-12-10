"""Builds v4/engines/rail/data/station-names.csv: the name people know for each Network Rail reporting place (STANOX).

Rob 10 Dec 2026 13:01: trains showed Network Rail's working names ("Victoria Plat 10 (Tps Use)" for London Victoria, "Signal
L1490" for London Bridge). Only sure matches: the place's own station code (CRS, from CORPUS by way of the YA TIPLOC list) is
in the departure boards' station list, that station is within 1 km, and no other station shares the place.
Usage: python build_station_names.py <tiplocs-merged-stanox.csv> <stations.json> <out.csv>
"""
import collections
import csv
import json
import math
import sys

# the station list's own slips: names meant for a bus stop outside, an old or misspelt name, a missing apostrophe
BETTER = {'KGX': "London King's Cross", 'NFL': 'Northfleet', 'SWM': 'Swanscombe', 'SAC': 'St Albans City', 'CPN': 'Chapelton (Devon)',
          'HAF': 'Heathrow Terminal 4', 'HWV': 'Heathrow Terminal 5', 'HXX': 'Heathrow Terminals 2 & 3', 'SPB': "Shepherd's Bush",
          'QPW': "Queen's Park (London)", 'QPK': "Queen's Park (Glasgow)"}


def main(source, stations, out):
    known = {c: (n, la, lo) for c, n, la, lo in json.load(open(stations, encoding='utf-8'))['stations']}
    found = collections.defaultdict(set)
    for r in csv.DictReader(open(source, encoding='utf-8-sig')):
        place, crs = r['STANOX'].strip(), r['CRS'].strip().upper()
        if crs not in known or not r['stop_lat'] or not place.isdigit():
            continue
        _, la, lo = known[crs]
        if math.hypot((float(r['stop_lat']) - la) * 111.2, (float(r['stop_lon']) - lo) * 111.2 * math.cos(math.radians(la))) <= 1.0:
            found[place.zfill(5)].add(crs)
    rows = [(p, c, BETTER.get(c) or known[c][0]) for p, cs in sorted(found.items()) if len(cs) == 1 for c in cs]
    with open(out, 'w', encoding='utf-8', newline='') as fh:
        w = csv.writer(fh, lineterminator='\n')
        w.writerow(('stanox', 'crs', 'name'))
        w.writerows(rows)
    print(len(rows), 'places named;', sum(len(c) > 1 for c in found.values()), 'left out (more than one station)')


if __name__ == '__main__':
    main(*sys.argv[1:4])
