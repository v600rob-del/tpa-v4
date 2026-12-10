"""TPA train engine add-on 1.10.0: trains that move like trains (preview: the map page's test address ?trains=2).

Rob 10 Dec 2026 11:17 ("Train movement sporadic and floaty between points, one at a time ish") and 11:30 ("yes, it currently
would turn viewers away"): train movement unfrozen for this job, shown only on a test address until he approves it.

Measured on the live map round Canonbury, 11:18-11:24: trains on screen moved only 45% of the time. Three causes:
  1. each train was sent one stretch at a time, and the next stretch arrived after the last had run out (28 times of 30),
     so it stood for 12-17 s and then jumped to catch up;
  2. departures are heard about a minute after they happen, and a correction over 150 m was drawn as a jump;
  3. between two stations the speed rose for half the way and fell for the other half, never steady.

Here the server drives every train itself. From the last report and the timetable it makes a PLAN (the line of track ahead,
with the booked stops and times), and a simple driver follows it: pulls away, holds a steady speed, brakes for its stops, and
goes a little faster or slower to get back to the plan. What is published is where that train will be drawn for the next
HORIZON seconds. A new track always agrees with the last one for LEAD seconds, so pages can change over at any moment without
the icon moving. A train never runs backwards; only one found far from where it is drawn fades out and in (the map page
already does that for two points at the same moment). Every visitor sees the same trains in the same places.

Standard library only. Nothing here touches the trains themselves or today's files: it reads, and returns tracks.
"""
from __future__ import annotations

import math

HORIZON = 150.0        # s of track sent ahead
REFRESH = 80.0         # s: a track with less than this left is made longer
LEAD = 22.0            # s for which a new track must agree with the one before (files every 10 s, pages read every 10 s)
STEP = 2.0             # s between the driver's decisions
LOOK_BACK = 6.0        # s of track kept behind "now" (a page's clock may be a little behind)
ACCEL = 0.6            # m/s each second, pulling away and braking
HARD_BRAKE = 1.1
TOP = 56.0             # m/s (125 mph): the most a train is ever shown doing
CATCH_UP = 1.4         # at most this many times its own steady speed ...
CATCH_UP_TO = 18.0     # ... but a slow stretch may be caught up at this pace (m/s, 40 mph)
HOLD_BACK = 0.45       # at least this share of its steady speed when it is ahead of itself
SETTLE = 30.0          # s over which a difference is worked off
MIN_STAND = 14.0       # s: the shortest station stop shown
MAX_LEGS = 14
ONWARD_LIMIT = 20 * 60 # s after the last report that the timetable may carry a train on (as the engine's own rule)
ON_LINE = 60.0         # m from the line that still counts as on it
AT_STATION = 300.0     # m: the same, round a place where the train stands (platforms are spread out)
STAY_PUT = 150.0       # m: a train already standing this near its platform is not moved along
LATE_LIMIT, LATE_FAR = 240.0, 1800.0     # further behind than this (both) -> fade out and in
EARLY_LIMIT, EARLY_FAR = 150.0, 1500.0   # further ahead than this (both) -> the same
SPUR = 400.0           # m: see Line.join
TOLERANCE = 1.0        # m: how closely the published points follow the driver


def flat(lat0: float):
    return 111320.0 * math.cos(math.radians(lat0)), 110540.0


class Line:
    """A line of track: points (lon, lat) and how far along each is, in metres."""
    __slots__ = ('pts', 'cum', 'kx', 'ky')

    def __init__(self, pts):
        self.pts = [(p[0], p[1]) for p in pts]
        self.kx, self.ky = flat(self.pts[0][1])
        self.cum = [0.0]
        for a, b in zip(self.pts, self.pts[1:]):
            self.cum.append(self.cum[-1] + math.hypot((b[0] - a[0]) * self.kx, (b[1] - a[1]) * self.ky))

    @property
    def length(self):
        return self.cum[-1]

    def add(self, pts):
        for p in pts:
            a = self.pts[-1]
            d = math.hypot((p[0] - a[0]) * self.kx, (p[1] - a[1]) * self.ky)
            if d > 0.05:
                self.pts.append((p[0], p[1]))
                self.cum.append(self.cum[-1] + d)

    def cut(self, s: float):
        """Ends the line at s."""
        x, y, _ = self.at(s)
        while len(self.cum) > 1 and self.cum[-1] >= s - 0.05:
            self.cum.pop()
            self.pts.pop()
        self.add([(x, y)])

    def join(self, pts, may_turn: bool = True):
        """Adds the next stretch; returns where it starts (None, adding nothing, if it turns round and may not). Two stretches meet at a place's own spot, which can lie a little way up another track, so
        the line would run out and back there: a doubling-back of up to SPUR metres is cut off. A longer one is a train
        that really turns round (Bradford Interchange)."""
        nxt = Line(pts)
        far = min(SPUR, self.length * 0.5, nxt.length * 0.5)
        back = 0.0
        d = 5.0
        while d <= far:
            x, y, _ = nxt.at(d)
            u, v, _ = self.at(self.length - d)
            if math.hypot((x - u) * self.kx, (y - v) * self.ky) > 18.0:
                break
            back = d
            d += 5.0
        if back >= 30.0 and back + 5.0 > far and not may_turn:
            return None
        if 0.0 < back and back + 5.0 <= far:
            self.cut(self.length - back)
            pts = nxt.part(back, nxt.length)
        meet = self.length
        self.add(pts)
        return meet

    def at(self, s: float, hint: int = 1):
        cum, pts = self.cum, self.pts
        n = len(cum)
        if n == 1 or s <= 0:
            return pts[0][0], pts[0][1], 1
        if s >= cum[-1]:
            return pts[-1][0], pts[-1][1], n - 1
        i = hint if 1 <= hint < n and cum[hint - 1] <= s else 1
        while cum[i] < s:
            i += 1
        f = (s - cum[i - 1]) / (cum[i] - cum[i - 1])
        a, b = pts[i - 1], pts[i]
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, i

    def near(self, lon: float, lat: float, start: float = 0.0):
        """[(metres away, metres along)] for each place the line comes near (lon, lat), at or after `start`."""
        kx, ky, pts, cum = self.kx, self.ky, self.pts, self.cum
        if len(pts) == 1:
            return [(math.hypot((pts[0][0] - lon) * kx, (pts[0][1] - lat) * ky), 0.0)]
        out = []
        last = None
        for i in range(1, len(pts)):
            if cum[i] < start:
                continue
            ax, ay = (pts[i - 1][0] - lon) * kx, (pts[i - 1][1] - lat) * ky
            vx, vy = (pts[i][0] - lon) * kx - ax, (pts[i][1] - lat) * ky - ay
            vv = vx * vx + vy * vy
            f = 0.0 if vv <= 0 else min(1.0, max(0.0, -(ax * vx + ay * vy) / vv))
            s = cum[i - 1] + f * (cum[i] - cum[i - 1])
            if s < start:
                s = start
                f = (s - cum[i - 1]) / ((cum[i] - cum[i - 1]) or 1.0)
            d = math.hypot(ax + f * vx, ay + f * vy)
            if last is not None and s - last[1] < 30.0:      # the same pass, on the next piece of line
                if d < last[0]:
                    out[-1] = last = (d, s)
            else:
                last = (d, s)
                out.append(last)
        return out

    def part(self, a: float, b: float):
        x, y, i = self.at(a)
        u, v, _ = self.at(b, i)
        return [(x, y)] + [p for p, c in zip(self.pts, self.cum) if a < c < b] + [(u, v)]


def straighten(pts):
    """A route with each short out-and-back inside it cut off (see Line.join)."""
    line = Line(pts)
    turns = []                                              # (how near 20 m before and 20 m after are, which point)
    for i in range(1, len(line.pts) - 1):
        c = line.cum[i]
        if c < 20.0 or c > line.length - 20.0:
            continue
        x, y, _ = line.at(c - 20.0)
        u, v, _ = line.at(c + 20.0)
        d = math.hypot((x - u) * line.kx, (y - v) * line.ky)
        if d < 22.0:
            if turns and c - line.cum[turns[-1][1]] < 45.0:
                turns[-1] = min(turns[-1], (d, i))          # two bends of one turn
            else:
                turns.append((d, i))
    turns, pts = [i for _, i in turns], line.pts
    if not turns:
        return pts
    out, last = None, 0
    for i in turns + [len(pts) - 1]:
        part = pts[last:i + 1]
        if out is None:
            out = Line(part)
        else:
            out.join(part)
        last = i
    return out.pts


def steady_speed(length: float, secs: float, starts: bool, stops: bool) -> float:
    """The speed held between pulling away and braking that covers `length` in `secs`."""
    secs = max(5.0, secs)
    ends = (1 if starts else 0) + (1 if stops else 0)
    if not ends:
        return length / secs
    # length = v * secs - ends * v^2 / (2 * ACCEL)
    under = secs * secs - 2.0 * ends * length / ACCEL
    if under <= 0:                                        # too tight for a steady stretch: a believable pace, a little late
        return 1.5 * length / secs
    return min(1.5 * length / secs, (secs - math.sqrt(under)) * ACCEL / ends)


class Leg:
    __slots__ = ('s0', 's1', 't0', 't1', 'starts', 'stops', 'v', 'booked', 'pace')

    def __init__(self, s0, s1, t0, t1, starts, stops, booked=0.0):
        self.s0, self.s1, self.t0, self.t1, self.starts, self.stops = s0, s1, t0, max(t0 + 5.0, t1), starts, stops
        self.v = max(1.0, min(TOP, steady_speed(s1 - s0, self.t1 - self.t0, starts, stops)))
        # what it is driven at: no faster than its booked time allows for (reports are only to the half minute)
        self.booked = booked
        self.pace = min(self.v, max(3.0, 1.15 * steady_speed(s1 - s0, booked, starts, stops))) if booked else self.v

    def at(self, t: float) -> float:
        """How far along the plan has the train at time t."""
        if t <= self.t0:
            return self.s0
        if t >= self.t1:
            return self.s1
        length, v, e, left = self.s1 - self.s0, self.v, t - self.t0, self.t1 - t
        ramp = v / ACCEL
        if self.starts and e < ramp:
            d = ACCEL * e * e / 2
        else:
            d = v * e - (v * ramp / 2 if self.starts else 0.0)
        if self.stops and left < ramp:
            d = max(min(d, length), length - ACCEL * left * left / 2)
        return self.s0 + min(length, max(0.0, d))


class Plan:
    """Where a train should be from its last report on: a line, legs along it, the stops it waits at, and whether the
    line goes on past what was looked up (`open`: do not brake for the end)."""
    __slots__ = ('line', 'legs', 'waits', 'open', 'pending', 't0')

    def __init__(self, line, t0):
        self.line, self.legs, self.waits, self.open, self.pending, self.t0 = line, [], [], False, False, t0

    def where(self, t: float) -> float:
        s = self.legs[0].s0 if self.legs else 0.0
        for leg in self.legs:
            if t < leg.t0:
                break
            s = leg.at(t)
            if t < leg.t1:
                break
        return s

    def leg_at(self, s: float):
        for leg in self.legs:
            if s < leg.s1 - 0.5:
                return leg
        return self.legs[-1] if self.legs else None

    def when(self, s: float, now: float) -> float:
        """The time the plan has the train at s (while it stands there: the moment nearest now)."""
        if not self.legs:
            return now
        first = self.legs[0]
        if s <= first.s0 + 2.0:
            return min(max(now, self.t0), first.t0)
        for i, leg in enumerate(self.legs):
            if s < leg.s1 - 2.0:
                return leg.t0 + (leg.t1 - leg.t0) * (s - leg.s0) / max(1.0, leg.s1 - leg.s0)
            if s <= leg.s1 + 2.0:
                out = self.legs[i + 1].t0 if i + 1 < len(self.legs) else max(now, leg.t1)
                return min(max(now, leg.t1), max(out, leg.t1))
        return max(now, self.legs[-1].t1)

    def shift(self, by: float):
        for leg in self.legs:
            leg.s0 += by
            leg.s1 += by
        self.waits = [(s + by, t) for s, t in self.waits]


class Shown:
    """One train as it is being drawn."""
    __slots__ = ('sig', 'plan', 'steps', 'off', 'track', 'end', 'jumped')

    def __init__(self):
        self.sig, self.plan, self.steps, self.off, self.track, self.end, self.jumped = None, None, [], None, None, 0.0, False


def drive(plan: Plan, t: float, until: float, s: float, v: float, off=None, stood: float = 0.0):
    """The driver: [(time, along, speed, lon, lat, stood since)] every STEP seconds. off = (dlon, dlat, from, over): how far
    beside the line the train starts, worked off over the first stretch it travels (never while standing)."""
    line, end = plan.line, plan.line.length
    waits = [w for w in plan.waits if w[0] > s - 3.0]
    k, hint, out = 0, 1, []

    def put():
        nonlocal hint
        x, y, hint = line.at(s, hint)
        if off is not None:
            left = 1.0 - (s - off[2]) / off[3]
            if left > 0:
                x, y = x + off[0] * left, y + off[1] * left
        out.append((t, s, v, x, y, stood))
    put()
    while t < until:
        stop, leave = waits[k] if k < len(waits) else (end, math.inf)   # (an open line is made longer before that)
        gap = stop - s
        if gap <= 2.0 and v < 2.5:                          # standing at a stop
            s, v = max(s, stop if gap > 0 else s), 0.0
            stood = stood or t
            if leave is math.inf or t < leave or t - stood < MIN_STAND:
                # nothing can happen before it leaves: one long step
                wake = until if leave is math.inf else max(leave, stood + MIN_STAND)
                t = min(until, max(t + STEP, wake))
                put()
                continue
            k += 1
            stood = 0.0
            continue
        leg = plan.leg_at(s)
        base = leg.pace if leg else 10.0
        behind = (plan.where(t) - s) / base                 # seconds; below 0 = ahead of the plan
        top = min(TOP, max(base * CATCH_UP, min(CATCH_UP_TO, base * 2.5)))
        want = min(top, max(base * HOLD_BACK, base * (1.0 + behind / SETTLE)))
        new = min(v + ACCEL * STEP, max(v - ACCEL * STEP, want))
        if gap < 4000.0:                                    # able to stop in time: new*STEP + new^2/(2*ACCEL) <= gap
            safe = ACCEL * (math.sqrt(STEP * STEP + 2.0 * max(0.0, gap) / ACCEL) - STEP)
            if new > safe:
                hard = max(HARD_BRAKE, v * v / (2.0 * max(1.0, gap)))
                if hard > 1.6 * HARD_BRAKE and k < len(waits) and stop < end - 5.0:
                    k += 1                                  # a stop it only now hears of and cannot make: goes on through
                    continue
                new = max(safe, v - hard * STEP, 0.4)
        step = min(gap if gap > 0 else 0.0, (v + new) / 2 * STEP) if new <= v else (v + new) / 2 * STEP
        step = min(step, gap) if gap != math.inf else step
        s += max(0.0, step)
        v = new
        t += STEP
        put()
    return out


def pack(steps, since: float, jump=None):
    """The fewest (time, lon, lat) that stay within TOLERANCE of the driver at every moment."""
    i0 = 0
    while i0 + 1 < len(steps) and steps[i0 + 1][0] <= since:
        i0 += 1
    pts = [(q[0], q[3], q[4]) for q in steps[i0:]]
    if len(pts) < 2:
        return pts
    kx, ky = flat(pts[0][2])
    keep = {0, len(pts) - 1}
    cuts = [0] + [i for i in range(1, len(pts)) if jump is not None and pts[i][0] - pts[i - 1][0] < 0.25] + [len(pts) - 1]
    for i in cuts:                                          # both sides of a jump are kept exactly
        keep.add(i)
        keep.add(max(0, i - 1) if i not in (0, len(pts) - 1) else i)
    marks = sorted(keep)
    stack = list(zip(marks, marks[1:]))
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        ta, xa, ya = pts[a]
        tb, xb, yb = pts[b]
        dt = (tb - ta) or 1e-9
        worst, at = TOLERANCE * TOLERANCE, -1
        for i in range(a + 1, b):
            t, x, y = pts[i]
            f = (t - ta) / dt
            ex, ey = (x - xa - (xb - xa) * f) * kx, (y - ya - (yb - ya) * f) * ky
            e = ex * ex + ey * ey
            if e > worst:
                worst, at = e, i
        if at >= 0:
            keep.add(at)
            stack.append((a, at))
            stack.append((at, b))
    return [pts[i] for i in sorted(keep)]


def state_at(plan: Plan, steps, off, t: float):
    """(t, along, speed, lon, lat, stood) exactly at t."""
    a = steps[0]
    b = None
    for q in steps:
        if q[0] <= t:
            a = q
        else:
            b = q
            break
    if b is None or b[0] <= a[0] or t <= a[0]:
        return (t, a[1], a[2], a[3], a[4], a[5])
    f = (t - a[0]) / (b[0] - a[0])
    return (t, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f, a[4] + (b[4] - a[4]) * f, a[5])


def follow(old: Shown | None, plan: Plan, now: float):
    """Carry a train on from where it is drawn to its (new) plan. Returns (plan, steps, off, jumped)."""
    until = now + HORIZON
    if old is None or not old.steps:                        # first time: straight onto the plan
        s = plan.where(now)
        leg = plan.leg_at(s)
        moving = leg is not None and leg.t0 < now < leg.t1
        v = (plan.where(now + 1.0) - s) if moving else 0.0
        return plan, drive(plan, now, until, s, max(0.0, v)), None, False
    tc = now + LEAD
    kept = [q for q in old.steps if q[0] < tc]
    t, s_old, v, lon, lat, stood = state_at(old.plan, old.steps, old.off, tc)
    here = (t, s_old, v, lon, lat, stood)

    def onto(p: Plan, s: float, lon0: float, lat0: float):
        """Join plan p at s from (lon0, lat0), which may be a little to one side."""
        x, y, _ = p.line.at(s)
        d = math.hypot((lon0 - x) * p.line.kx, (lat0 - y) * p.line.ky)
        off = (lon0 - x, lat0 - y, s, max(150.0, 4.0 * d)) if d > 1.0 else None
        return kept + drive(p, t, until, s, v, off, stood), off

    def too_far(s: float):
        leg = plan.leg_at(s)
        base = leg.v if leg else 10.0
        gap = plan.where(tc) - s
        secs = gap / max(base, 8.0)
        return (secs > LATE_LIMIT and gap > LATE_FAR) or (-secs > EARLY_LIMIT and -gap > EARLY_FAR)

    # 1. is it drawn on the plan's line? (a line can pass the same place twice: the pass nearest in time)
    found = plan.line.near(lon, lat)
    stands = [plan.line.at(0.0)[:2]] + [plan.line.at(w[0])[:2] for w in plan.waits]
    best = min(found)[0]
    standing = v < 1.0 and any(math.hypot((lon - x) * plan.line.kx, (lat - y) * plan.line.ky) <= AT_STATION for x, y in stands)
    limit = AT_STATION if standing else ON_LINE
    good = [(abs(plan.when(s, tc) - tc) + d / 5.0, d, s) for d, s in found if d <= limit and d <= best + 20.0]
    # standing short of the very start of the line (before its first report place) is case 2, not case 1
    if good:
        _, d, s = min(good)
        before_start = s <= 1.0 and d > ON_LINE and not standing
        if not before_start and not too_far(s):
            steps, off = onto(plan, s, lon, lat)
            return plan, steps, off, False
    # 2. is the plan's start further along the line it is on now? Then it goes there first.
    start = plan.line.pts[0]
    line = old.plan.line
    ahead = [(d, s) for d, s in line.near(start[0], start[1], s_old) if d <= ON_LINE or (d <= AT_STATION and s > s_old + 1.0)]
    if ahead and line.length > 1.0:
        d, s = min(ahead, key=lambda q: (q[0] > ON_LINE, q[1] if q[0] <= ON_LINE else q[0]))
        gap = s - s_old
        leg = old.plan.leg_at(s_old)
        pace = min(TOP, max(8.0, leg.pace if leg else 10.0))
        first = plan.legs[0] if plan.legs else None
        late = tc - ((first.t0 if first and first.t0 < tc else tc) - gap / pace)
        if not (late > LATE_LIMIT and gap + plan.where(tc) > LATE_FAR):
            joined = Plan(Line(line.part(s_old, s)), plan.t0)
            joined.line.add(plan.line.pts)
            by = joined.line.length - plan.line.length
            plan.shift(by)
            arrive = min(tc + gap / pace, max(plan.t0, tc + 5.0))
            stops_there = not plan.legs or plan.legs[0].starts
            lead_in = Leg(0.0, max(0.1, by), min(tc, arrive - 5.0), arrive, v < 1.0, stops_there)
            lead_in.v = lead_in.pace = pace
            joined.legs = [lead_in] + plan.legs
            # booked stops still ahead on the old line, before the plan's start, are called at on the way
            joined.waits = [(w - s_old, min(tw, tc)) for w, tw in old.plan.waits if s_old + 3.0 < w < s - 30.0]
            if stops_there and plan.legs:
                joined.waits.append((by, plan.legs[0].t0))
            joined.waits += [w for w in plan.waits if w[0] > by + 3.0]
            joined.open, joined.pending = plan.open, plan.pending
            x, y, _ = joined.line.at(0.0)
            off = (lon - x, lat - y, 0.0, 150.0) if math.hypot((lon - x) * joined.line.kx, (lat - y) * joined.line.ky) > 1.0 else None
            # the steps already promised are on the old line: carried over as places, with distances on the new one
            return joined, [(q[0], q[1] - s_old, q[2], q[3], q[4], q[5]) for q in kept] + drive(joined, t, until, 0.0, v, off, stood), off, False
    # 3. somewhere else entirely: fade out there and in here
    s = plan.where(tc)
    leg = plan.leg_at(s)
    moving = leg is not None and leg.t0 < tc < leg.t1
    v2 = max(0.0, plan.where(tc + 1.0) - s) if moving else 0.0
    return plan, kept + [here] + drive(plan, tc + 0.1, until, s, v2), None, True


class Mover:
    """Keeps every train's drawn movement. plan_for(t, now) -> Plan or None, given by the engine."""

    def __init__(self):
        self.shown: dict = {}
        self.counts = {'made': 0, 'kept': 0, 'jumps': 0, 'errors': 0}

    def track(self, tid: str, sig, make_plan, now: float):
        """[(time, lon, lat), ...] for this train, or None when it has no plan. The same list object while unchanged."""
        was = self.shown.get(tid)
        if was is not None and was.sig == sig and not was.plan.pending and (was.end - now > REFRESH or self.resting(was, now)):
            self.counts['kept'] += 1
            return was.track
        plan = make_plan()
        if plan is None or (plan.pending and was is None):      # (its first route is being worked out: drawn as today)
            self.shown.pop(tid, None)
            return None
        if plan.pending and was is not None and (was.end - now > LEAD + 20.0 or self.resting(was, now)):
            self.counts['kept'] += 1                        # its new route is being worked out: carry on meanwhile
            return was.track
        if was is not None and was.steps[-1][0] < now - 30.0 and not self.resting(was, now):
            was = None                                      # it was not being drawn: nothing to carry on from
        if was is not None and was.steps[-1][0] < now + LEAD:   # (standing at the end of its line: still there)
            q = was.steps[-1]
            was.steps.append((now + LEAD + STEP, q[1], 0.0, q[3], q[4], q[5] or q[0]))
        plan, steps, off, jumped = follow(was, plan, now)
        new = Shown()
        new.sig, new.plan, new.off, new.jumped = sig, plan, off, jumped
        new.steps = [q for q in steps if q[0] >= now - LOOK_BACK - STEP] or steps[-1:]
        first = next((q for q in reversed(steps) if q[0] < now - LOOK_BACK - STEP), None)
        if first is not None:
            new.steps.insert(0, first)
        new.end = new.steps[-1][0]
        new.track = [(round(t, 1), round(x, 5), round(y, 5)) for t, x, y in pack(new.steps, now - LOOK_BACK, jumped or None)]
        self.shown[tid] = new
        self.counts['made'] += 1
        self.counts['jumps'] += jumped
        return new.track

    @staticmethod
    def resting(w: Shown, now: float) -> bool:
        """Standing at the end of its line with nothing more to do."""
        q = w.steps[-1]
        return not w.plan.open and q[2] < 0.1 and w.plan.line.length - q[1] <= 3.0

    def forget(self, seen) -> None:
        for k in [k for k in self.shown if k not in seen]:
            del self.shown[k]
