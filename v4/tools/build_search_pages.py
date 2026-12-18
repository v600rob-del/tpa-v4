"""Builds TPA's search pages (web/public/<name>.html), one per kind of transport.

Rob 18 Dec 2026 23:30: "we have several levels, boats trains buses planes traffic, each would be worthy of its own page,
so anyone searching for any of those needs to find us". He ticked Trains, Buses, Planes and ships, Roads; the button on
each page opens the normal map. Plain readable pages served like /help (no map layer involved). The pictures are real
screenshots of the live map (web/public/pictures), showing only TPA's own pictures in the boxes (no outside photos).

Run:  python3 v4/tools/build_search_pages.py      (rewrites the six pages; the text lives below)
"""
import html
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / 'web' / 'public'
SITE = 'https://tpalive.co.uk'

STYLE = """:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;background:#eff4fc;color:#1f2a35;font:16px/1.6 Arial,Helvetica,sans-serif}
main{max-width:760px;margin:0 auto;padding:28px 20px 56px}
h1{font-size:1.75rem;line-height:1.25;margin:0 0 8px}
h2{font-size:1.2rem;margin:34px 0 8px;color:#7a4b00;border-top:1px solid #d6dfea;padding-top:22px}
p,li,dd{color:#2c3946}
ul{padding-left:22px}
li{margin:4px 0}
a{color:#00756b}
a:focus-visible{outline:3px solid #00756b;outline-offset:2px}
b,strong{color:#1f2a35}
.back{display:inline-block;margin-bottom:20px;font-weight:bold}
.lead{font-size:1.08rem}
.small{color:#627b8f;font-size:.9rem}
.go{display:inline-block;margin:10px 0 4px;padding:12px 22px;border-radius:10px;background:#00756b;color:#fff;font-weight:bold;font-size:1.05rem;text-decoration:none;box-shadow:0 3px 10px #00756b40}
.go:hover{background:#005f57}
.go:focus-visible{outline:3px solid #7a4b00;outline-offset:3px}
figure{margin:20px 0;text-align:center}
figure img{max-width:100%;height:auto;border:1px solid #c7d2df;border-radius:10px;background:#fff;box-shadow:0 3px 12px #1f2a3514}
figcaption{color:#627b8f;font-size:.88rem;margin-top:6px}
dt{font-weight:bold;margin-top:16px;color:#1f2a35}
dd{margin:4px 0 0}
.more{background:#fff;border:1px solid #d6dfea;border-radius:10px;padding:12px 18px;margin:18px 0}
.more ul{columns:2;column-gap:28px;margin:6px 0;padding-left:18px}
footer{margin-top:40px;border-top:1px solid #d6dfea;padding-top:16px}
@media(max-width:640px){body{font-size:15px}.more ul{columns:1}}"""

PAGES = {
    'trains': {
        'title': 'Live train map UK: every train moving, free | TPA',
        'description': "Free live train tracker for the UK. Watch trains move on the map, see where each one is going, whether it's on time, its next stop, carriages and seats, and live departure boards for every station.",
        'h1': 'Live train map of the UK',
        'nav': 'Live train map',
        'lead': "Watch the UK's trains moving on one free map. Tap any train to see where it's going, whether it's running on time, its next stop and every station it calls at.",
        'picture': ('trains-london.webp', 900, 624,
                    "The live map round London Waterloo with trains and buses moving, and the box for train 2P77 to Portsmouth Harbour: a picture of the Class 450 train, its calling points, 8 carriages and 320 seats",
                    'Train 2P77 leaving London Waterloo, on the live map.'),
        'see': [
            '<b>Trains on the move</b> across Great Britain, passenger and freight, from Network Rail\'s live train reports, each shown as a purple icon with its train number.',
            '<b>On time or late:</b> each train says whether it\'s on time, early or late, and its next stop.',
            '<b>Calling points:</b> the stations it has called at and the ones still to come, with times.',
            '<b>Carriages and seats:</b> most trains show a small strip of blocks, one for each carriage, and the box gives the number of carriages, seats and the type of train, with a picture.',
            '<b>Live departure boards:</b> tap any railway station for its departures and arrivals, with platforms and delays.',
            '<b>Find a train:</b> type a station, a train number or a unit number (such as 444033) into Find a place.',
            '<b>Follow me!</b> keeps the map gliding along with the train you choose.',
        ],
        'know': [
            "Trains report as they pass each signal box and timing point, not every second. Between reports TPA carries each train along the real track, so it moves smoothly.",
            "Carriage details are the train company's plan for the day, and not every company sends them.",
            "Zoomed out, trains are grouped into a bubble per town. Zoom in, or tap a bubble, to see each train.",
        ],
        'faq': [
            ('Is there a free live train map for the UK?', "Yes. TPA shows the UK's trains moving on a map, free, with no adverts and no sign-up. It works in any web browser, on a computer or a phone."),
            ('Can I see if my train is running late?', "Tap the train on the map: its box says whether it's on time, early or late, and when it's due at its next stop. You can also tap a station for its live departure board."),
            ('How many carriages does my train have?', "Most passenger trains show a strip of blocks under their number, one for each carriage, and the box gives the number of carriages and seats, and where any carriages come off or join on."),
            ('Where does the train information come from?', "Network Rail's live train reports, live departure boards Powered by National Rail Enquiries, and carriage plans through the Rail Data Marketplace."),
        ],
    },
    'buses': {
        'title': 'Live bus tracker UK: see buses moving on a map | TPA',
        'description': "Free live bus tracker for the UK. See where your bus is right now on the map, its route, where it's going and its next stop, plus live times at bus stops and bus stations.",
        'h1': 'Live bus tracker for the UK',
        'nav': 'Live bus tracker',
        'lead': "See where the buses are right now, all over the UK, on one free map. Tap a bus for its route, where it's heading and when it's due at its next stop.",
        'picture': ('buses-london.webp', 900, 624,
                    "The live map of central London around Oxford Street and Soho, full of buses with their route numbers, and the box for a route 1 bus to South End Green: a picture of a double decker, its calling stops and expected times, model, fleet number and number plate",
                    'Buses in central London, and the box for a route 1 bus.'),
        'see': [
            '<b>Buses all over the UK</b>, from the Department for Transport\'s Bus Open Data Service, shown as green icons with their route number.',
            '<b>Where it\'s going:</b> the route, where it came from, where it\'s heading, and its next stop with the expected time.',
            '<b>Every stop on the way</b>, with times, so you can see when it will reach yours.',
            '<b>Which bus it is:</b> the type of bus with a picture, and its number plate and fleet number where the company shares them.',
            '<b>Bus stations and bus stops</b> with live times: tap a bus station, or switch on Bus stops in the menu and tap a stop.',
            '<b>Find a bus</b> by its route or a place, with Find a place.',
        ],
        'know': [
            "Buses report their position every few seconds to a minute or so. Between reports TPA carries each bus along its real route, stop by stop.",
            "Some buses don't say which journey they're running, so TPA leaves them off rather than show them in the wrong place.",
            "Zoomed out, buses are grouped into a bubble per town. Zoom in, or tap a bubble, to see each bus.",
        ],
        'faq': [
            ('Can I see where my bus is right now?', "Yes. Zoom in to your area on TPA's map and tap the bus: its box shows its route, where it's going and when it's due at its next stop."),
            ('Does it work outside London?', "Yes. TPA shows buses all over the UK from the national Bus Open Data Service, not just London."),
            ('Can I see live times at my bus stop?', "Switch on Bus stops in the map's menu, zoom right in and tap your stop. Bus stations show their departures as soon as you tap them."),
            ('Is it free?', "Yes, always. No adverts, no accounts and nothing to install."),
        ],
    },
    'flights': {
        'title': 'Live flight tracker UK: planes overhead on a map | TPA',
        'description': "Free live flight tracker for UK skies. See planes overhead on the map with their airline, flight, aircraft type, height and speed. Spot air ambulances, military jets and rare visitors, with trails coloured by height.",
        'h1': 'Live flight tracker for UK skies',
        'nav': 'Live flight tracker',
        'lead': "See the planes overhead right now. Tap any plane for its airline, flight, aircraft type, height and speed, and a trail showing where it has flown.",
        'picture': ('flights-c17.webp', 900, 476,
                    "The live map over South Yorkshire with a United States Air Force C-17 Globemaster III crossing at 33,000 feet, its purple trail behind it, and its box with a picture of the plane and its details",
                    'A C-17 Globemaster crossing Yorkshire at 33,000 ft, with its trail.'),
        'see': [
            '<b>Planes over the UK</b>, from their own radio broadcasts (ADS-B) picked up by volunteer receivers, each drawn from above and turned the way it is flying.',
            '<b>The details:</b> airline, flight number, aircraft type with a picture, height, speed and registration.',
            '<b>Where it has been:</b> open a plane and a trail shows the last half hour, coloured by height.',
            '<b>The interesting ones picked out:</b> air ambulances, coastguard and police; military jets, tankers and transports; Spitfires, the Lancaster and the Red Arrows; and rare visitors such as the Beluga. The <b>Up right now</b> list shows which are flying.',
            '<b>Emergency squawks:</b> if a plane broadcasts 7500, 7600 or 7700, the planes page shows an alert.',
            '<b>Find a flight</b> by its flight number with Find a place.',
        ],
        'know': [
            'For plane spotters, <a href="/planes">tpalive.co.uk/planes</a> shows planes only, with extra detail in each box.',
            "Planes are drawn about 25 seconds behind live, along their real reported path, so they move smoothly.",
            "Some planes, often military ones, don't broadcast their position, so they can't be shown.",
        ],
        'faq': [
            ('Is there a free flight tracker for the UK?', "Yes. TPA shows planes over the UK live on a map, free, with no adverts or sign-up, alongside the trains, buses and ships below them."),
            ('What plane is flying over my house?', "Open TPA's map, zoom to where you are and tap the plane: its box shows the airline, flight, aircraft type, height and speed."),
            ('Can I see military planes and air ambulances?', "Yes, when they broadcast their position. TPA puts a coloured ring round emergency, military, historic and rare planes, and the Up right now list shows which are flying."),
            ('Where does the plane information come from?', "From the planes' own ADS-B broadcasts, collected by volunteer receivers and shared through FlyItalyADSB, with ADSB.lol as a backup."),
        ],
    },
    'ships': {
        'title': 'Live ship tracker UK: ships and ferries on a map | TPA',
        'description': "Free live ship tracker for the UK coast. See ships, ferries, tugs and boats near the UK coast and in UK ports, where they are heading and when they are due, plus famous historic ships.",
        'h1': 'Live ship tracker for the UK coast',
        'nav': 'Live ship tracker',
        'lead': "See the ships around the UK coast and in its ports right now. Tap a ship for what it is, where it's heading and when it's due.",
        'picture': ('ships-southampton.webp', 894, 489,
                    "The live map of Southampton docks with ships coloured by type moored along the quays and in the River Test and River Itchen",
                    "Ships in Southampton's docks, coloured by type."),
        'see': [
            '<b>Ships near the UK coast and in UK ports</b>: cargo ships, tankers, ferries, cruise ships, tugs, fishing boats, pleasure boats and more, each coloured by its type.',
            '<b>Where it\'s going:</b> its destination and expected arrival, its speed, and whether it is under way, anchored or moored.',
            '<b>More details:</b> its flag and home port, size and year built, owner, and its IMO, MMSI and call sign.',
            '<b>A photo:</b> a real photo of the ship where there is one, otherwise a typical ship of its type, clearly labelled.',
            '<b>Famous historic ships</b> that stay in one place, such as HMS Belfast and the Cutty Sark, with their story and a link to visit.',
            '<b>Find a ship</b> by its name with Find a place.',
        ],
        'know': [
            "Ships are heard by volunteer AIS receivers along the coast, so a few quiet stretches of coast have fewer ships than are really there.",
            "Zoom in to see ships; zoomed right out they would crowd the map.",
        ],
        'faq': [
            ('Is there a free ship tracker for the UK?', "Yes. TPA shows ships near the UK coast and in UK ports live on a map, free, with no adverts or sign-up."),
            ('Can I see the ferries and cruise ships?', "Yes. Ferries, cruise ships, cargo ships, tugs and smaller boats all show, each coloured by type. Tap one for where it's heading and when it's due."),
            ('Where does the ship information come from?', "From the ships' own AIS broadcasts, collected by volunteer receivers and shared through Open Waters AIS and AISHub."),
        ],
    },
    'traffic': {
        'title': 'Live traffic map and traffic cameras UK | TPA',
        'description': "Free live traffic map for the UK: see where the roads are slow or queuing, roadworks and incidents happening now, and live traffic camera pictures in London, on one map with the trains and buses.",
        'h1': 'Live traffic map and traffic cameras',
        'nav': 'Live traffic and cameras',
        'lead': "See where the UK's roads are flowing, slow or queuing right now, with roadworks and incidents marked, and live pictures from London's traffic cameras.",
        'picture': ('traffic-camera-london.webp', 900, 578,
                    "The live map round Trafalgar Square and the Strand in London, with buses and trains, traffic camera signs, and the box for the Strand and Lancaster Place camera showing its latest picture of the traffic at night",
                    "A London traffic camera's latest picture, on the live map."),
        'see': [
            '<b>Traffic on the roads:</b> coloured roads show where traffic is flowing (green), slow (amber) and queuing (red).',
            '<b>Roadworks and incidents happening now:</b> road-sign markers for closures, accidents, broken-down vehicles, lane closures and roadworks, with how long the delay is where it\'s known.',
            '<b>Traffic cameras:</b> switch on Traffic cameras and zoom in. Tap a London camera for its latest picture, updated every few minutes, and a short clip where there is one.',
            "<b>Scotland's trunk roads:</b> bridges, snow gates, road weather and gritting routes. See <a href=\"/scotland\">Scotland's roads</a>.",
            '<b>Everything else moving:</b> the buses and trains caught in the traffic are on the same map.',
        ],
        'know': [
            "Only roadworks in progress now are shown, not planned ones.",
            "Traffic cameras show in London now, and Scotland's trunk-road cameras are on the map with their pictures coming soon. We're asking other camera owners whether we can show theirs too.",
        ],
        'faq': [
            ('Is there a free live traffic map for the UK?', "Yes. TPA shows live traffic, roadworks and incidents on a free map, with no adverts or sign-up, alongside the UK's trains, buses and planes."),
            ('Can I see live traffic cameras?', "Yes, in London: switch on Traffic cameras in the map's menu, zoom in and tap a camera for its latest picture. Scotland's camera pictures are coming soon."),
            ('Where does the traffic information come from?', "Traffic flow, roadworks and incidents from TomTom, London's traffic cameras from Transport for London (TfL Open Data), and Scotland's roads from Traffic Scotland."),
        ],
    },
    'scotland': {
        'title': "Scotland road conditions live: bridges, snow gates, gritters | TPA",
        'description': "Live Scottish road conditions on one free map: Forth, Tay and Kincardine bridge closures and wind restrictions, snow gates, road surface temperatures, tonight's gritting routes and Police Scotland travel warnings.",
        'h1': "Scotland's roads, live",
        'nav': "Scotland's roads",
        'lead': "Is the bridge open? Is the snow gate shut? Is the road icy? See Scotland's trunk roads on one free map, with the trains, buses and traffic around them.",
        'picture': ('scotland-kincardine.webp', 900, 446,
                    "The live map at Kincardine on the Firth of Forth: the Kincardine Bridge sign is red because the bridge is closed, and its box shows it closed east and west since 19:45, with the air temperature and wind",
                    'Kincardine Bridge closed, on the live map.'),
        'see': [
            '<b>Bridges:</b> the Forth Road Bridge, Queensferry Crossing, Kincardine, Clackmannanshire, Tay, Erskine, Skye and more, each with a sign that\'s green when open, amber when restricted, for example in high winds, and red when closed, plus the wind speed and gusts.',
            '<b>Snow gates:</b> Glencoe, Tyndrum, the A9 at Dalwhinnie and Newtonmore, Spittal of Glenshee, Cock Bridge, Berriedale Braes and the rest: green when open, red when closed.',
            '<b>Road weather:</b> about 165 roadside weather stations, with the road surface temperature, whether it\'s wet or icy, the air temperature, rain or snow and wind. Icy ones carry a snowflake.',
            "<b>Gritting:</b> tonight's gritting routes as blue lines, solid while gritting is under way and dashed when planned, with the times and how many gritters.",
            '<b>Police Scotland travel warnings:</b> when one is issued, the Road traffic line in the map\'s menu says where.',
            '<b>Park and Ride sites</b>, with spaces, facilities and onward buses.',
        ],
        'know': [
            "The gritting lines are the planned routes, not where the gritters are right now.",
            "Road weather stations show once you zoom in a little, and Park and Ride sites from town level.",
            "Scotland's traffic camera signs are on the map now; their pictures are coming soon.",
        ],
        'faq': [
            ('Is the Forth Road Bridge or the Queensferry Crossing open?', "TPA shows each Scottish bridge's status live: green when open, amber when restricted, red when closed. Tap the bridge for the details and the wind speed."),
            ('Are the snow gates open on the A9 or at Glencoe?', "TPA shows every snow gate on Scotland's trunk roads, green when open and red when closed."),
            ('Where are the gritters tonight?', "TPA draws tonight's planned gritting routes as blue lines. These are the planned routes, not the gritters' live positions."),
            ("Where does the information come from?", "From Traffic Scotland. The data is owned by Transport Scotland and used with their permission."),
        ],
    },
}
ORDER = ['trains', 'buses', 'flights', 'ships', 'traffic', 'scotland']


def page(name: str, p: dict) -> str:
    e = html.escape
    pic, w, h, alt, cap = p['picture']
    faq = {'@context': 'https://schema.org', '@type': 'FAQPage', 'mainEntity': [
        {'@type': 'Question', 'name': q, 'acceptedAnswer': {'@type': 'Answer', 'text': a}} for q, a in p['faq']]}
    others = ''.join(f'<li><a href="/{o}">{e(PAGES[o]["nav"])}</a></li>' for o in ORDER if o != name)
    return f"""<!DOCTYPE html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(p['title'])}</title>
<meta name="description" content="{e(p['description'])}">
<link rel="canonical" href="{SITE}/{name}">
<meta property="og:title" content="{e(p['title'])}">
<meta property="og:description" content="{e(p['description'])}">
<meta property="og:url" content="{SITE}/{name}">
<meta property="og:image" content="{SITE}/pictures/{pic.replace('.webp', '.jpg')}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="TPA">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" type="image/png" sizes="32x32" href="/assets/app/favicon-32.png">
<!-- Built by v4/tools/build_search_pages.py (Rob 18 Dec 2026: a page for each kind of transport). Edit the text there. -->
<style>
{STYLE}
</style>
<script type="application/ld+json">
{json.dumps(faq, ensure_ascii=False, indent=0)}
</script>
</head>
<body>
<main>
<a class="back" href="/">&larr; Back to the map</a>
<h1>{e(p['h1'])}</h1>
<p class="lead">{e(p['lead'])}</p>
<p><a class="go" href="/">Open the live map</a></p>
<p class="small">Free, always. No adverts, no sign-up, nothing to install. Works best on a computer; phones and tablets work too.</p>

<figure><img src="/pictures/{pic}" width="{w}" height="{h}" alt="{e(alt)}"><figcaption>{e(cap)}</figcaption></figure>

<h2>What you can see</h2>
<ul>
{''.join(f'<li>{s}</li>' for s in p['see'])}
</ul>

<h2>Good to know</h2>
<ul>
{''.join(f'<li>{s}</li>' for s in p['know'])}
</ul>
<p><a class="go" href="/">Open the live map</a></p>

<h2>Questions people ask</h2>
<dl>
{''.join(f'<dt>{e(q)}</dt><dd>{e(a)}</dd>' for q, a in p['faq'])}
</dl>

<nav class="more" aria-label="More on TPA">
<strong>Also on TPA</strong>
<ul>{others}<li><a href="/help">How to use TPA</a></li></ul>
</nav>

<footer>
<p><a href="/">&larr; Back to the map</a> &nbsp; <a href="/help">Help</a> &nbsp; <a href="/privacy">Privacy</a></p>
<p class="small">TPA is for interest only. Positions can be late, missing or wrong, so please check with your operator before you travel. The map in the picture is &copy; OpenStreetMap contributors and OpenFreeMap. &copy; 2026 Rob Burnett.</p>
</footer>
</main>
</body>
</html>
"""


def main():
    for name in ORDER:
        (OUT / f'{name}.html').write_text(page(name, PAGES[name]), encoding='utf-8')
        print('wrote', name)


if __name__ == '__main__':
    main()
