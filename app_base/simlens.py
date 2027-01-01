"""A simulated zoom lens that behaves like the Panasonic FZ2500 behind its relay (examples/zoom_plugins/
panasonic_fz_esp32_bridge.py), and answers the same three addresses, so that very plugin runs on it unchanged.

As that plugin describes the real one: two speeds only (about x2.1 a second for a rate of 0.10-0.70, about x3.0 from 0.70),
the position read from the picture in steps (1 mm code = 2.4 mm of 24 mm), and it stops when nothing was asked for 0.4 s.
Assumed, not measured: it starts and stops START_S / STOP_S after the command and a reading is READ_LATE_S old."""
from __future__ import annotations

import math
import threading
import time

WIDE_MM, FILM_MM, MAX_X, STEP_X = 24.0, 36.0, 20.0, 0.1
SLOW, FAST, FAST_FROM, SLOWEST = math.log(2.1), math.log(3.0), 0.70, 0.10      # speeds as ln(x) a second
START_S, STOP_S, READ_LATE_S, QUIET_S, RAMP_S = 0.10, 0.08, 0.08, 0.4, 0.08


def fov_deg(x: float) -> float:
    """How wide the picture is (horizontally) at this magnification."""
    return math.degrees(2 * math.atan(FILM_MM / (2 * WIDE_MM * x)))


class SimLens:
    def __init__(self, x: float = 1.0):
        self._ln, self._v, self._t = math.log(x), 0.0, time.time()
        self._want, self._cmds, self._asked = 0.0, [], 0.0
        self._hist: list[tuple[float, float]] = []
        self._lock = threading.Lock()

    def _advance(self) -> None:
        now = time.time()
        while self._t < now:
            dt = min(0.005, now - self._t)
            self._t += dt
            while self._cmds and self._cmds[0][0] <= self._t:
                self._want = self._cmds.pop(0)[1]
            if self._want and self._t - self._asked > QUIET_S:
                self._want = 0.0
            step = FAST / RAMP_S * dt
            self._v += max(-step, min(step, self._want - self._v))
            self._ln += self._v * dt
            if not 0.0 <= self._ln <= math.log(MAX_X):
                self._ln, self._v = max(0.0, min(math.log(MAX_X), self._ln)), 0.0
            self._hist.append((self._t, self._ln))
        del self._hist[:-200]

    def x(self) -> float:
        with self._lock:
            self._advance()
            return math.exp(self._ln)

    def rate(self, v: float) -> None:
        with self._lock:
            self._advance()
            a = abs(v)
            s = 0.0 if a < SLOWEST else math.copysign(FAST if a >= FAST_FROM else SLOW, v)
            last = self._cmds[-1][1] if self._cmds else self._want
            self._asked = time.time()
            if s != last:
                self._cmds.append((self._asked + (START_S if s else STOP_S), s))

    def stop(self) -> None:
        self.rate(0.0)

    def status(self) -> dict:
        with self._lock:
            self._advance()
            ln = next((l for t, l in reversed(self._hist) if t <= self._t - READ_LATE_S), self._ln)
            return {"x": max(1.0, round(round(math.exp(ln) / STEP_X) * STEP_X, 1)), "min_x": 1.0, "max_x": MAX_X,
                    "moving": self._v != 0.0, "age_ms": int(READ_LATE_S * 1000)}


def routes(app, lens: SimLens) -> None:
    @app.post("/zoom/rate")
    def rate(d: dict):
        lens.rate(float(d.get("v") or 0.0))
        return {"ok": True}

    @app.post("/zoom/stop")
    def stop():
        lens.stop()
        return {"ok": True}

    @app.get("/zoom")
    def zoom():
        return lens.status()
