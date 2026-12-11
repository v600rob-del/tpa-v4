"""TPA train engine add-on 1.8.0: which units and carriages each train has (Rob 9 Dec 2026, 14:24-14:32: "number 4,
why not now?" ... "yes" to unfreezing trains for this job only; nothing on the main site until he approves).

Source: Rail Data Marketplace product "NWR Passenger Train Allocation and Consist" (Network Rail, from the train
companies' WebGemini allocations). Each message is about ONE train journey and lists, leg by leg, the units/sets
put on it and every vehicle in them (number, type, seats, top speed, livery, recorded faults). The train companies
keep it up to date, so it can be wrong after a late swap, and some companies (e.g. London Overground) don't send it.
The box therefore never claims more than "the train company's allocation".

Delivery is Kafka (SASL_SSL, PLAIN login) and each message is XML. Like every TPA engine this uses Python's own
standard library only: this file holds a small Kafka reader of its own (just what a reader needs: log in, find the
topic's partitions, ask where to start, fetch). No consumer group is joined: where we have got to is kept in our own
file on the server, so a restart carries on from there and a long gap is caught up from the feed's history.

Rob's choices (9 Dec 2026, tick boxes): in the box straight away: number of carriages, total seats, top speed.
Behind "More details": carriage by carriage, livery code, diagram number, recorded faults. (Unit numbers not ticked.)

1.11.2 (Rob 11 Dec 2026 15:54, after the Rail Data Marketplace notice "Inclusion of potential PII" for this feed's
archive): the train company's typed fault notes are no longer kept or shown - only HOW MANY faults are recorded; no
raw example messages are saved any more (the old ones are deleted when the engine starts); fault notes already
stored are blanked on start.

Login: TPA_RDM_CONSIST_USER / TPA_RDM_CONSIST_PASSWORD (typed in with sudo tpa-setup); never logged or returned.
Without them this file does nothing at all.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import re
import shutil
import socket
import ssl
import struct
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

VERSION = '1.9.3'   # 1.9.3 (Rob 10 Dec 2026, 1K14): a unit listed stretch by stretch stays on at the stops between; 1.9.2 (Rob 20:26): start points asked of each part's own server; how much the feed holds; 1.9.1 (9 Dec 2026, real 1J41 message): units combined by time, splits/joins, no ZZ/design codes; 1.9.0 (Rob 9 Dec 2026, Group A): unit numbers, allocated class, find a unit, carriage strip, history; 1.8.2 (9 Dec 2026): a message listing no units clears that train (type 9002); 1.8.1 (9 Dec 2026, first live run: 115 of 1133 unreadable): say WHY, keep a few examples
BROKER = (os.environ.get('TPA_RAIL_CONSIST_BROKER') or 'pkc-z3p1v0.europe-west2.gcp.confluent.cloud:9092').strip()
TOPIC = (os.environ.get('TPA_RAIL_CONSIST_TOPIC') or 'prod-1033-Passenger-Train-Allocation-and-Consist-1_0').strip()
USER = (os.environ.get('TPA_RDM_CONSIST_USER') or '').strip()
PASSWORD = os.environ.get('TPA_RDM_CONSIST_PASSWORD') or ''
GROUP = (os.environ.get('TPA_RDM_CONSIST_GROUP') or '').strip()   # kept for later: we read without joining a group
CONFIGURED = bool(USER and PASSWORD)
CLIENT_ID = 'tpa-train-units'
# Test hook (like the engine's other ones): only this PC may stand in for the Marketplace, without TLS.
_t_kafka = os.environ.get('TPA_RAIL_TEST_KAFKA', '').strip()
if _t_kafka and not re.fullmatch(r'127\.0\.0\.1:\d{2,5}', _t_kafka):
    raise SystemExit('TPA_RAIL_TEST_KAFKA must be 127.0.0.1:port')
if _t_kafka:
    BROKER = _t_kafka
USE_TLS = not _t_kafka

FIRST_START_LOOKBACK = 30 * 3600   # a first start reads the last 30 hours (allocations are often sent the day before)
KEEP_DAYS = (-1, 0, 1)             # run dates kept: yesterday, today, tomorrow
MAX_TRAINS = 80000
MAX_MESSAGE = 4_000_000            # one message (the feed's biggest, with many faults, are about 1-2 MB)
MAX_UNPACKED = 64_000_000          # one record batch once unpacked
SAVE_EVERY = 60

LOCK = threading.Lock()
STORE = {}          # 'UID|YYYY-MM-DD' -> compact JSON text (decoded only when someone opens that train's box)
OFFSETS = {}        # partition -> next offset to read
STATUS = {'connected': False, 'lastError': '' if CONFIGURED else 'not-set-up', 'messages': 0, 'trainsUpdated': 0,
          'deleted': 0, 'otherMessages': 0, 'unreadable': 0, 'skippedCompression': '', 'lastMessageAt': 0.0,
          'partitions': 0, 'kb': 0, 'savedAt': 0.0, 'restored': 0, 'loginRefusals': 0, 'unreadableWhy': {}, 'feedHolds': {}, 'feedHoldsAt': 0.0,
          'clearedNoUnits': 0}


class KafkaError(Exception):
    pass


class LoginRefused(KafkaError):
    pass


class Bad(Exception):
    """1.8.1: a message we could not use, with the reason (counted in status: unreadableWhy)."""


SAMPLE_DIR = None       # 1.8.1: set by loop(): <data>/train-units-samples, up to 5 examples per reason
SAMPLES_PER_REASON = 5
UNITS = {}              # 1.9.0: unit number -> 'UID|YYYY-MM-DD' of the train it was last allocated to ("find a unit")
BRIEF = {}              # 1.9.0: 'UID|day' -> (stored text, brief) so the map's 10-second rounds don't re-read every train
HISTORY_DIR = None      # 1.9.0: set by loop(): <data>/train-units-history, one small file per day, kept HISTORY_DAYS
HISTORY_AT = [0.0]
WORKED_SECONDS = 120     # 1.11.3: a link this old when it closed had been working
WORKED_RETRY = 5
HISTORY_DAYS = 21       # (for the short-formed warning and rail Spotlight: what is usual needs a week or two of days)


# ------------------------------------------------------------------ small Kafka reader (standard library only)
class Out:
    """Builds a Kafka request body."""
    def __init__(self):
        self.b = bytearray()

    def i8(self, v): self.b += struct.pack('>b', v); return self
    def i16(self, v): self.b += struct.pack('>h', v); return self
    def i32(self, v): self.b += struct.pack('>i', v); return self
    def i64(self, v): self.b += struct.pack('>q', v); return self

    def s(self, v):
        raw = v.encode('utf-8')
        return self.i16(len(raw))._raw(raw)

    def by(self, v):
        return self.i32(len(v))._raw(v)

    def _raw(self, v):
        self.b += v
        return self


class In:
    """Reads a Kafka response body."""
    def __init__(self, data: bytes, pos: int = 0):
        self.d, self.p = data, pos

    def _take(self, n):
        if self.p + n > len(self.d):
            raise KafkaError('short-reply')
        v = self.d[self.p:self.p + n]
        self.p += n
        return v

    def i8(self): return struct.unpack('>b', self._take(1))[0]
    def i16(self): return struct.unpack('>h', self._take(2))[0]
    def i32(self): return struct.unpack('>i', self._take(4))[0]
    def i64(self): return struct.unpack('>q', self._take(8))[0]

    def s(self):
        n = self.i16()
        return None if n < 0 else self._take(n).decode('utf-8', 'replace')

    def by(self):
        n = self.i32()
        return None if n < 0 else self._take(n)

    def ints(self):
        return [self.i32() for _ in range(max(0, self.i32()))]


def varint(data: bytes, pos: int):
    """Kafka's zig-zag variable-length number -> (value, next position)."""
    shift = result = 0
    while True:
        if pos >= len(data):
            raise KafkaError('short-record')
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return (result >> 1) ^ -(result & 1), pos
        shift += 7
        if shift > 63:
            raise KafkaError('bad-varint')


def snappy_raw(src: bytes) -> bytes:
    pos = shift = size = 0
    while True:
        b = src[pos]
        pos += 1
        size |= (b & 0x7F) << shift
        if b < 0x80:
            break
        shift += 7
    if size > MAX_UNPACKED:
        raise KafkaError('too-big')
    out = bytearray()
    while pos < len(src):
        tag = src[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            n = tag >> 2
            if n >= 60:
                extra = n - 59
                n = int.from_bytes(src[pos:pos + extra], 'little')
                pos += extra
            n += 1
            out += src[pos:pos + n]
            pos += n
            continue
        if kind == 1:
            n, off = ((tag >> 2) & 7) + 4, ((tag >> 5) << 8) | src[pos]
            pos += 1
        elif kind == 2:
            n, off = (tag >> 2) + 1, int.from_bytes(src[pos:pos + 2], 'little')
            pos += 2
        else:
            n, off = (tag >> 2) + 1, int.from_bytes(src[pos:pos + 4], 'little')
            pos += 4
        _copy_back(out, off, n)
    if len(out) != size:
        raise KafkaError('bad-snappy')
    return bytes(out)


def _copy_back(out: bytearray, off: int, n: int) -> None:
    if off <= 0 or off > len(out):
        raise KafkaError('bad-match')
    if off >= n:
        start = len(out) - off
        out += out[start:start + n]
    else:                       # overlapping copy (repeats a short pattern)
        for _ in range(n):
            out.append(out[-off])
    if len(out) > MAX_UNPACKED:
        raise KafkaError('too-big')


def snappy(src: bytes) -> bytes:
    """Kafka's Java clients frame snappy in blocks (the 'xerial' wrapper); others send it plain."""
    if src[:8] != b'\x82SNAPPY\x00':
        return snappy_raw(src)
    pos, out = 16, bytearray()
    while pos + 4 <= len(src):
        n = struct.unpack('>i', src[pos:pos + 4])[0]
        pos += 4
        out += snappy_raw(src[pos:pos + n])
        pos += n
        if len(out) > MAX_UNPACKED:
            raise KafkaError('too-big')
    return bytes(out)


def lz4_frame(src: bytes) -> bytes:
    if src[:4] != b'\x04\x22\x4d\x18':
        raise KafkaError('bad-lz4')
    flg = src[4]
    pos = 6 + (8 if flg & 0x08 else 0) + (4 if flg & 0x01 else 0) + 1
    out = bytearray()
    while pos + 4 <= len(src):
        n = struct.unpack('<I', src[pos:pos + 4])[0]
        pos += 4
        if n == 0:
            break
        size = n & 0x7FFFFFFF
        block = src[pos:pos + size]
        pos += size + (4 if flg & 0x10 else 0)
        if n & 0x80000000:
            out += block
        else:
            _lz4_block(block, out)
        if len(out) > MAX_UNPACKED:
            raise KafkaError('too-big')
    return bytes(out)


def _lz4_block(src: bytes, out: bytearray) -> None:
    pos, end = 0, len(src)
    while pos < end:
        token = src[pos]
        pos += 1
        n = token >> 4
        if n == 15:
            while True:
                b = src[pos]
                pos += 1
                n += b
                if b != 255:
                    break
        out += src[pos:pos + n]
        pos += n
        if pos >= end:
            return
        off = src[pos] | (src[pos + 1] << 8)
        pos += 2
        m = token & 15
        if m == 15:
            while True:
                b = src[pos]
                pos += 1
                m += b
                if b != 255:
                    break
        _copy_back(out, off, m + 4)


def unpack(codec: int, data: bytes) -> bytes:
    if codec == 0:
        return data
    if codec == 1:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            out = f.read(MAX_UNPACKED + 1)
        if len(out) > MAX_UNPACKED:
            raise KafkaError('too-big')
        return out
    if codec == 2:
        return snappy(data)
    if codec == 3:
        return lz4_frame(data)
    if codec == 4:
        try:                      # Python 3.14 has zstd built in; the server's 3.12 does not
            from compression import zstd   # type: ignore
            return zstd.decompress(data)
        except ImportError:
            raise KafkaError('zstd') from None
    raise KafkaError(f'codec-{codec}')


def records(data: bytes, want_from: int):
    """Messages in a fetched record set -> (list of (offset, value), next offset to ask for).
    The last batch may be cut short by the broker: that is normal, it comes again next time."""
    pos, out, nxt = 0, [], want_from
    while pos + 61 <= len(data):
        base, length = struct.unpack('>qi', data[pos:pos + 12])
        if length <= 0 or pos + 12 + length > len(data):
            break
        magic = data[pos + 16]
        attrs = struct.unpack('>h', data[pos + 21:pos + 23])[0]
        last_delta = struct.unpack('>i', data[pos + 23:pos + 27])[0]
        count = struct.unpack('>i', data[pos + 57:pos + 61])[0]
        body = data[pos + 61:pos + 12 + length]
        pos += 12 + length
        nxt = max(nxt, base + last_delta + 1)
        if magic != 2:            # a very old message format: never expected from this feed, so note it and move on
            with LOCK:
                STATUS['skippedCompression'] = f'old-format-{magic}'
            continue
        if attrs & 0x20:          # a transaction marker, not a message
            continue
        try:
            raw = unpack(attrs & 7, body)
        except KafkaError as exc:
            if str(exc) == 'zstd' or str(exc).startswith('codec-'):
                with LOCK:
                    STATUS['skippedCompression'] = str(exc)
                continue
            with LOCK:
                STATUS['unreadable'] += 1
            continue
        except Exception:         # a damaged batch is skipped, never allowed to stop the reader
            with LOCK:
                STATUS['unreadable'] += 1
            continue
        try:
            p = 0
            for _ in range(max(0, count)):
                size, p = varint(raw, p)
                end = p + size
                p += 1                                # attributes
                _, p = varint(raw, p)                 # timestamp delta
                delta, p = varint(raw, p)
                klen, p = varint(raw, p)
                p += max(0, klen)
                vlen, p = varint(raw, p)
                value = raw[p:p + vlen] if vlen >= 0 else b''
                p = end
                if base + delta >= want_from:
                    out.append((base + delta, value))
        except (KafkaError, IndexError):
            with LOCK:
                STATUS['unreadable'] += 1
    return out, nxt


class Broker:
    """One connection to one Kafka server, logged in."""
    def __init__(self, host: str, port: int, versions: dict | None = None):
        self.host, self.port, self.corr = host, port, 0
        raw = socket.create_connection((host, port), timeout=40)
        if USE_TLS:
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        self.sock = raw
        try:
            self.v = versions or self._versions()
            if USER:
                self._login()
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def call(self, key: int, version: int, body: Out) -> In:
        self.corr = (self.corr + 1) & 0x7FFFFFFF
        cid = CLIENT_ID.encode()
        head = struct.pack('>hhih', key, version, self.corr, len(cid)) + cid
        msg = head + bytes(body.b)
        self.sock.sendall(struct.pack('>i', len(msg)) + msg)
        size = struct.unpack('>i', self._exact(4))[0]
        if size < 4 or size > 64_000_000:
            raise KafkaError('bad-size')
        data = self._exact(size)
        if struct.unpack('>i', data[:4])[0] != self.corr:
            raise KafkaError('out-of-step')
        with LOCK:
            STATUS['kb'] += size // 1024
        return In(data, 4)

    def _exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(min(1 << 20, n - len(buf)))
            if not chunk:
                raise KafkaError('closed')
            buf += chunk
        return bytes(buf)

    def _versions(self) -> dict:
        r = self.call(18, 0, Out())
        r.i16()
        return {r.i16(): (r.i16(), r.i16()) for _ in range(max(0, r.i32()))}

    def pick(self, key: int, lowest: int, highest: int) -> int:
        lo, hi = self.v.get(key, (0, -1))
        best = min(hi, highest)
        if best < max(lo, lowest):
            raise KafkaError(f'no-common-version-{key}')
        return best

    def _login(self) -> None:
        r = self.call(17, 1, Out().s('PLAIN'))
        if r.i16() != 0:
            raise KafkaError('login-method-refused')
        v = self.pick(36, 0, 1)
        r = self.call(36, v, Out().by(b'\0' + USER.encode() + b'\0' + PASSWORD.encode()))
        if r.i16() != 0:
            raise LoginRefused('login-refused')

    # -- topic layout: partition -> (leader host, port)
    def metadata(self, topic: str):
        v = self.pick(3, 4, 8)
        body = Out().i32(1).s(topic).i8(0)
        if v >= 8:
            body.i8(0).i8(0)
        r = self.call(3, v, body)
        r.i32()
        brokers = {}
        for _ in range(r.i32()):
            node, host, port = r.i32(), r.s(), r.i32()
            r.s()
            brokers[node] = (host, port)
        r.s(); r.i32()
        parts = {}
        for _ in range(r.i32()):
            err, name = r.i16(), r.s()
            r.i8()
            for _ in range(r.i32()):
                perr, index, leader = r.i16(), r.i32(), r.i32()
                if v >= 7:
                    r.i32()
                r.ints(); r.ints()
                if v >= 5:
                    r.ints()
                if name == topic and perr == 0 and leader in brokers:
                    parts[index] = brokers[leader]
            if v >= 8:
                r.i32()
            if name == topic and err:
                raise KafkaError({29: 'not-allowed-to-read-topic', 3: 'topic-not-found'}.get(err, f'topic-error-{err}'))
        return parts

    def offsets(self, topic: str, parts: list, when: int) -> dict:
        """when: -2 = oldest kept, -1 = newest, else ms since 1970 (first message at or after then)."""
        v = self.pick(2, 1, 5)
        body = Out().i32(-1)
        if v >= 2:
            body.i8(0)
        body.i32(1).s(topic).i32(len(parts))
        for p in parts:
            body.i32(p)
            if v >= 4:
                body.i32(-1)
            body.i64(when)
        r = self.call(2, v, body)
        if v >= 2:
            r.i32()
        out = {}
        for _ in range(r.i32()):
            r.s()
            for _ in range(r.i32()):
                p, err = r.i32(), r.i16()
                r.i64()
                off = r.i64()
                if v >= 4:
                    r.i32()
                if err == 0:
                    out[p] = off
        return out

    def fetch(self, topic: str, want: dict, wait_ms: int = 5000) -> dict:
        """want: partition -> offset. Returns partition -> (error, record bytes)."""
        v = self.pick(1, 4, 11)
        body = Out().i32(-1).i32(wait_ms).i32(1).i32(16_000_000).i8(0)
        if v >= 7:
            body.i32(0).i32(-1)
        body.i32(1).s(topic).i32(len(want))
        for p, off in want.items():
            body.i32(p)
            if v >= 9:
                body.i32(-1)
            body.i64(off)
            if v >= 5:
                body.i64(-1)
            body.i32(8_000_000)
        if v >= 7:
            body.i32(0)
        if v >= 11:
            body.s('')
        r = self.call(1, v, body)
        r.i32()
        if v >= 7:
            err = r.i16()
            r.i32()
            if err:
                raise KafkaError(f'fetch-error-{err}')
        out = {}
        for _ in range(r.i32()):
            r.s()
            for _ in range(r.i32()):
                p, err = r.i32(), r.i16()
                r.i64(); r.i64()
                if v >= 5:
                    r.i64()
                n = r.i32()
                for _ in range(max(0, n)):
                    r.i64(); r.i64()
                if v >= 11:
                    r.i32()
                out[p] = (err, r.by() or b'')
        return out


# ------------------------------------------------------------------ the messages themselves
def _local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1]


def _kids(e, name: str):
    return [c for c in e if _local(c.tag) == name]


def _text(e, name: str) -> str:
    for c in e:
        if _local(c.tag) == name:
            return (c.text or '').strip()
    return ''


def _int(text: str) -> int:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def uk_time(text: str) -> float:
    """'2026-12-09T14:05:00' (UK clock time, as the feed sends it) or with an offset -> seconds since 1970."""
    if not text:
        return 0.0
    try:
        d = datetime.fromisoformat(text.strip().replace('Z', '+00:00'))
    except ValueError:
        return 0.0
    if d.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo
            d = d.replace(tzinfo=ZoneInfo('Europe/London'))
        except Exception:
            pass
    return d.timestamp()


def is_power_car(fleet: str, kind: str, specific: str, seats: int, length_m: float) -> bool:
    """A locomotive or power car is not a carriage (e.g. the short power pack in the middle of a Class 755)."""
    kind, specific = kind.lower(), specific.lower()
    if 'power' in kind or 'power' in specific:
        return True
    if seats == 0 and (kind in ('l', 'loco', 'locomotive') or specific in ('pc', 'pp', 'pwr', 'powercar', 'power-car')):
        return True
    return fleet[:3] in ('755', '756') and seats == 0 and 0 < length_m < 10


def parse(value: bytes):
    """One feed message -> ('set', key, compact) / ('delete', key, None) / None (not ours / not readable)."""
    if not value:
        raise Bad('empty')
    if len(value) > MAX_MESSAGE:
        raise Bad('too-big')
    head = value[:2000]
    if b'<!DOCTYPE' in head or b'<!ENTITY' in value:      # never expand anything a message tries to define
        raise Bad('defines-entities')
    try:
        root = ET.fromstring(value)
    except ET.ParseError:
        raise Bad('not-xml') from None
    if _local(root.tag) != 'PassengerTrainConsistMessage':
        return 'other'
    ids = []
    for toi in _kids(root, 'TrainOperationalIdentification'):
        ids += _kids(toi, 'TransportOperationalIdentifiers')
    ids.sort(key=lambda e: _text(e, 'ObjectType') != 'TR')       # the train's own ID first
    core = _text(ids[0], 'Core') if ids else ''
    start = _text(ids[0], 'StartDate') if ids else ''
    if not ids:
        raise Bad('no-train-id')
    if len(core) < 10:
        raise Bad('short-train-id')
    uid, headcode = core[4:10], core[0:4]
    allocations = _kids(root, 'Allocation')
    day = ''
    for a in allocations:
        t = _text(a, 'TrainOriginDateTime')
        if re.match(r'\d{4}-\d{2}-\d{2}', t):
            day = t[:10]
            break
    day = day or start[:10]
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise Bad('no-date')
    key = f'{uid}|{day}'
    if _text(root, 'MessageStatus') == '3':       # the train company withdrew this train's allocation
        return ('delete', key, None)
    if not allocations:
        # 1.8.2 (first live run: 123 of these, message type 9002): the train is named but no units are listed. Each
        # message is the whole current picture for its train, so it now has nothing allocated: forget what we had,
        # so a box never shows units that have been taken off. (Worst case: no carriage line, never a wrong one.)
        return ('clear', key, None)
    # 1.9.1 (first real multi-unit message, 1J41 Leeds-Manchester Victoria, 9 Dec 2026): each Allocation is ONE unit
    # over its own stretch (195008 ran Leeds-Bradford Interchange only, the other unit all the way), so they are kept
    # one by one and combined by time - never grouped as if each stretch were the whole train.
    # Each kept as [start, end, diagram, position, fleet, carriages, unit, from place, to place] (places as TIPLOCs).
    allocs, faults = [], {}
    for a in allocations:
        for g in _kids(a, 'ResourceGroup')[:1]:
            fleet = _text(g, 'FleetId')
            cars = []
            for veh in sorted(_kids(g, 'Vehicle'), key=lambda x: _int(_text(x, 'ResourcePosition'))):
                vid, specific, kind = _text(veh, 'VehicleId'), _text(veh, 'SpecificType'), _text(veh, 'TypeOfVehicle')
                seats, speed = _int(_text(veh, 'NumberOfSeats')), _int(_text(veh, 'MaximumSpeed'))
                length = 0.0
                for ln in _kids(veh, 'Length')[:1]:
                    unit = _text(ln, 'Measure').lower()
                    length = _int(_text(ln, 'Value')) / (1000.0 if unit == 'mm' else 1.0)
                power = is_power_car(fleet, kind, specific, seats, length)
                # 1.9.1: only everyday carriage codes (DMS, DMSL, TS...) - design codes like DV2240A mean nothing to people
                plain = specific if re.fullmatch(r'[A-Z]{2,6}', specific or '') else ''
                livery = _text(veh, 'Livery')[:4]
                cars.append([vid[:12], plain, seats, speed, '' if livery.upper() == 'ZZ' else livery, 1 if power else 0])
                found = [_text(d, 'DefectDescription') for d in _kids(veh, 'Defect')]
                if found and vid:
                    faults[vid[:12]] = [len(found), '']      # 1.11.2: the count only, never the typed note (possible PII)
            if _text(a, 'Reversed').upper() == 'Y':
                cars.reverse()
            allocs.append([uk_time(_text(a, 'AllocationOriginDateTime')), uk_time(_text(a, 'AllocationDestinationDateTime')),
                           _text(a, 'DiagramNo')[:8], _int(_text(a, 'ResourceGroupPosition')), fleet[:8], cars,
                           _text(g, 'ResourceGroupId')[:10], _place(a, 'AllocationOriginLocation'),
                           _place(a, 'AllocationDestinationLocation')])
    if not allocs:
        raise Bad('no-vehicles')
    allocs.sort(key=lambda x: (x[0], x[3]))
    first = allocations[0]
    return ('set', key, json.dumps({'v': 2, 'h': headcode, 'al': allocs, 'f': faults, 'o': _place(first, 'TrainOriginLocation'),
                                    'd': _place(first, 'TrainDestLocation')}, separators=(',', ':')))


def _place(e, name: str) -> str:
    """1.9.1: a location's TIPLOC (e.g. LEEDS, BRADIN), as the timetable names places."""
    for loc in _kids(e, name)[:1]:
        for sub in _kids(loc, 'LocationSubsidiaryIdentification')[:1]:
            return _text(sub, 'LocationSubsidiaryCode').upper()[:8]
    return ''


def remember(value: bytes, now: float) -> None:
    why = ''
    try:
        got = parse(value)
    except Bad as exc:
        got, why = None, str(exc)
    except Exception as exc:        # a message we can't read is counted, never allowed to stop the reader
        got, why = None, 'error-' + type(exc).__name__
    if why:
        keep_sample(why, value)
    elif isinstance(got, tuple) and got[0] == 'set':     # 1.9.0: a few complete examples, for "where it splits"
        al = _allocs(json.loads(got[2]))
        if len({(x[0], x[1]) for x in al}) > 1:
            keep_sample('several-legs', value)
        if len({x[6] for x in al}) > 1:
            keep_sample('joined-sets', value)
    with LOCK:
        STATUS['messages'] += 1
        STATUS['lastMessageAt'] = now
        if got == 'other':
            STATUS['otherMessages'] += 1
        elif got is None:
            STATUS['unreadable'] += 1
            STATUS['unreadableWhy'][why] = STATUS['unreadableWhy'].get(why, 0) + 1
        elif got[0] == 'delete':
            STORE.pop(got[1], None)
            STATUS['deleted'] += 1
        elif got[0] == 'clear':
            STORE.pop(got[1], None)
            STATUS['clearedNoUnits'] += 1
        else:
            STORE.pop(got[1], None)            # re-inserted at the end: newest last, oldest trimmed first
            STORE[got[1]] = got[2]
            STATUS['trainsUpdated'] += 1
            _index_units(got[1], got[2])
            if len(STORE) > MAX_TRAINS:
                for k in list(STORE)[:len(STORE) - MAX_TRAINS]:
                    STORE.pop(k, None)


def keep_sample(why: str, value: bytes) -> None:
    """1.8.1: kept the first few examples of each reason on the server. 1.11.2 (Rob 11 Dec 2026, the Marketplace's
    possible-PII notice): raw messages are never saved any more; the reasons are still counted (STATUS)."""
    return


def forget_samples() -> None:
    """1.11.2: delete the raw example messages saved by earlier versions (Rob 11 Dec 2026: "Delete the raw samples")."""
    if SAMPLE_DIR is not None:
        shutil.rmtree(SAMPLE_DIR, ignore_errors=True)


def blank_fault_notes() -> int:
    """1.11.2: fault notes stored by earlier versions are blanked (the counts stay). Returns how many trains changed."""
    changed = 0
    with LOCK:
        for k, v in list(STORE.items()):
            try:
                info = json.loads(v)
            except ValueError:
                continue
            f = info.get('f') if isinstance(info, dict) else None
            if isinstance(f, dict) and any(isinstance(x, list) and len(x) > 1 and x[1] for x in f.values()):
                info['f'] = {u: [x[0] if isinstance(x, list) and x else 0, ''] for u, x in f.items()}
                STORE[k] = json.dumps(info, separators=(',', ':'))
                changed += 1
    return changed


def _allocs(info: dict) -> list:
    """1.9.1: the train's allocations, one per unit and stretch. Trains saved by 1.8/1.9.0 (grouped as legs) are read as
    one allocation per set over that leg, so nothing already collected is lost."""
    if info.get('v') == 2:
        return info.get('al') or []
    out = []
    for lg in info.get('legs') or []:
        for n, st in enumerate(lg[3], 1):
            out.append([lg[0], lg[1], lg[2], n, st[0], st[1], st[2] if len(st) > 2 else '', '', ''])
    return out


SAME_UNIT_GAP = 3600     # 1.9.3: a unit listed again on the same train within this long never left it


def _plan(info: dict) -> list:
    """1.9.3 (Rob 10 Dec 2026, 1K14 Hull-Liverpool): some companies list the same unit stretch by stretch (Hull-Leeds
    10:57, Leeds 11:00-Huddersfield...). Those gaps are the train standing at a station, not the unit leaving it, so each
    stretch is held until the same unit's next one starts. A unit that is not listed again really does come off."""
    al = [list(x) for x in _allocs(info)]
    for x in al:
        if x[6]:
            nxt = min((y[0] for y in al if y[6] == x[6] and y[0] >= x[1]), default=None)
            if nxt is not None and nxt - x[1] <= SAME_UNIT_GAP:
                x[1] = nxt
    return al


def _formation(al: list, now: float) -> list:
    """1.9.1: the units on the train at 'now', in order: every allocation whose stretch covers now. Before it starts:
    what it starts with; after it ends: what it ended with."""
    on = [x for x in al if x[0] <= now < x[1]]        # a stretch ends as the next begins (never counted twice)
    if not on:
        later = [x for x in al if x[0] > now]
        if later:
            first = min(x[0] for x in later)
            on = [x for x in later if x[0] == first]
        elif al:
            last = max(x[1] for x in al)
            on = [x for x in al if x[1] == last]
    seen, out = set(), []
    for x in sorted(on, key=lambda x: x[3]):
        if x[6] and x[6] in seen:                      # the same unit once, however the stretches overlap
            continue
        seen.add(x[6])
        out.append(x)
    return out


def _index_units(key: str, text: str) -> None:
    """1.9.0: remember which train each unit is on (called with LOCK held)."""
    try:
        for x in _allocs(json.loads(text)):
            if x[6]:
                UNITS[x[6].replace(' ', '').upper()] = key
    except (ValueError, TypeError, IndexError):
        pass


def find_unit(unit: str):
    """1.9.0: 'UID|day' of the train a unit is allocated to (its newest allocation), or None."""
    unit = re.sub(r'[^0-9A-Za-z]', '', unit or '').upper()
    with LOCK:
        key = UNITS.get(unit)
        text = STORE.get(key) if key else None
    if not text:
        return None
    if any(x[6].replace(' ', '').upper() == unit for x in _allocs(json.loads(text))):
        return key
    return None


def _count(cars: list) -> int:
    seated = [c for c in cars if c[2] > 0]
    return len(seated) if seated else len([c for c in cars if not c[5]])


def brief(uid: str, day: str, now: float):
    """1.9.0: for the map and the box - {'cars', 'classes', 'units'} for the formation it has now, or None."""
    if not uid:
        return None
    key = f'{uid}|{day}'
    text = STORE.get(key)
    if not text:
        return None
    hit = BRIEF.get(key)
    if hit and hit[0] is text and hit[2] <= now < hit[3]:
        return hit[1]
    al = _plan(json.loads(text))
    if not al:
        return None
    on = _formation(al, now)
    out = {'cars': _count([c for x in on for c in x[5]]),
           'classes': list(dict.fromkeys(x[4].split('/')[0][:3] for x in on if x[4])),
           'units': [x[6] for x in on if x[6]]}
    if len(BRIEF) > 20000:
        BRIEF.clear()
    edges = sorted({x[0] for x in al} | {x[1] for x in al})       # the formation can only change at these times
    BRIEF[key] = (text, out, max([e for e in edges if e <= now], default=0.0),
                  min([e for e in edges if e > now], default=float('inf')))
    return out


def save_history(today: str) -> None:
    """1.9.0: one small file per day - train -> [headcode, carriages, classes, units] (its longest formation) - for the
    short-formed warning and rail Spotlight, which need to know what is usual. Rewritten for yesterday/today/tomorrow;
    older days are left as they were last written, and removed after HISTORY_DAYS."""
    if HISTORY_DIR is None:
        return
    with LOCK:
        items = list(STORE.items())
    days = {}
    for key, text in items:
        try:
            info = json.loads(text)
            al = _plan(info)
            if not al:
                continue
            moments = sorted({x[0] for x in al})
            on = max((_formation(al, t) for t in moments), key=lambda f: _count([c for x in f for c in x[5]]))
            days.setdefault(key[-10:], {})[key[:6]] = [info.get('h', ''), _count([c for x in on for c in x[5]]),
                                                     [x[4] for x in on], [x[6] for x in on if x[6]]]
        except (ValueError, TypeError, IndexError, KeyError):
            continue
    try:
        HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        for day, trains in days.items():
            tmp = HISTORY_DIR / f'{day}.tmp'
            tmp.write_text(json.dumps(trains, separators=(',', ':')), encoding='utf-8')
            tmp.replace(HISTORY_DIR / f'{day}.json')
        cutoff = (datetime.strptime(today, '%Y-%m-%d') - timedelta(days=HISTORY_DAYS)).strftime('%Y-%m-%d')
        for f in HISTORY_DIR.glob('*.json'):
            if f.stem < cutoff:
                f.unlink()
    except OSError:
        pass


def tidy(today: str) -> None:
    """Keep only yesterday's, today's and tomorrow's trains."""
    d = datetime.strptime(today, '%Y-%m-%d')
    keep = {(d + timedelta(days=n)).strftime('%Y-%m-%d') for n in KEEP_DAYS}
    with LOCK:
        for k in [k for k in STORE if k[-10:] not in keep]:
            STORE.pop(k, None)
        for u in [u for u, k in UNITS.items() if k not in STORE]:
            UNITS.pop(u, None)


def known(uid: str, day: str) -> bool:
    return bool(uid) and f'{uid}|{day}' in STORE


def _clock(ts: float) -> str:
    """UK clock time (the server itself runs on UTC)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ts, ZoneInfo('Europe/London')).strftime('%H:%M')
    except Exception:
        return time.strftime('%H:%M', time.gmtime(ts))


def rows_for(uid: str, day: str, now: float, place=None) -> list:
    """The box lines for one train (empty if the feed hasn't told us about it). place(tiploc) -> a station name, or ''."""
    if not uid:
        return []
    with LOCK:
        text = STORE.get(f'{uid}|{day}')
    if not text:
        return []
    info = json.loads(text)
    al = _plan(info)
    if not al:
        return []
    on = _formation(al, now)                                  # 1.9.1: every unit on it now (not one stretch at a time)
    cars = [c for x in on for c in x[5]]
    if not cars:
        return []
    rows = []
    name = place or (lambda code: '')

    def add(label, value, more=False):
        if value not in ('', None):
            rows.append({'label': label, 'value': str(value)[:120], **({'more': True} if more else {})})
    add('Carriages', _count(cars) or '')
    add('Seats', sum(c[2] for c in cars) or '')
    speeds = [c[3] for c in cars if c[3] > 0]
    add('Top speed', f'{min(speeds)} mph' if speeds else '')
    # 1.9.1 (Rob: "where it splits"): units that come off or join part way, with the place, from the train company's plan
    start_at, end_at = min(x[0] for x in al), max(x[1] for x in al)
    changes = set()                                           # 1.9.3: in time order, each said once
    for x in al:
        n = _count(x[5])
        what = f"{n} carriage{'s' if n != 1 else ''}" + (f' (unit {x[6]})' if x[6] else '')
        same = [y for y in al if y is not x and x[6] and y[6] == x[6]]
        stays = any(y[0] <= x[1] < y[1] for y in same)         # 1.9.3: its next stretch carries straight on
        was_on = any(y[0] < x[0] <= y[1] for y in same)
        if x[1] < end_at and not stays and x[8] and x[8] != info.get('d'):
            where = name(x[8])
            if where:
                changes.add((x[1], 'Splits', f"At {where} ({_clock(x[1])}): {what} come off"[:120]))
        if x[0] > start_at and not was_on and x[7] and x[7] != info.get('o'):
            where = name(x[7])
            if where:
                changes.add((x[0], 'Joins', f"At {where} ({_clock(x[0])}): {what} join"[:120]))
    for _, label, value in sorted(changes, key=lambda c: (c[0], c[1] == 'Joins', c[2])):
        add(label, value)
    add('Units', ' + '.join(x[6] for x in on if x[6]), True)      # 1.9.0 (Rob: unit numbers)
    for n, x in enumerate(on, 1):
        line = ' · '.join(f'{c[0]} {c[1]}'.strip() for c in x[5] if c[0] or c[1])
        label = f'Set {n} carriages' if len(on) > 1 else 'Carriages in order'
        while line:
            add(label, line[:120], True)
            line = line[120:].lstrip(' ·')
    add('Livery code', ', '.join(dict.fromkeys(c[4] for c in cars if c[4] and c[4].upper() != 'ZZ')), True)
    add('Diagram', ', '.join(dict.fromkeys(x[2] for x in on if x[2])), True)
    faults = info.get('f') or {}
    mine = [faults[c[0]] for c in cars if c[0] in faults]
    if mine:
        total = sum(f[0] for f in mine)
        add('Recorded faults', f'{total}', True)     # 1.11.2: how many only, never the typed note
    add('Formation from', "The train company's allocation (can change on the day)", True)
    return rows


# ------------------------------------------------------------------ keeping our place, and the reading loop
def save(path: Path, force: bool = False) -> None:
    now = time.time()
    if not force and now - STATUS['savedAt'] < SAVE_EVERY:
        return
    with LOCK:
        data = {'version': VERSION, 'topic': TOPIC, 'savedAt': now, 'offsets': dict(OFFSETS), 'trains': dict(STORE)}
        STATUS['savedAt'] = now
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, separators=(',', ':')), encoding='utf-8')
    tmp.replace(path)


def restore(path: Path) -> int:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0
    if data.get('topic') != TOPIC:
        return 0
    with LOCK:
        OFFSETS.update({int(k): int(v) for k, v in (data.get('offsets') or {}).items()})
        STORE.update({k: v for k, v in (data.get('trains') or {}).items() if isinstance(v, str)})
        STATUS['restored'] = len(STORE)
        for k, v in STORE.items():
            _index_units(k, v)
    return len(STORE)


def group(parts: dict) -> dict:
    """partition -> its server  =>  server -> [partitions]"""
    out = {}
    for p, where in parts.items():
        out.setdefault(where, []).append(p)
    return out


def session(path: Path, today) -> None:
    host, port = BROKER.rsplit(':', 1)
    boot = Broker(host, int(port))
    links = {}
    try:
        parts = boot.metadata(TOPIC)
        if not parts:
            raise KafkaError('no-partitions')
        def link_for(where):
            if where not in links:
                links[where] = boot if where == (host, int(port)) else Broker(where[0], where[1], boot.v)
            return links[where]

        def look_at_history():
            """1.9.2 (Rob 20:26, "why are we missing so many trains tonight?"): how much the Marketplace still holds -
            asked of each part's own server (1.8.0-1.9.1 asked the first server for every part, which is the wrong
            place for a part another server looks after)."""
            hist = {}
            for where, plist in group(parts).items():
                link = link_for(where)
                oldest, newest = link.offsets(TOPIC, plist, -2), link.offsets(TOPIC, plist, -1)
                for p in plist:
                    if p in oldest and p in newest:
                        hist[str(p)] = newest[p] - oldest[p]
            with LOCK:
                STATUS['feedHolds'] = hist
                STATUS['feedHoldsAt'] = time.time()
        with LOCK:
            missing = [p for p in parts if p not in OFFSETS]
        if missing:
            for where, plist in group({p: parts[p] for p in missing}).items():
                link = link_for(where)                     # 1.9.2: the part's own server
                since = link.offsets(TOPIC, plist, int((time.time() - FIRST_START_LOOKBACK) * 1000))
                oldest = link.offsets(TOPIC, plist, -2)
                with LOCK:
                    for p in plist:
                        OFFSETS[p] = since[p] if since.get(p, -1) >= 0 else oldest.get(p, 0)
        look_at_history()
        with LOCK:
            STATUS.update(connected=True, lastError='', partitions=len(parts))
        print(f'Train units: reading {len(parts)} part(s) of the allocation feed', flush=True)
        refreshed, tidied = time.time(), ''
        while True:
            by_leader = group(parts)
            for where, plist in by_leader.items():
                link = link_for(where)
                with LOCK:
                    want = {p: OFFSETS.get(p, 0) for p in plist}
                got = link.fetch(TOPIC, want, wait_ms=5000 if len(by_leader) == 1 else 1000)
                for p, (err, data) in got.items():
                    if err == 1:              # we were too far behind and the feed has dropped that history
                        oldest = link.offsets(TOPIC, [p], -2)
                        with LOCK:
                            OFFSETS[p] = oldest.get(p, 0)
                        continue
                    if err in (6, 3, 74, 75):  # the topic moved between servers: look again
                        refreshed = 0
                        continue
                    if err:
                        raise KafkaError(f'read-error-{err}')
                    msgs, nxt = records(data, want[p])
                    now = time.time()
                    for _, value in msgs:
                        remember(value, now)
                    with LOCK:
                        OFFSETS[p] = max(OFFSETS.get(p, 0), nxt)
            day = today()
            if day != tidied:
                save_history(day)          # 1.9.0: before tidying, so yesterday's last picture is kept
                tidy(day)
                tidied = day
            if time.time() - HISTORY_AT[0] >= 600:      # every 10 minutes is plenty for a day-by-day record
                HISTORY_AT[0] = time.time()
                save_history(day)
            save(path)
            if time.time() - refreshed > 600:
                parts = boot.metadata(TOPIC) or parts
                refreshed = time.time()
                look_at_history()
    finally:
        for link in set(links.values()) | {boot}:
            link.close()
        with LOCK:
            STATUS['connected'] = False


def loop(data_dir: Path, today) -> None:
    """Runs for ever in its own thread (only started when the login is set up)."""
    global SAMPLE_DIR, HISTORY_DIR
    path = data_dir / 'train-units.json'
    SAMPLE_DIR = data_dir / 'train-units-samples'
    HISTORY_DIR = data_dir / 'train-units-history'
    restore(path)
    forget_samples()                       # 1.11.2
    if blank_fault_notes():                # 1.11.2: and write the file again straight away without them
        save(path, force=True)
    tidy(today())
    wait = 30
    while True:
        began = time.time()
        try:
            session(path, today)
            wait = 30
        except LoginRefused:
            with LOCK:
                STATUS['lastError'] = 'login-refused'
                STATUS['loginRefusals'] += 1
            wait = 600                     # check the three details in sudo tpa-setup; we try again every 10 min
        except Exception as exc:           # never take the train layer down
            with LOCK:
                STATUS['lastError'] = (type(exc).__name__ + ': ' + str(exc))[:80]
            # 1.11.3 (Rob 11 Dec 2026 16:50, "Yes, fix it"): the Marketplace closes our link about every 10 minutes (log: a
            # reconnection every 15 minutes = 10 working + the full 5-minute wait). A link that had been working is
            # reconnected after 5 s; only links that fail quickly back off (30 s doubling to 5 minutes), as before.
            wait = WORKED_RETRY if time.time() - began >= WORKED_SECONDS else max(30, min(300, wait * 2))
        try:
            save(path, force=True)
        except OSError:
            pass
        time.sleep(wait)


def status() -> dict:
    with LOCK:
        out = {'version': VERSION, 'configured': CONFIGURED, 'trainsKnown': len(STORE), **STATUS}
        days = {}
        for k in STORE:                          # 1.9.2: trains known for each day
            days[k[-10:]] = days.get(k[-10:], 0) + 1
        out['trainsByDay'] = dict(sorted(days.items()))
        out['feedHoldsAt'] = time.strftime('%H:%M:%SZ', time.gmtime(out['feedHoldsAt'])) if out.get('feedHoldsAt') else None
    out['lastMessageAt'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(out['lastMessageAt'])) \
        if out['lastMessageAt'] else None
    out['savedAt'] = round(out['savedAt'])
    return out
