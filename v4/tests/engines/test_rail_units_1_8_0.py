"""Rail 1.8.0 (Rob 9 Dec 2026, trains unfrozen for this job only): how many carriages each train has, its seats and top
speed, from the Rail Data Marketplace's "NWR Passenger Train Allocation and Consist" feed (Kafka, XML messages).

These checks use messages built by hand to the feed's published layout and a pretend Marketplace on this PC (127.0.0.1).
They prove the reader and the box lines do what we mean; the first real connection, once Rob's Marketplace login
arrives, is the proof that the Marketplace agrees."""
import gzip
import importlib.util
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PACKAGE = Path(__file__).resolve().parents[3]
UK = ZoneInfo('Europe/London')


def load(name, rel, env):
    old = dict(os.environ)
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location(name, PACKAGE / rel)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    finally:
        os.environ.clear()
        os.environ.update(old)


def uk(ts):
    return datetime.fromtimestamp(ts, UK).strftime('%Y-%m-%dT%H:%M:%S')


def message(day_start, now, status='1', core='1D23C1234509'):
    """A two-leg train: a 156 (turned round) + a 150 until 'now + 30 min', then the 156 alone."""
    a, b, c = now - 1800, now + 1800, now + 5400
    leg1 = f"""
  <Allocation><AllocationSequenceNumber>1</AllocationSequenceNumber>
    <TrainOriginDateTime>{day_start}T06:00:00</TrainOriginDateTime>
    <ResourceGroupPosition>1</ResourceGroupPosition><DiagramNo>LS123</DiagramNo>
    <AllocationOriginDateTime>{uk(a)}</AllocationOriginDateTime><AllocationDestinationDateTime>{uk(b)}</AllocationDestinationDateTime>
    <Reversed>Y</Reversed>
    <ResourceGroup><ResourceGroupId>156406</ResourceGroupId><TypeOfResource>U</TypeOfResource><FleetId>156</FleetId>
      <Vehicle><VehicleId>57406</VehicleId><SpecificType>DMS</SpecificType><ResourcePosition>1</ResourcePosition>
        <NumberOfSeats>70</NumberOfSeats><MaximumSpeed>75</MaximumSpeed><Livery>AT</Livery></Vehicle>
      <Vehicle><VehicleId>52406</VehicleId><SpecificType>DMSL</SpecificType><ResourcePosition>2</ResourcePosition>
        <NumberOfSeats>68</NumberOfSeats><MaximumSpeed>75</MaximumSpeed><Livery>AT</Livery>
        <Defect><DefectCode>T1</DefectCode><DefectDescription>Toilet out of use</DefectDescription></Defect></Vehicle>
    </ResourceGroup></Allocation>
  <Allocation><AllocationSequenceNumber>2</AllocationSequenceNumber>
    <TrainOriginDateTime>{day_start}T06:00:00</TrainOriginDateTime>
    <ResourceGroupPosition>2</ResourceGroupPosition><DiagramNo>LS123</DiagramNo>
    <AllocationOriginDateTime>{uk(a)}</AllocationOriginDateTime><AllocationDestinationDateTime>{uk(b)}</AllocationDestinationDateTime>
    <Reversed>N</Reversed>
    <ResourceGroup><ResourceGroupId>150234</ResourceGroupId><FleetId>150/2</FleetId>
      <Vehicle><VehicleId>57234</VehicleId><SpecificType>DMS</SpecificType><ResourcePosition>1</ResourcePosition>
        <NumberOfSeats>60</NumberOfSeats><MaximumSpeed>75</MaximumSpeed><Livery>NP</Livery></Vehicle>
    </ResourceGroup></Allocation>"""
    leg2 = f"""
  <Allocation><AllocationSequenceNumber>3</AllocationSequenceNumber>
    <TrainOriginDateTime>{day_start}T06:00:00</TrainOriginDateTime>
    <ResourceGroupPosition>1</ResourceGroupPosition><DiagramNo>LS123</DiagramNo>
    <AllocationOriginDateTime>{uk(b)}</AllocationOriginDateTime><AllocationDestinationDateTime>{uk(c)}</AllocationDestinationDateTime>
    <Reversed>N</Reversed>
    <ResourceGroup><ResourceGroupId>156406</ResourceGroupId><FleetId>156</FleetId>
      <Vehicle><VehicleId>57406</VehicleId><SpecificType>DMS</SpecificType><ResourcePosition>1</ResourcePosition>
        <NumberOfSeats>70</NumberOfSeats><MaximumSpeed>75</MaximumSpeed><Livery>AT</Livery></Vehicle>
      <Vehicle><VehicleId>52406</VehicleId><SpecificType>DMSL</SpecificType><ResourcePosition>2</ResourcePosition>
        <NumberOfSeats>68</NumberOfSeats><MaximumSpeed>75</MaximumSpeed><Livery>AT</Livery></Vehicle>
    </ResourceGroup></Allocation>"""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<PassengerTrainConsistMessage xmlns="http://www.era.europa.eu/schemes/TAFTSI/3.4">
  <MessageHeader><MessageReference><MessageType>9000</MessageType></MessageReference></MessageHeader>
  <MessageStatus>{status}</MessageStatus>
  <TrainOperationalIdentification>
    <TransportOperationalIdentifiers><ObjectType>PA</ObjectType><Company>0070</Company><Core>XXXXXXXXXXXX</Core></TransportOperationalIdentifiers>
    <TransportOperationalIdentifiers><ObjectType>TR</ObjectType><Company>0070</Company><Core>{core}</Core>
      <StartDate>{day_start}</StartDate></TransportOperationalIdentifiers>
  </TrainOperationalIdentification>
  {leg1}{leg2}
</PassengerTrainConsistMessage>""".encode()


def zz(n):
    n = (n << 1) ^ (n >> 63)
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def batch(base, values, codec=0):
    """A Kafka record batch (format 2), as the broker sends it."""
    recs = b''
    for i, v in enumerate(values):
        body = b'\0' + zz(0) + zz(i) + zz(-1) + zz(len(v)) + v + zz(0)
        recs += zz(len(body)) + body
    if codec == 1:
        recs = gzip.compress(recs)
    ts = int(time.time() * 1000)
    inner = struct.pack('>ib', 0, 2) + struct.pack('>I', 0) + struct.pack('>hiqqqhii', codec, len(values) - 1, ts, ts, -1, -1, -1,
                                                                            len(values)) + recs
    return struct.pack('>qi', base, len(inner)) + inner


class FakeMarketplace:
    """Just enough of a Kafka server: versions, PLAIN login, topic layout, offsets, fetch."""
    def __init__(self, topic, records_by_offset, highest=None, password='right'):
        self.topic, self.records, self.password = topic, records_by_offset, password
        self.highest = highest or {3: 12, 2: 8, 1: 16, 36: 2, 17: 1, 18: 3}
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.fetches = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.talk, args=(conn,), daemon=True).start()

    def talk(self, conn):
        def exact(n):
            buf = b''
            while len(buf) < n:
                got = conn.recv(n - len(buf))
                if not got:
                    raise EOFError
                buf += got
            return buf
        try:
            while True:
                size = struct.unpack('>i', exact(4))[0]
                req = exact(size)
                key, ver, corr, clen = struct.unpack('>hhih', req[:10])
                body = req[10 + clen:]
                out = self.answer(key, ver, body)
                if out is None:
                    conn.close()
                    return
                payload = struct.pack('>i', corr) + out
                conn.sendall(struct.pack('>i', len(payload)) + payload)
        except (EOFError, OSError):
            pass

    @staticmethod
    def s(text):
        raw = text.encode()
        return struct.pack('>h', len(raw)) + raw

    def answer(self, key, ver, body):
        if key == 18:
            keys = [(k, 0, v) for k, v in self.highest.items()]
            return struct.pack('>hi', 0, len(keys)) + b''.join(struct.pack('>hhh', *k) for k in keys)
        if key == 17:
            return struct.pack('>h', 0) + struct.pack('>i', 1) + self.s('PLAIN')
        if key == 36:
            n = struct.unpack('>i', body[:4])[0]
            _, user, pw = body[4:4 + n].split(b'\0')
            err = 0 if pw.decode() == self.password else 58
            return struct.pack('>h', err) + struct.pack('>h', -1) + struct.pack('>i', 0) + (struct.pack('>q', 0) if ver >= 1 else b'')
        if key == 3:
            out = struct.pack('>i', 0)                                          # throttle
            out += struct.pack('>i', 1) + struct.pack('>i', 1) + self.s('127.0.0.1') + struct.pack('>i', self.port) + struct.pack('>h', -1)
            out += struct.pack('>h', -1) + struct.pack('>i', 1)                  # cluster id, controller
            out += struct.pack('>i', 1) + struct.pack('>h', 0) + self.s(self.topic) + b'\0'
            out += struct.pack('>i', 1) + struct.pack('>hii', 0, 0, 1)
            if ver >= 7:
                out += struct.pack('>i', 0)
            out += struct.pack('>ii', 1, 1) + struct.pack('>ii', 1, 1)
            if ver >= 5:
                out += struct.pack('>i', 0)
            if ver >= 8:
                out += struct.pack('>i', 0) + struct.pack('>i', 0)
            return out
        if key == 2:
            out = struct.pack('>i', 0) if ver >= 2 else b''
            out += struct.pack('>i', 1) + self.s(self.topic) + struct.pack('>i', 1) + struct.pack('>ihqq', 0, 0, -1, 0)
            if ver >= 4:
                out += struct.pack('>i', 0)
            return out
        if key == 1:
            pos = 4 + 4 + 4 + 4 + 1 + (8 if ver >= 7 else 0)
            pos += 4 + 2 + len(self.topic) + 4 + 4 + (4 if ver >= 9 else 0)
            want = struct.unpack('>q', body[pos:pos + 8])[0]
            self.fetches.append((ver, want))
            data = b''.join(v for k, v in sorted(self.records.items()) if k >= want)
            out = struct.pack('>i', 0) + (struct.pack('>hi', 0, 0) if ver >= 7 else b'')
            out += struct.pack('>i', 1) + self.s(self.topic) + struct.pack('>i', 1) + struct.pack('>ihqq', 0, 0, 9, 9)
            if ver >= 5:
                out += struct.pack('>q', 0)
            out += struct.pack('>i', -1)
            if ver >= 11:
                out += struct.pack('>i', -1)
            out += struct.pack('>i', len(data)) + data
            if not data:
                time.sleep(0.05)
            return out
        return None


class Units(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = time.time()
        self.day = datetime.fromtimestamp(self.now, UK).strftime('%Y-%m-%d')

    def tearDown(self):
        self.tmp.cleanup()

    def consist(self, port=0, password='right'):
        env = {'TPA_RDM_CONSIST_USER': 'u', 'TPA_RDM_CONSIST_PASSWORD': password}
        if port:
            env['TPA_RAIL_TEST_KAFKA'] = f'127.0.0.1:{port}'
        return load(f'consist_{port}_{time.monotonic_ns()}', 'v4/engines/rail/consist.py', env)

    def test_box_lines_follow_robs_choices(self):
        c = self.consist()
        c.remember(message(self.day, self.now), self.now)
        rows = c.rows_for('C12345', self.day, self.now)
        main = {r['label']: r['value'] for r in rows if not r.get('more')}
        more = {r['label']: r['value'] for r in rows if r.get('more')}
        self.assertEqual(main, {'Carriages': '3', 'Seats': '198', 'Top speed': '75 mph'})
        self.assertEqual(more['Set 1 carriages'], '52406 DMSL · 57406 DMS')      # turned round (Reversed=Y)
        self.assertEqual(more['Set 2 carriages'], '57234 DMS')
        self.assertEqual(more['Livery code'], 'AT, NP')
        self.assertEqual(more['Diagram'], 'LS123')
        self.assertEqual(more['Recorded faults'], '1')                      # 1.11.2: the count only, never the typed note
        self.assertIn("allocation", more['Formation from'])
        self.assertNotIn('Unit', ' '.join(main))                                   # unit numbers not ticked

    def test_units_brief_find_and_history(self):
        # 1.9.0 (Rob 9 Dec 2026, Group A)
        c = self.consist()
        c.HISTORY_DIR = Path(self.tmp.name) / 'history'
        c.SAMPLE_DIR = Path(self.tmp.name) / 'samples'
        c.remember(message(self.day, self.now), self.now)
        more = {r['label']: r['value'] for r in c.rows_for('C12345', self.day, self.now) if r.get('more')}
        self.assertEqual(more['Units'], '156406 + 150234')
        self.assertEqual(c.brief('C12345', self.day, self.now), {'cars': 3, 'classes': ['156', '150'], 'units': ['156406', '150234']})
        self.assertEqual(c.brief('C12345', self.day, self.now + 3600)['cars'], 2)             # the 150 came off
        self.assertEqual(c.find_unit('150 234'), f'C12345|{self.day}')
        self.assertIsNone(c.find_unit('999999'))
        c.save_history(self.day)
        saved = json.loads((c.HISTORY_DIR / f'{self.day}.json').read_text())
        self.assertEqual(saved, {'C12345': ['1D23', 3, ['156', '150/2'], ['156406', '150234']]})
        self.assertFalse(c.SAMPLE_DIR.exists())                       # 1.11.2: no raw messages saved any more
        c.remember(message(self.day, self.now, status='3'), self.now)
        c.tidy(self.day)
        self.assertIsNone(c.find_unit('150234'))

    def test_real_1J41_split_at_bradford(self):
        # 1.9.1: modelled on the live message of 9 Dec 2026 - 195008 Leeds-Bradford Interchange only, 195103 Leeds-
        # Manchester Victoria; one unit per Allocation, each over its own stretch. Both are on it until Bradford.
        def loc(tag, code):
            return (f'<{tag}><CountryCodeISO>GB</CountryCodeISO><LocationPrimaryCode>1</LocationPrimaryCode>'
                    f'<LocationSubsidiaryIdentification><LocationSubsidiaryCode n1:LocationSubsidiaryTypeCode="0">{code}'
                    f'</LocationSubsidiaryCode></LocationSubsidiaryIdentification></{tag}>')

        def alloc(pos, unit, first_car, until, to_code, start):
            cars = ''.join(f'<Vehicle><VehicleId>{first_car + n}</VehicleId><TypeOfVehicle>C</TypeOfVehicle>'
                           f'<ResourcePosition>{n + 1}</ResourcePosition><SpecificType>DV224{n}A</SpecificType>'
                           f'<Length><Value>24026</Value><Measure>mm</Measure></Length><Livery>ZZ</Livery>'
                           f'<NumberOfSeats>{45 + 18 * n}</NumberOfSeats><MaximumSpeed>100</MaximumSpeed></Vehicle>' for n in range(2))
            return (f'<Allocation><TrainOriginDateTime>{self.day}T20:42:00</TrainOriginDateTime>' + loc('TrainOriginLocation', 'LEEDS')
                    + f'<ResourceGroupPosition>{pos}</ResourceGroupPosition><DiagramNo>NH77{pos}</DiagramNo>'
                    + loc('TrainDestLocation', 'MNCRVIC') + loc('AllocationOriginLocation', 'LEEDS')
                    + f'<AllocationOriginDateTime>{uk(start)}</AllocationOriginDateTime>' + loc('AllocationDestinationLocation', to_code)
                    + f'<AllocationDestinationDateTime>{uk(until)}</AllocationDestinationDateTime><Reversed>N</Reversed>'
                    + f'<ResourceGroup><ResourceGroupId>{unit}</ResourceGroupId><FleetId>195/0</FleetId>{cars}</ResourceGroup></Allocation>')
        start, bradford, manchester = self.now - 600, self.now + 600, self.now + 4800
        xml = (f'<?xml version="1.0"?><PassengerTrainConsistMessage xmlns="http://www.era.europa.eu/schemes/TAFTSI/5.3" '
               f'xmlns:n1="http://www.era.europa.eu/schemes/TAFTSI/5.3"><MessageStatus>1</MessageStatus>'
               f'<TrainOperationalIdentification><TransportOperationalIdentifiers><ObjectType>PA</ObjectType>'
               f'<Core>1J41G8927820</Core><StartDate>{self.day}</StartDate></TransportOperationalIdentifiers>'
               f'</TrainOperationalIdentification>'
               + alloc(2, '195008', 101008, bradford, 'BRADIN', start) + alloc(1, '195103', 101103, manchester, 'MNCRVIC', start)
               + '</PassengerTrainConsistMessage>').encode()
        c = self.consist()
        c.remember(xml, self.now)
        names = {'BRADIN': 'Bradford Interchange', 'MNCRVIC': 'Manchester Victoria', 'LEEDS': 'Leeds'}
        rows = {r['label']: r['value'] for r in c.rows_for('G89278', self.day, self.now, names.get)}
        self.assertEqual((rows['Carriages'], rows['Seats']), ('4', '216'))           # both units until Bradford
        self.assertEqual(rows['Units'], '195103 + 195008')                          # in position order
        self.assertEqual(rows['Splits'], f'At Bradford Interchange ({c._clock(bradford)}): 2 carriages (unit 195008) come off')
        self.assertNotIn('Joins', rows)
        self.assertNotIn('Livery code', rows)                                        # ZZ = not given
        self.assertEqual(rows['Set 1 carriages'], '101103 · 101104')                 # design codes left out
        after = {r['label']: r['value'] for r in c.rows_for('G89278', self.day, self.now + 1800, names.get)}
        self.assertEqual(after['Carriages'], '2')
        self.assertEqual(c.brief('G89278', self.day, self.now)['cars'], 4)
        self.assertEqual(c.brief('G89278', self.day, self.now + 1800)['cars'], 2)    # the cached answer moves on at Bradford

    def stretches(self, c, rows, uid='C11111'):
        """A saved train from (unit, position, from, to, start, end) rows, times in minutes from now."""
        al = [[self.now + a * 60, self.now + b * 60, 'TP1', pos, '185', [[f'{unit}{n}', '', 50, 100, '', 0] for n in range(3)],
               unit, frm, to] for unit, pos, frm, to, a, b in rows]
        c.STORE[f'{uid}|{self.day}'] = json.dumps({'v': 2, 'h': '1K14', 'al': al, 'f': {}, 'o': 'HULL', 'd': 'LVRPLSH'})
        names = {'LEEDS': 'Leeds', 'HDRSFLD': 'Huddersfield', 'MNCRVIC': 'Manchester Victoria', 'HULL': 'Hull'}
        return lambda mins: [(r['label'], r['value']) for r in c.rows_for(uid, self.day, self.now + mins * 60, names.get)]

    def test_1K14_units_listed_stretch_by_stretch_never_left(self):
        # 1.9.3 (Rob 10 Dec 2026, "Does this report correctly?"): 185131 + 185121 Hull-Liverpool all the way, listed as four
        # stretches with the station stops as gaps; the box said both came off and joined again at each one
        legs = [('HULL', 'LEEDS', -11, 43), ('LEEDS', 'HDRSFLD', 46, 65), ('HDRSFLD', 'MNCRVIC', 67, 97), ('MNCRVIC', 'LVRPLSH', 99, 140)]
        c = self.consist()
        at = self.stretches(c, [(u, p, *leg) for leg in legs for p, u in ((1, '185131'), (2, '185121'))])
        for mins in (0, 44, 50, 66, 98, 120):                     # moving and standing at each station
            rows = at(mins)
            self.assertFalse([r for r in rows if r[0] in ('Splits', 'Joins')], rows)
            self.assertIn(('Carriages', '6'), rows)
            self.assertEqual(c.brief('C11111', self.day, self.now + mins * 60)['cars'], 6)

    def test_real_split_and_join_among_stretches_still_said(self):
        # 185121 really comes off at Leeds, 185140 really joins at Huddersfield; 185131 is on throughout
        c = self.consist()
        at = self.stretches(c, [('185131', 1, 'HULL', 'LEEDS', -11, 43), ('185121', 2, 'HULL', 'LEEDS', -11, 43),
                                ('185131', 1, 'LEEDS', 'HDRSFLD', 46, 65), ('185131', 1, 'HDRSFLD', 'LVRPLSH', 67, 140),
                                ('185140', 2, 'HDRSFLD', 'LVRPLSH', 67, 140)])
        said = [r for r in at(0) if r[0] in ('Splits', 'Joins')]
        self.assertEqual([r[0] for r in said], ['Splits', 'Joins'])
        self.assertTrue(said[0][1].startswith('At Leeds') and 'unit 185121' in said[0][1], said)
        self.assertTrue(said[1][1].startswith('At Huddersfield') and 'unit 185140' in said[1][1], said)
        self.assertEqual([c.brief('C11111', self.day, self.now + m * 60)['cars'] for m in (0, 44, 50, 70)], [6, 3, 3, 6])

    def test_trains_saved_by_the_last_version_still_read(self):
        c = self.consist()
        old = json.dumps({'h': '1D23', 'legs': [[self.now - 60, self.now + 600, 'LS1',
                          [['156', [['57406', 'DMS', 70, 75, 'AT', 0], ['52406', 'DMSL', 68, 75, 'AT', 0]], '156406']]]], 'f': {}})
        c.STORE[f'C12345|{self.day}'] = old
        c._index_units(f'C12345|{self.day}', old)
        self.assertEqual(c.brief('C12345', self.day, self.now)['cars'], 2)
        self.assertEqual(c.find_unit('156406'), f'C12345|{self.day}')

    def test_next_leg_and_unknown_trains(self):
        c = self.consist()
        c.remember(message(self.day, self.now), self.now)
        later = {r['label']: r['value'] for r in c.rows_for('C12345', self.day, self.now + 3600)}
        self.assertEqual((later['Carriages'], later['Seats']), ('2', '138'))       # the 150 has come off
        self.assertEqual(later['Recorded faults'], '1')         # a fault belongs to the carriage, still on it (1.11.2: count only)
        self.assertEqual(c.rows_for('C99999', self.day, self.now), [])
        self.assertEqual(c.rows_for('', self.day, self.now), [])

    def test_withdrawn_allocation_is_removed(self):
        c = self.consist()
        c.remember(message(self.day, self.now), self.now)
        c.remember(message(self.day, self.now, status='3'), self.now)
        self.assertEqual(c.rows_for('C12345', self.day, self.now), [])

    def test_power_pack_is_not_a_carriage(self):
        c = self.consist()
        xml = message(self.day, self.now).replace(b'<FleetId>150/2</FleetId>', b'<FleetId>755/4</FleetId>')
        xml = xml.replace(b'<VehicleId>57234</VehicleId><SpecificType>DMS</SpecificType><ResourcePosition>1</ResourcePosition>\n'
                          b'        <NumberOfSeats>60</NumberOfSeats>',
                          b'<VehicleId>97234</VehicleId><SpecificType>PP</SpecificType><ResourcePosition>1</ResourcePosition>\n'
                          b'        <Length><Value>7</Value><Measure>m</Measure></Length><NumberOfSeats>0</NumberOfSeats>')
        c.remember(xml, self.now)
        main = {r['label']: r['value'] for r in c.rows_for('C12345', self.day, self.now)}
        self.assertEqual(main['Carriages'], '2')

    def test_bad_messages_never_stop_it(self):
        c = self.consist()
        for junk in (b'', b'not xml', b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>', b'<Other/>', message(self.day, self.now, core='short')):
            c.remember(junk, self.now)
        self.assertEqual(len(c.STORE), 0)
        self.assertEqual(c.STATUS['messages'], 5)
        # 1.8.1: each one says why (the <Other/> message is a different message type, counted separately)
        self.assertEqual(c.STATUS['unreadableWhy'], {'empty': 1, 'not-xml': 1, 'defines-entities': 1, 'short-train-id': 1})
        self.assertEqual(c.STATUS['otherMessages'], 1)

    def test_reconnects_quickly_after_a_working_link_is_closed(self):
        # 1.11.3 (Rob 11 Dec 2026 16:50): the Marketplace closes the link about every 10 minutes; the log showed a
        # reconnection every 15 minutes (10 working + the full 5-minute wait)
        c = self.consist()
        clock = [1000.0]
        runs = [600, 600, 1, 1, 1, 1, 1, 1, 600]          # how long each link stays up before it is closed
        waits = []

        def session(path, today):
            clock[0] += runs[len(waits)]
            raise c.KafkaError('closed')

        def sleep(n):
            waits.append(n)
            clock[0] += n
            if len(waits) == len(runs):
                raise StopIteration

        real = (c.session, c.time.time, c.time.sleep, c.restore, c.save)
        c.session, c.time.time, c.time.sleep = session, lambda: clock[0], sleep
        c.restore, c.save = (lambda p: 0), (lambda *a, **k: None)
        try:
            with self.assertRaises(StopIteration):
                c.loop(Path(self.tmp.name), lambda: self.day)
        finally:
            c.session, c.time.time, c.time.sleep, c.restore, c.save = real
        self.assertEqual(waits, [5, 5, 30, 60, 120, 240, 300, 300, 5])   # working links: 5 s; quick failures back off as before

    def test_no_raw_messages_or_fault_notes_kept(self):
        # 1.11.2 (Rob 11 Dec 2026, Rail Data Marketplace notice of possible PII in this feed): reasons still counted,
        # but no raw message is written; old examples are deleted; stored fault notes are blanked, counts kept
        c = self.consist()
        c.SAMPLE_DIR = Path(self.tmp.name) / 'samples'
        for _ in range(7):
            c.remember(b'not xml', self.now)
        self.assertFalse(c.SAMPLE_DIR.exists())
        self.assertEqual(c.STATUS['unreadableWhy'].get('not-xml'), 7)
        c.SAMPLE_DIR.mkdir(parents=True)
        (c.SAMPLE_DIR / 'not-xml-1.xml').write_bytes(b'old example')
        c.forget_samples()
        self.assertFalse(c.SAMPLE_DIR.exists())
        c.remember(message(self.day, self.now), self.now)
        self.assertNotIn('Toilet', ''.join(c.STORE.values()))
        key = next(iter(c.STORE))
        info = json.loads(c.STORE[key])
        info['f'] = {u: [2, 'A name typed by staff'] for u in (info.get('f') or {'X1': 0})}
        c.STORE[key] = json.dumps(info)
        self.assertEqual(c.blank_fault_notes(), 1)
        self.assertNotIn('A name typed by staff', ''.join(c.STORE.values()))
        self.assertTrue(all(v[0] == 2 for v in json.loads(c.STORE[key])['f'].values()))
        self.assertEqual(c.blank_fault_notes(), 0)

    def test_message_with_no_units_clears_the_train(self):
        # 1.8.2: like the live type-9002 message for 2R72 on 9 Dec 2026 - the train named, no Allocation at all
        c = self.consist()
        c.remember(message(self.day, self.now), self.now)
        bare = message(self.day, self.now).split(b'<Allocation>')[0] + b'</PassengerTrainConsistMessage>'
        c.remember(bare, self.now)
        self.assertEqual(c.rows_for('C12345', self.day, self.now), [])
        self.assertEqual((c.STATUS['clearedNoUnits'], c.STATUS['unreadable']), (1, 0))

    def test_old_days_are_tidied(self):
        c = self.consist()
        c.remember(message('2026-01-01', self.now), self.now)
        c.remember(message(self.day, self.now), self.now)
        c.tidy(self.day)
        self.assertEqual(list(c.STORE), [f'C12345|{self.day}'])

    def test_record_batches(self):
        c = self.consist()
        data = batch(10, [b'one', b'two']) + batch(12, [b'three'], codec=1)
        got, nxt = c.records(data + data[:30], 11)                 # a cut-off last batch comes again next time
        self.assertEqual(got, [(11, b'two'), (12, b'three')])
        self.assertEqual(nxt, 13)

    def test_snappy_and_lz4(self):
        c = self.consist()
        # snappy: length 8, literal "abcd", copy 4 back 4  -> "abcdabcd"
        raw = bytes([8, (3 << 2) | 0]) + b'abcd' + bytes([((4 - 4) << 2) | 1, 4])
        self.assertEqual(c.snappy(raw), b'abcdabcd')
        framed = b'\x82SNAPPY\x00' + b'\0' * 8 + struct.pack('>i', len(raw)) + raw
        self.assertEqual(c.snappy(framed), b'abcdabcd')
        # lz4 frame: one block, literal "abc" then copy 6 from 3 back (overlapping), then last literal "z"
        block = bytes([(3 << 4) | 2]) + b'abc' + struct.pack('<H', 3) + bytes([1 << 4]) + b'z'
        frame = b'\x04\x22\x4d\x18' + bytes([0x60, 0x40, 0]) + struct.pack('<I', len(block)) + block + struct.pack('<I', 0)
        self.assertEqual(c.lz4_frame(frame), b'abcabcabcz')

    def run_against(self, highest):
        xml = message(self.day, self.now)
        fake = FakeMarketplace('prod-1033-Passenger-Train-Allocation-and-Consist-1_0',
                               {0: batch(0, [b'<Other/>']), 1: batch(1, [xml], codec=1)}, highest)
        c = self.consist(fake.port)
        threading.Thread(target=c.loop, args=(Path(self.tmp.name), lambda: self.day), daemon=True).start()
        for _ in range(100):
            if c.STORE:
                break
            time.sleep(0.05)
        self.assertIn(f'C12345|{self.day}', c.STORE)
        self.assertTrue(c.STATUS['connected'])
        self.assertEqual(c.OFFSETS[0], 2)
        self.assertEqual(c.STATUS['feedHolds'], {'0': 0})          # 1.9.2: reported (the pretend feed says 0 for both ends)
        self.assertIn(self.day, c.status()['trainsByDay'])
        return c, fake

    def test_reads_the_feed_newest_versions(self):
        c, fake = self.run_against(None)
        self.assertEqual(fake.fetches[0][0], 11)

    def test_reads_the_feed_oldest_versions_allowed(self):
        c, fake = self.run_against({3: 4, 2: 1, 1: 4, 36: 0, 17: 1, 18: 0})
        self.assertEqual(fake.fetches[0][0], 4)

    def test_place_is_kept_across_a_restart(self):
        c, _ = self.run_against(None)
        c.save(Path(self.tmp.name) / 'train-units.json', force=True)
        again = self.consist()
        self.assertEqual(again.restore(Path(self.tmp.name) / 'train-units.json'), 1)
        self.assertEqual(again.OFFSETS[0], 2)

    def test_wrong_login_is_reported(self):
        fake = FakeMarketplace('prod-1033-Passenger-Train-Allocation-and-Consist-1_0', {}, None, password='other')
        c = self.consist(fake.port, password='wrong')
        threading.Thread(target=c.loop, args=(Path(self.tmp.name), lambda: self.day), daemon=True).start()
        for _ in range(60):
            if c.STATUS['loginRefusals']:
                break
            time.sleep(0.05)
        self.assertEqual(c.STATUS['lastError'], 'login-refused')

    def test_engine_box_only_with_units(self):
        rail = load('rail_units_180', 'v4/engines/rail/rail_engine.py', {'TPA_RAIL_DATA_DIR': self.tmp.name})
        self.assertIsNotNone(rail.CONSIST)
        self.assertFalse(rail.CONSIST.CONFIGURED)
        rail.CONSIST.remember(message(self.day, self.now), self.now)
        rail.STATE['trains']['T1'] = {'headcode': '1D23', 'uid': 'C12345', 'day': self.day, 'toc': '', 'event': 'DEPARTURE',
                                      'station': 'Leeds', 'when': self.now - 60, 'variation': 'ON TIME', 'minutes': 0, 'lon': -1.5476, 'lat': 53.7954,
                                      'terminated': False}
        plain = [r['label'] for r in rail.details('rail:T1')['rows']]
        asked = [r['label'] for r in rail.details('rail:T1', True)['rows']]
        self.assertNotIn('Carriages', plain)
        self.assertIn('Carriages', asked)
        self.assertEqual([x for x in asked if x not in ('Carriages', 'Seats', 'Top speed', 'Units', 'Allocated') and not x.startswith(('Set ', 'Livery', 'Diagram', 'Recorded', 'Formation'))], plain)
        # 1.9.0: no timetable type known here, so the allocated classes are worth saying (just under where the type goes)
        self.assertIn({'label': 'Allocated', 'value': 'Class 156 + 150'}, rail.details('rail:T1', True)['rows'])
        # 1.9.0: the map gets the carriage count, and a unit number finds the train
        entity, _ = rail.train_entity('T1', rail.STATE['trains']['T1'], self.now)
        self.assertEqual(entity['cars'], 3)
        found = rail.unit_search('150 234')['results']
        self.assertEqual([(r['id'], r['label'], r['badge']) for r in found], [('rail:T1', '150234 on 1D23', 'Unit')])
        self.assertEqual(rail.unit_search('999999')['results'], [])
        self.assertEqual(rail.unit_search('Leeds')['results'], [])
        with rail.LOCK:
            st = rail.units_status()
        self.assertEqual(st['trainsOnMapWithCarriages'], 1)


if __name__ == '__main__':
    unittest.main()
