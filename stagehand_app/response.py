"""How the head answers a speed, and the limits kept with that.

A speed that goes out acts after a dead time; then the head smooths it: it comes to a new speed with a lag of about 1.0 s. A
command with every axis at zero brakes, the head stands in 0.15-0.2 s.

The lag is not a constant here: it is learned, per axis, from what was sent and the angles that came back. Whether one
axis at zero brakes while the other one moves was never measured: nothing here counts on it."""
from __future__ import annotations

import math
import threading
import time

from smart_tracker.safezone import SafeHead

# out -> acting, pan and joined tilt; an angle's age on arrival (smart_tracker/head_plugins/edelkrone.py DEAD_S,
# READING_LATE_S: measured 2026-12-01 and -03)
DEAD_S, LATE_S = (0.09, 0.17), 0.05
BRAKE_S = 0.05              # all axes at zero, as a lag: 95 % of the speed is gone after 0.15 s (measured: still in 0.15-0.2 s)
# a command may wait so long behind the one on its way (the longest call measured: the driver's STOP_WAIT_S), and be so
# much longer on its own way than DEAD_S (calls take 0.09 to 0.29 s)
WAIT_S = 0.30 + 0.06
EDGE_DEG = 0.1              # an angle is good to this
FAST_S = 0.2                # with a lag below this the head does as SafeHead counts on
# Until learned: the short one. Wrong that way round the head only comes late; the other way it would run ahead.
LAG_FIRST = 0.06
LAGS = tuple(0.04 * 1.25 ** k for k in range(18))       # what is tried: 0.04 to 1.8 s
TELL_DEG = 1.2              # learned only from ways on which the shortest and the longest lag would differ by this much ...
SURE_DEG = 6.0              # ... and from this much on taken as it is; from less, a part of the change (an angle is good to 0.1)
LEARN_S, SETTLED_S = 5.0, 8.0       # learned from the readings of so long; speeds older than that no longer count


def wrap(d: float) -> float:
    return (d + 180.0) % 360.0 - 180.0


def play(sent, k: int, lag: float, times) -> list[tuple[float, float]]:
    """What axis k does with these commands [(out, pan, tilt)]: (how far, how fast) at each of `times` (ascending)."""
    todo = [(s[0] + DEAD_S[k], s[1 + k], lag if s[1] or s[2] else BRAKE_S) for s in sent] + [(math.inf, 0.0, lag)]
    p = v = to = 0.0
    tau, i, t, out = BRAKE_S, 0, min(todo[0][0], times[0]), []
    for end in times:
        while True:
            t1 = min(end, todo[i][0])
            if t1 > t:
                e = math.exp((t - t1) / tau)
                p += to * (t1 - t) + (v - to) * tau * (1 - e)
                v, t = to + (v - to) * e, t1
            if todo[i][0] > end:
                break
            to, tau = todo[i][1:]
            i += 1
        out.append((p, v))
    return out


class Response:
    """right +, up +, degrees; the pan does not wrap."""

    def __init__(self, head):
        self.head, self.lag = head, [LAG_FIRST, LAG_FIRST]
        self._read: list[tuple[float, float, float]] = []       # (when it was there, right, up)
        self._lock = threading.Lock()

    def ahead(self, now: float):
        """-> (where, how fast: per axis, at the moment a speed sent now acts; the newest reading) or None."""
        w = self.head.last_reported()
        if w is None:
            return None
        with self._lock:
            old = self._read[-1] if self._read else (0.0, -w.pan, w.tilt)
            if w.t - LATE_S > old[0]:
                self._read.append((w.t - LATE_S, old[1] - wrap(w.pan + old[1]), w.tilt))
                self._read = [r for r in self._read if r[0] > now - LEARN_S] or self._read[-1:]
                self._learn()
            at = self._read[-1]
        sent, where, speed = self.head.sent(at[0] - SETTLED_S), [], []
        for k in (0, 1):
            (p0, _), (p1, v) = play(sent, k, self.lag[k], (at[0], now + DEAD_S[k]))
            where.append(at[1 + k] + p1 - p0)
            speed.append(v)
        return where, speed, w

    def forget(self) -> None:
        """What was read so far: the head turned by something else than the joystick. What was learned stays."""
        with self._lock:
            self._read = []

    def _learn(self) -> None:
        """The lag with which the commands explain the readings best; the old one where they do not tell."""
        times = [r[0] for r in self._read]
        if len(times) < 4:
            return
        sent = self.head.sent(times[0] - SETTLED_S)
        for k in (0, 1):
            if not any(s[1 + k] for s in sent):
                continue
            ways = [[p for p, _ in play(sent, k, lag, times)] for lag in LAGS]
            miss = [_spread([r[1 + k] - p for r, p in zip(self._read, way)]) for way in ways]
            tell = _spread([a - b for a, b in zip(ways[0], ways[-1])])      # how different the two extremes are
            i = min(range(len(LAGS)), key=miss.__getitem__)
            if tell > TELL_DEG and miss[i] < 0.15 * tell:
                x = 0.0
                if 0 < i < len(LAGS) - 1:           # between the ones tried: a parabola through the squares
                    a, b, c = (miss[j] ** 2 for j in (i - 1, i, i + 1))
                    x = 0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c > 0 else 0.0
                new, old = LAGS[i] * 1.25 ** x, self.lag[k]
                self.lag[k] = new if not 0.5 < new / old < 2.0 else old + (new - old) * min(1.0, tell / SURE_DEG)


def _spread(xs) -> float:
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


class Safe(SafeHead):
    """The safe zone, for a head that may be slow to slow down. SafeHead takes the speed back towards an edge and counts on
    the head doing the same. Here every command, whoever moves the head, is judged by where the head would stand if it braked
    (every axis at zero) at the next chance: past an edge: it brakes now. A head without much lag is taken back towards the edge by SafeHead, as ever."""

    def __init__(self, inner, log=print, margin_deg: float = 0.0):
        self.response = Response(inner)
        super().__init__(inner, log, margin_deg)

    def edges(self):
        """((lowest, highest) right, the same up) in the numbers of Response, or None without limits; the pan's turn is the
        one the head is in."""
        z = self.zone
        w = self.last_reported()
        if z is None or w is None:
            return None
        half = ((z["pan"][1] - z["pan"][0]) % 360.0) / 2
        with self.response._lock:
            here = self.response._read[-1][1] if self.response._read else -w.pan
        mid = here + wrap(-(z["pan"][0] + half) - here)
        return (mid - half, mid + half), tuple(z["tilt"])

    def clamp(self, pan, tilt, pose=None, margin=0.0, predict=None, stick=False):
        if self.zone is None or (pan == 0.0 and tilt == 0.0):
            return (pan, tilt), None
        now = time.time()
        seen, edges = self.response.ahead(now), self.edges()
        if seen is None or edges is None:
            return (0.0, 0.0), "the head has not said where it is, so it can't be kept inside the safe zone"
        out, why, top = [pan, tilt], None, self.limits.max_dps
        for x, v, (lo, hi) in zip(*seen[:2], edges):
            room = (hi - x if v > 0 else x - lo) - margin - EDGE_DEG
            if abs(v) > 0.3 and abs(v) * (WAIT_S + BRAKE_S) > room:
                return (0.0, 0.0), "braked before the edge"
        if max(self.response.lag) < FAST_S:
            return super().clamp(pan, tilt, pose, margin, predict, stick)
        for k, (x, v, (lo, hi)) in enumerate(zip(*seen[:2], edges)):
            c, unit = out[k], top[k] if stick else 1.0
            if c:       # the fastest that can still be braked at the next chance: by then it goes v * e + c * (1 - e)
                d, e = math.copysign(1.0, c), math.exp(-WAIT_S / self.response.lag[k])
                room = max(0.0, (hi - x if c > 0 else x - lo) - margin - EDGE_DEG)
                most = max(0.0, (room / (WAIT_S + BRAKE_S) - d * v * e) / (1 - e)) / unit
                if abs(c) > most:
                    out[k], why = d * most, "at the edge"
        return (out[0], out[1]), why

    def _note(self, why) -> None:       # not a line in the log each time: at an edge it is every moment
        self._refused = why

    def _stopped(self, *_) -> None:
        pass
