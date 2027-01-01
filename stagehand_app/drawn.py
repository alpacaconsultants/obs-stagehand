"""Where the drawn camera of the animation points: where the real one does.

The head tells its place too seldom to simply show it: on a real head (two moves watched, 2026-12-30) every 0.2 to 0.7 s on the
way, and in both nothing for 1.3 s around the end. So the way is played as the head plans it (the SDK's estimate of how long, and
the share of it for speeding up and slowing down that was asked for), from when the head starts. Every reading corrects how long
it really takes, and makes it go a little faster or slower until both agree: no jumps, never backwards. A way that is broken off
runs out as the head does; then it goes to where the head says it is. A place that is said again tells nothing: after a Stop the
driver was seen to give the old one as new for 2.7 s (simulated). The lens tells its place about ten times a second, in steps: the line through the last few is followed.

The page asks for the next half second (web/cover.html) and plays that. All of it is kept here, so it can be loaded again at any time.
Angles are the SDK's: (pan, tilt), the pan growing to the right and not wrapped. Zoom inside: ln of the magnification."""
from __future__ import annotations

import bisect
import copy
import math
import threading
import time
from collections import deque
from typing import Callable

STEP_S, STEPS = 0.05, 11    # what the page gets: a place for every STEP_S, from now on
TICK_S = 0.01
LATE_S = 0.05               # a reading's age on arrival (response.py)
EVEN_S = 0.4                # a difference to the head is gone after about so long
FASTEST = 2.5               # catching up: at most so many times the planned speed
OFF_DEG = 0.3               # the head stands so far from its shot: it was turned since
BRAKE_S = 0.6               # a way that is broken off: until it stands (assumed: 0.1 for the command to arrive, 0.4 to brake, and a little)
LENS_S, LENS_EVEN_S = 0.35, 0.25    # the lens: the line through the readings of so long; a difference is gone after so long


def played(u: float, ease: float) -> tuple[float, float]:
    """After the share u of the time: (which share of the way, how fast), with `ease` of the time to speed up and to slow down."""
    top = 1 / (1 - ease)
    if u < ease:
        return top * u * u / (2 * ease), top * u / ease
    if u > 1 - ease:
        return 1 - top * (1 - u) ** 2 / (2 * ease), top * (1 - u) / ease
    return top * (u - ease / 2), top


def when(share: float, ease: float) -> float:
    """The other way round: after which share of the time so much of the way is done."""
    top = 1 / (1 - ease)
    if share > 0.5:
        return 1 - when(1 - share, ease)
    return math.sqrt(2 * ease * share / top) if share < top * ease / 2 else share / top + ease / 2


class _Way:
    def __init__(self, a, seen, to, T: float, ease: float, now: float):
        self.a, self.seen, self.to, self.T, self.ease = a, seen, to, max(0.1, T), ease
        self.u = self.off = 0.0             # the share of the time played; what is still to be put right in it
        self.first: tuple | None = None     # the first reading well on the way: (when, share of the time)
        self.there = False                  # the head has arrived
        self.was: deque = deque([(now, 0.0)], maxlen=200)

    def reading(self, t: float, at) -> None:
        d = [b - a for a, b in zip(self.seen, self.to)]
        share = sum((x - a) * k for x, a, k in zip(at, self.seen, d)) / (sum(k * k for k in d) or 1.0)
        share = max(0.0, min(1.0, share))
        i = bisect.bisect_right([w[0] for w in self.was], t - LATE_S)
        way, speed = played(self.was[max(0, i - 1)][1], self.ease)
        self.off = (share - way) / max(speed, 0.35 / (1 - self.ease))
        if 0.05 < share < 0.95:             # how long it really takes
            u = when(share, self.ease)
            if self.first is None:
                self.first = t, u
            elif (du := u - self.first[1]) > 0.1:
                self.T += ((t - self.first[0]) / du - self.T) * min(1.0, du / 0.3)

    def tick(self, now: float, dt: float):
        if self.there:
            self.off = 1.0 - self.u
        plain = dt / self.T
        du = max(0.0, min(FASTEST * plain, plain + self.off * dt / EVEN_S))
        self.off -= du - plain
        self.u = min(1.0, self.u + du)
        self.was.append((now, self.u))
        k = played(self.u, self.ease)[0]
        return tuple(a + k * (b - a) for a, b in zip(self.a, self.to))


class _Brake:
    def __init__(self, way: _Way, at, now: float):
        speed = played(way.u, way.ease)[1] / way.T if way.u < 1.0 else 0.0
        self.at, self.v, self.t = at, [speed * (b - a) for a, b in zip(way.a, way.to)], now

    def tick(self, now: float, dt: float):
        t = min(BRAKE_S, now - self.t)
        return tuple(p + v * (t - t * t / (2 * BRAKE_S)) for p, v in zip(self.at, self.v))


class _Lens:
    def __init__(self, x: float):
        self.at = self.seen = x
        self.t = self.speed = 0.0
        self.goal: float | None = None      # on the way there: never back, never past it

    def reading(self, hist) -> None:
        """The line through the newest readings [(when, magnification)]."""
        t1 = hist[-1][0]
        near = [(t - t1, math.log(x)) for t, x in hist if t > t1 - LENS_S]
        mt, mx = (sum(v) / len(near) for v in zip(*near))
        spread = sum((t - mt) ** 2 for t, _ in near)
        self.speed = sum((t - mt) * (x - mx) for t, x in near) / spread if spread else 0.0
        self.t, self.seen = t1, mx - mt * self.speed

    def tick(self, now: float, dt: float) -> None:
        want = self.seen + self.speed * min(LENS_S, now - self.t)
        d = (self.speed + (want - self.at) / LENS_EVEN_S) * dt
        if self.goal is not None:
            left = self.goal - self.at
            d = max(0.0, min(left, d)) if left > 0 else min(0.0, max(left, d))
        self.at += d


class Drawn:
    def __init__(self, read: Callable[[], tuple | None], zoom: Callable[[], object | None]):
        """read() -> (when, (pan, tilt)), the head's newest reading, or None; zoom() -> the ZoomControl or None."""
        self.read, self.zoom = read, zoom
        self._lock = threading.RLock()
        self._at: tuple | None = None
        self._t, self._read_t = 0.0, 0.0
        self._last: tuple | None = None         # the newest reading's place
        self._rest: tuple | None = None         # where the head is thought to be, between ways
        self._way: _Way | _Brake | None = None
        self._lens: _Lens | None = None

    # -- from the mover --
    def zoom_to(self, x: float) -> None:
        with self._lock:
            self._advance(time.time())
            if self._lens is not None:
                self._lens.goal = math.log(x)

    def leave(self, to, T: float, ease: float) -> None:
        """The head has started for `to` and is thought to need T seconds."""
        with self._lock:
            now = time.time()
            self._advance(now)
            if self._last is not None:
                self._way = _Way(self._at, self._rest, to, T, ease, now)

    def plan(self, T: float) -> None:
        """The head's own estimate has come."""
        with self._lock:
            if isinstance(self._way, _Way):
                self._way.T = max(0.1, T)

    def arrived(self) -> None:
        with self._lock:
            if isinstance(self._way, _Way):
                self._way.there = True
            if self._lens is not None:
                self._lens.goal = None

    def drop(self) -> None:
        """It does not go on: Stop, a newer shot, a failure, the connection lost."""
        with self._lock:
            now = time.time()
            self._advance(now)
            if isinstance(self._way, _Way):
                self._way = _Brake(self._way, self._at, now)
                self._rest = self._way.tick(now + BRAKE_S, 0.0)
            if self._lens is not None:
                self._lens.goal = None

    # -- for the page --
    def ahead(self) -> list[tuple[float, float, float | None]]:
        """(pan, tilt, magnification) now and at each STEP_S from now."""
        with self._lock:
            now = time.time()
            self._advance(now)
            if self._at is None:
                return []
            at, way, lens, out = self._at, copy.copy(self._way), copy.copy(self._lens), []
            if isinstance(way, _Way):
                way.was = deque(maxlen=1)
            for k in range(STEPS):
                out.append((*at, math.exp(lens.at) if lens is not None else None))
                for i in range(round(STEP_S / TICK_S)):
                    at = way.tick(now + k * STEP_S + (i + 1) * TICK_S, TICK_S) if way is not None else self._towards(at, TICK_S)
                    if lens is not None:
                        lens.tick(now + k * STEP_S + i * TICK_S, TICK_S)
            return out

    # -- inside --
    def _towards(self, at, dt: float):
        k = 1 - math.exp(-dt / (EVEN_S / 2))
        return tuple(a + k * (b - a) for a, b in zip(at, self._rest))

    def _advance(self, now: float) -> None:
        r = self.read()
        if r is not None and r[1] != self._last:
            self._read_t, self._last = r
            w = self._way
            if isinstance(w, _Way):
                if w.there and w.u >= 1.0 and max(abs(a - b) for a, b in zip(self._last, w.to)) > OFF_DEG:
                    self._way = None
                else:
                    w.reading(*r)
            if not isinstance(w, _Brake):
                self._rest = self._last
        w = self._way
        if isinstance(w, _Brake) and now - w.t > BRAKE_S:
            self._way = None
            if self._read_t - w.t > BRAKE_S / 2:
                self._rest = self._last
        z = self.zoom()
        hist = list(z.hist) if z is not None and not z.fault else []
        if z is None:
            self._lens = None
        elif hist:
            self._lens = self._lens or _Lens(math.log(hist[-1][1]))
            if hist[-1][0] > self._lens.t:
                self._lens.reading(hist)
        if self._last is None:
            return
        idle = now - self._t > 2.0                      # nobody looked for a while
        if self._at is None or (self._way is None and idle):
            self._at = self._rest
        if idle and self._lens is not None and self._lens.goal is None:
            self._lens.at = self._lens.seen
        if self._t == 0.0 or idle and (self._way is None or isinstance(self._way, _Way) and self._way.there and self._way.u >= 1.0):
            self._t = now
        while (dt := min(TICK_S, now - self._t)) > 1e-6:
            self._t += dt
            self._at = self._way.tick(self._t, dt) if self._way is not None else self._towards(self._at, dt)
            if self._lens is not None:
                self._lens.tick(self._t, dt)
