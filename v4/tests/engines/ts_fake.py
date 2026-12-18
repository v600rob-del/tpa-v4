"""A pretend Traffic Scotland Public Restricted API for the tests, built from the shapes of the real answers Rob's
server saw on 18 Dec 2026 (tpa-setup-scotland). Checks the Basic login like the real one."""
import base64
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ID, KEY = 'test-client-id', 'test-client-key-not-real'


def stamp(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%S.000Z')


def encode(points):
    """Google encoded polyline (the format of ptproutesegment.encodedRoute)."""
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        for v, prev in ((round(lat * 1e5), plat), (round(lon * 1e5), plon)):
            d = v - prev
            d = ~(d << 1) if d < 0 else d << 1
            while d >= 0x20:
                out.append(chr((0x20 | (d & 0x1F)) + 63)); d >>= 5
            out.append(chr(d + 63))
        plat, plon = round(lat * 1e5), round(lon * 1e5)
    return ''.join(out)


WX = {'weatherStationDataAirTemp': 7.0, 'weatherStationDataLastUpdated': stamp(-10), 'weatherStationDataMaxWindSpeedMPH': 15.9,
      'weatherStationDataSurfaceTemp': None, 'weatherStationDataWindDirection16Point': 'East', 'weatherStationDataWindSpeedMPH': 10.3,
      'weatherStationRainStateDescription': 'No Precipitation', 'weatherStationSurfaceStateDescription': 'Not Available'}
M9 = [(55.9663, -3.448), (55.97, -3.43), (55.975, -3.41), (55.98, -3.39), (55.985, -3.37)]


def feeds():
    return {
        'bridgeresponsepoints': [
            dict(WX, colourCode='#6FBE44', currentStatus='Open', direction='North and South', lastUpdated=None, latitude=56.070643,
                 location='Clackmannanshire Bridge', longitude=-3.736123, responsePointId=1, responsePointType=1, route='A876'),
            dict(WX, colourCode='#BB2323', currentStatus='Closure', direction='East and West', lastUpdated=stamp(-160), latitude=56.064425,
                 location='Kincardine Bridge', longitude=-3.729743, responsePointId=8, responsePointType=1, route='A985'),
            dict(WX, colourCode='#FFBB00', currentStatus='Restricted to Cars only', direction='North and South', lastUpdated=stamp(-30),
                 latitude=56.0, location='Queensferry Crossing', longitude=-3.405, responsePointId=3, responsePointType=1, route='M90')],
        'snowgateresponsepoints': [
            {'currentStatus': 'Open', 'direction': 'North and South', 'latitude': 56.680283, 'longitude': -5.094964,
             'realWorldLocation': 'Glencoe', 'responsePointId': 32, 'responsePointTypeName': 'SnowGate', 'route': 'A82'},
            {'currentStatus': 'Closed', 'direction': 'North and South', 'latitude': 57.060115, 'longitude': -4.088637,
             'realWorldLocation': 'Newtonmore', 'responsePointId': 42, 'responsePointTypeName': 'SnowGate', 'route': 'A9'}],
        'weatherstation': [
            {'displayRegionName': 'SW Scotland, Lothian and Borders', 'latitude': 55.364444, 'longitude': -2.495833, 'regionId': 5,
             'weatherStationDataAirTemp': 5.5, 'weatherStationDataLastUpdated': stamp(-14), 'weatherStationDataSurfaceTemp': 4.5,
             'weatherStationDataWindDirection16Point': 'South x Southeast', 'weatherStationDataWindSpeedMPH': 8.1,
             'weatherStationId': 1, 'weatherStationName': 'A68 Carter Bar', 'weatherStationRainStateDescription': 'No Precipitation',
             'weatherStationRoad': 'A68', 'weatherStationSurfaceStateDescription': 'Wet'},
            {'displayRegionName': 'Highland and Western Isles', 'latitude': 57.153056, 'longitude': -4.678642, 'regionId': 1,
             'weatherStationDataAirTemp': -1.2, 'weatherStationDataLastUpdated': stamp(-14), 'weatherStationDataSurfaceTemp': -0.4,
             'weatherStationDataWindDirection16Point': 'Not Available', 'weatherStationDataWindSpeedMPH': None,
             'weatherStationId': 88, 'weatherStationName': 'A82 Inchnacardoch', 'weatherStationRainStateDescription': 'No Precipitation',
             'weatherStationRoad': 'A82', 'weatherStationSurfaceStateDescription': 'Icy'}],
        'parkandride': [
            {'parkAndRide': {'description': 'The site is signed from the A90 - look out for the Park and Ride sign.',
                             'internetLink': 'http://www.ferrytoll.co.uk/location-and-facilities/', 'latitude': 56.022560015005986,
                             'localAuthorityName': 'Fife', 'longitude': -3.406772107674777, 'onwardTravelTypeName': 'Frequent Buses',
                             'parkAndRideId': 1, 'parkAndRideName': 'Ferrytoll Park and Ride', 'totalSpaces': 1050},
             'parkAndRideFacilities': [{'name': 'Disabled Parking'}, {'name': 'Bike Storage'}, {'name': 'Toilets'}]},
            {'parkAndRide': {'description': 'The site is signed from the M90 and A92. Look out for the Park and Ride sign. Halbeath Park and Ride is located to the east of Dunfermline, at junction 3 of the M90. It has direct access from the A92 at Crossgates.',
                             'internetLink': 'http://www.halbeath.org/location_and_facilities/', 'latitude': 56.0825, 'localAuthorityName': 'Fife',
                             'longitude': -3.3915, 'onwardTravelTypeName': 'Frequent Buses', 'parkAndRideId': 2, 'parkAndRideName': 'Halbeath Park and Ride',
                             'totalSpaces': 1021},
             'parkAndRideFacilities': [{'name': n} for n in ('Disabled Parking', 'Bike Storage', 'CCTV', 'Waiting Room', 'Toilets',
                                                             'Shop / Snacks', 'Television', 'Info Desk', 'Vehicle Charging Points')]}],
        'policetravelwarningstage': [
            {'colourCode': '#6FBE44', 'messageName': 'No Current Police Travel Warnings', 'warningStagePriority': 1,
             'messageDetails': '<p>No Current Police Travel Warnings</p>',
             'policeTravelWarningUnitaryAuthorities': [{'unitaryAuthorityName': 'Fife', 'warningStagePriority': 1},
                                                      {'unitaryAuthorityName': 'Highland', 'warningStagePriority': 3}]},
            {'colourCode': '#FFBB00', 'messageName': 'High Risk of Disruption', 'warningStagePriority': 3,
             'messageDetails': '<p>The Met Office has issued an AMBER Weather warning for WIND.</p>',
             'policeTravelWarningUnitaryAuthorities': [{'unitaryAuthorityName': 'Fife', 'warningStagePriority': 1},
                                                      {'unitaryAuthorityName': 'Highland', 'warningStagePriority': 3},
                                                      {'unitaryAuthorityName': 'Moray', 'warningStagePriority': 3}]}],
        'ptptreatmentplan': [
            {'isGritterSaltRoute': True, 'ptpOperatingCompanyDescription': 'BEAR Scotland', 'ptpRegionDescription': 'South East',
             'ptpRouteCategoryDescription': 'Gritting or other treatment method of road surface with 20gm.', 'ptpRouteId': 30,
             'ptpRouteDescription': 'M9 Newbridge to Linlithgow', 'ptpTreatmentPlanStartTime': stamp(-30), 'ptpTreatmentPlanEndTime': stamp(90),
             'ptpTreatmentPlanNoOfVehicles': 2, 'ptpTreatmentStatusDescription': 'Treatment Planned', 'ptpTreatmentStatusId': 1},
            {'ptpRouteId': 31, 'ptpRouteDescription': 'A9 not tonight', 'ptpTreatmentPlanStartTime': stamp(60),
             'ptpTreatmentPlanEndTime': stamp(120), 'ptpTreatmentStatusDescription': 'No Treatment Planned', 'ptpTreatmentStatusId': 2}],
        'ptproutesegment': [{'encodedRoute': encode(M9) + '\r\n', 'googleEncodedRouteSegmentId': 30, 'ptpRouteId': 30},
                            {'encodedRoute': encode([(57.0, -4.0), (57.1, -4.1)]), 'googleEncodedRouteSegmentId': 31, 'ptpRouteId': 31}],
        'liveeyeviewcamera': [
            {'cameraStatus': 0, 'imageName': '7_12.jpg', 'latitude': 55.852826, 'liveEyeViewCameraId': 16, 'longitude': -4.2708061,
             'name': 'Kingston Br', 'number': '12', 'presentationName': 'M8 Kingston Br', 'regionName': 'Strathclyde', 'roadName': 'M8',
             'staticImage1Direction': 'North', 'staticImage1Name': '12_north.jpg', 'staticImage2Direction': 'South'}],
        'liveeyeviewcameragroup': [
            {'liveEyeViewCameraGroupId': -312, 'latitude': 55.9663707, 'longitude': -3.448038, 'liveEyeViewCameraInGroups': [
                {'cameraStatus': 0, 'imageName': '7_260.jpg', 'latitude': 55.9663707, 'liveEyeViewCameraId': 312, 'longitude': -3.448038,
                 'name': 'Duntarvie 2', 'number': '260', 'presentationName': 'M9 Duntarvie 2', 'regionName': 'SW Scotland, Lothian and Borders',
                 'roadName': 'M9', 'staticImages': [{'staticImageDirection': 'North', 'staticImageName': '260_east.jpg'},
                                                    {'staticImageDirection': 'South', 'staticImageName': '260_west.jpg'}]}]}],
    }


class FakeTS:
    def __init__(self):
        self.requests, self.bad_logins = [], 0
        outer, good = self, 'Basic ' + base64.b64encode(f'{ID}:{KEY}'.encode()).decode()

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                feed = self.path.rsplit('/', 1)[-1]
                outer.requests.append((time.time(), feed))
                if self.headers.get('Authorization') != good:
                    outer.bad_logins += 1
                    self.send_response(401); self.end_headers(); return
                data = feeds().get(feed)
                if data is None:
                    self.send_response(404); self.end_headers(); return
                raw = json.dumps(data).encode()
                self.send_response(200); self.send_header('Content-Type', 'text/json')
                self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.server.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}/rest/1.0/'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
