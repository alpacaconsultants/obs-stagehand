"""Top-down synthetic room for the two-head sim . No hardware.

World: metres, angles CCW from +x (seen from above). A head reading r (telemetry pan, grows to the
camera's LEFT = CCW) looks along world angle r + heading. Walls = a polyline; "paintings" = coloured
rectangles at positions along it (what a simulated person lines up on). The heads' positions and headings
are the hidden truth the fit has to recover (up to scale).

    room = Room2D(make_room("wall", sep=2.0))
    room.reading_of("B", X)          B's pan reading that looks at point X
    room.hit("A", reading)           where A's beam meets the walls (nearest), or None
    room.truth_b(a_reading)          B's reading that looks where A looks (the ideal follower)
    room.render("A", reading)        a BGR frame from that head's camera (pinhole, hfov 60)
"""

from __future__ import annotations

import math

import cv2
import numpy as np

D2R, R2D = math.pi / 180.0, 180.0 / math.pi
COLORS = [(40, 40, 210), (40, 170, 40), (200, 120, 30), (30, 200, 220), (180, 50, 180), (230, 230, 230),
          (20, 120, 240), (120, 60, 20)]

PX, Z_FLOOR, Z_TOP, WALL = 100, -1.2, 1.6, (196, 204, 208)     # the walls as pictures: pixels a metre, heights (m), colour


def wrapd(x: float) -> float:
    return ((x + 180.0) % 360.0) - 180.0


def make_room(case: str = "wall", sep: float = 2.0, seed: int = 4, wall_dist: float = 4.0) -> dict:
    """case: 'wall' (one straight wall wall_dist in front of A, B sep metres to A's right, both facing it),
    'corner' (two walls meeting in front-left), 'colocated' (B 3 cm from A). Hidden headings: A 25 deg,
    B -62 deg (the pan reading 0 of each head looks that way)."""
    rng = np.random.default_rng(seed)
    hA, hB = 25.0, -62.0
    fwd = np.array([math.cos(hA * D2R), math.sin(hA * D2R)])
    left = np.array([-fwd[1], fwd[0]])
    if case == "colocated":
        PB = 0.03 * (-left)
    else:
        PB = sep * (-left) + 0.3 * fwd           # sep m to A's right, a little forward
    c = wall_dist * fwd
    if case == "corner":
        corner = c + 2.2 * left
        walls = [c - 10.0 * left, corner, corner - 6.0 * fwd + 0.9 * left]
        pos = [-3.6, -2.0, -0.7, 0.6, 1.6, 2.6, 3.4, 4.3]      # along the polyline, from the corner (m)
    else:
        walls = [c - 12.0 * left, c + 12.0 * left]
        pos = [-3.0, -1.5, 0.0, 1.4, 3.0]
    room = {"case": case, "A": {"pos": [0.0, 0.0], "heading": hA}, "B": {"pos": [float(PB[0]), float(PB[1])], "heading": hB},
            "walls": [[float(v[0]), float(v[1])] for v in walls], "paintings": []}
    r = Room2D(room)
    for i, s in enumerate(pos):
        X = r.along(s)
        room["paintings"].append({"id": i, "x": float(X[0]), "y": float(X[1]), "color": list(COLORS[i % len(COLORS)]),
                                  "w": 0.45, "z0": float(rng.uniform(-0.2, 0.2)), "h": 0.5})
    return room


class Room2D:
    def __init__(self, spec: dict):
        self.spec = spec
        self.P = {k: np.array(spec[k]["pos"], float) for k in ("A", "B")}
        self.h = {k: float(spec[k]["heading"]) for k in ("A", "B")}
        self.V = np.array(spec["walls"], float)
        self.paintings = spec.get("paintings", [])
        seg = np.diff(self.V, axis=0)
        self._len = np.linalg.norm(seg, axis=1)
        self._pics = None
        self._s0 = np.concatenate([[0.0], np.cumsum(self._len)])

    def along(self, s: float) -> np.ndarray:
        """Point s metres along the polyline from its first INNER vertex (the corner) or the middle of one wall."""
        if len(self.V) == 2:
            mid = 0.5 * self._len[0]
            t = mid + s
            return self.V[0] + (self.V[1] - self.V[0]) * (t / self._len[0])
        t = self._s0[1] + s
        k = int(np.clip(np.searchsorted(self._s0, t) - 1, 0, len(self._len) - 1))
        return self.V[k] + (self.V[k + 1] - self.V[k]) * ((t - self._s0[k]) / self._len[k])

    def cast(self, origin: np.ndarray, ang_deg) -> tuple[np.ndarray, np.ndarray]:
        """Nearest wall hit per ray: (distance, position along the polyline in m); inf where none."""
        ang = np.atleast_1d(np.asarray(ang_deg, float)) * D2R
        d = np.stack([np.cos(ang), np.sin(ang)], -1)
        best = np.full(len(ang), np.inf)
        spos = np.full(len(ang), np.nan)
        for k in range(len(self.V) - 1):
            p, q = self.V[k], self.V[k + 1]
            e = q - p
            den = d[:, 0] * (-e[1]) - d[:, 1] * (-e[0])
            w = p - origin
            with np.errstate(divide="ignore", invalid="ignore"):
                t = (w[0] * (-e[1]) - w[1] * (-e[0])) / den
                u = (d[:, 0] * w[1] - d[:, 1] * w[0]) / den
            ok = (np.abs(den) > 1e-12) & (t > 1e-6) & (u >= 0) & (u <= 1) & (t < best)
            best = np.where(ok, t, best)
            spos = np.where(ok, self._s0[k] + u * self._len[k], spos)
        return best, spos

    def world(self, head: str, reading) -> np.ndarray:
        return np.asarray(reading, float) + self.h[head]

    def hit(self, head: str, reading: float) -> np.ndarray | None:
        dist, _ = self.cast(self.P[head], self.world(head, reading))
        if not np.isfinite(dist[0]):
            return None
        a = float(self.world(head, reading)) * D2R
        return self.P[head] + dist[0] * np.array([math.cos(a), math.sin(a)])

    def reading_of(self, head: str, X) -> float:
        d = np.asarray(X, float) - self.P[head]
        return (math.degrees(math.atan2(d[1], d[0])) - self.h[head]) % 360.0

    def truth_b(self, a_reading: float, a: str = "A", b: str = "B") -> float | None:
        X = self.hit(a, a_reading)
        return None if X is None else self.reading_of(b, X)

    def painting_readings(self) -> list[tuple[int, float, float]]:
        return [(p["id"], self.reading_of("A", (p["x"], p["y"])), self.reading_of("B", (p["x"], p["y"])))
                for p in self.paintings]

    # -- camera ------------------------------------------------------------------------------
    def _wall_picture(self, k: int) -> np.ndarray:
        """Wall k as a flat picture, PX pixels a metre, from Z_FLOOR to Z_TOP: plain wall, skirting, the paintings."""
        n, zpx = int(self._len[k] * PX), lambda z: int(round((Z_TOP - z) * PX))
        img = np.empty((zpx(Z_FLOOR), n, 3), np.uint8)
        rows = np.linspace(1.04, 0.90, img.shape[0])[:, None, None]
        img[:] = np.clip(np.array(WALL, float) * rows, 0, 255).astype(np.uint8)
        for x in range(0, n, int(1.2 * PX)):                        # panel joints: something to see the turning by
            cv2.line(img, (x, 0), (x, img.shape[0]), tuple(int(c * 0.90) for c in WALL), 1, cv2.LINE_AA)
        img[zpx(Z_FLOOR + 0.10):] = tuple(int(c * 0.72) for c in WALL)
        for i, p in enumerate(self.paintings):
            s = self._s_of(np.array([p["x"], p["y"]])) - self._s0[k]
            if not 0 <= s <= self._len[k]:
                continue
            c, half = int(s * PX), int(p["w"] / 2 * PX)
            y0, y1 = zpx(p["z0"] + p["h"]), zpx(p["z0"])
            cv2.rectangle(img, (c - half - 5, y0 - 3), (c + half + 7, y1 + 9), tuple(int(v * 0.8) for v in WALL), -1)  # shadow
            cv2.rectangle(img, (c - half - 5, y0 - 5), (c + half + 5, y1 + 5), (38, 34, 32), -1)
            cv2.rectangle(img, (c - half, y0), (c + half, y1), tuple(int(v) for v in p["color"]), -1)
            m = (y0 + y1) // 2
            cv2.circle(img, (c, m), int(half * 0.62), (245, 245, 245), 3, cv2.LINE_AA)
            cv2.circle(img, (c, m), 4, (245, 245, 245), -1, cv2.LINE_AA)
            sign = img[y1 + 16:y1 + 50, c - 15:c + 15][:, ::-1].copy()     # the picture is seen from its back: mirrored
            cv2.putText(sign, str(len(self.paintings) - i), (6, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (60, 56, 52), 2, cv2.LINE_AA)
            img[y1 + 16:y1 + 50, c - 15:c + 15] = sign[:, ::-1]
        return img

    def render(self, head: str, reading: float, w: int = 320, h: int = 180, hfov: float = 60.0) -> np.ndarray:
        """What the camera on that head sees (a pinhole camera; each wall a plane, so a homography)."""
        if self._pics is None:
            self._pics = [self._wall_picture(k) for k in range(len(self._len))]
        f = (w / 2.0) / math.tan(hfov / 2.0 * D2R)
        a = float(self.world(head, reading)) * D2R
        fwd, right = np.array([math.cos(a), math.sin(a)]), np.array([math.sin(a), -math.cos(a)])
        img = np.empty((h, w, 3), np.uint8)
        img[: h // 2], img[h // 2:] = (58, 52, 48), (74, 70, 66)      # beyond the walls; the floor
        cols = np.degrees(np.arctan((w / 2.0 - np.arange(w) - 0.5) / f))
        seen, spos = self.cast(self.P[head], math.degrees(a) + cols)
        for k, pic in enumerate(self._pics):
            on = np.isfinite(seen) & (spos >= self._s0[k]) & (spos <= self._s0[k + 1])
            if not on.any():
                continue
            u = (self.V[k + 1] - self.V[k]) / self._len[k]
            p0 = self.V[k] - self.P[head]
            # picture (x, y) -> wall point p0 + u x/PX at height Z_TOP - y/PX -> pixel
            H = np.array([[f * (u @ right) / PX, 0.0, f * (p0 @ right)], [0.0, f / PX, -f * Z_TOP],
                          [(u @ fwd) / PX, 0.0, p0 @ fwd]])
            H = np.array([[1, 0, w / 2.0], [0, 1, h / 2.0], [0, 0, 1.0]]) @ H
            wall = cv2.warpPerspective(pic, H, (w, h), flags=cv2.INTER_LINEAR, borderValue=(1, 1, 1))
            wall[:, ~on] = 1
            cv2.copyTo(wall, cv2.inRange(wall, (8, 8, 8), (255, 255, 255)), img)
        return img

    def render_ptz(self, head: str, reading: float, tilt: float, hfov: float, w: int = 640, h: int = 360) -> np.ndarray:
        """The same camera on a pan and tilt head with a zoom: render() with the picture turned up by `tilt` degrees."""
        if self._pics is None:
            self._pics = [self._wall_picture(k) for k in range(len(self._len))]
        f, a, t = (w / 2.0) / math.tan(hfov / 2.0 * D2R), float(self.world(head, reading)) * D2R, tilt * D2R
        fwd, right = np.array([math.cos(a), math.sin(a)]), np.array([math.sin(a), -math.cos(a)])
        # level axes (right, down, forward) -> the tilted camera's
        R = np.array([[1, 0, 0], [0, math.cos(t), math.sin(t)], [0, -math.sin(t), math.cos(t)]])
        K = np.array([[f, 0, w / 2.0], [0, f, h / 2.0], [0, 0, 1.0]])
        img = np.empty((h, w, 3), np.uint8)
        horizon = int(np.clip(h / 2.0 + f * math.tan(t), 0, h))
        img[:horizon], img[horizon:] = (58, 52, 48), (74, 70, 66)
        for k, pic in enumerate(self._pics):
            u = (self.V[k + 1] - self.V[k]) / self._len[k]
            p0 = self.V[k] - self.P[head]
            H = K @ R @ np.array([[(u @ right) / PX, 0.0, p0 @ right], [0.0, 1.0 / PX, -Z_TOP], [(u @ fwd) / PX, 0.0, p0 @ fwd]])
            wall = cv2.warpPerspective(pic, H, (w, h), flags=cv2.INTER_LINEAR, borderValue=(1, 1, 1))
            back = np.linalg.inv(H)[2]              # what is behind the camera comes out with a negative depth
            ahead = (back[0] * np.arange(w)[None] + back[1] * np.arange(h)[:, None] + back[2]) > 0
            on = cv2.inRange(wall, (8, 8, 8), (255, 255, 255)) & np.where(ahead, 255, 0).astype(np.uint8)
            cv2.copyTo(wall, on, img)
        return img

    def _s_of(self, X: np.ndarray) -> float:
        best, sb = np.inf, 0.0
        for k in range(len(self.V) - 1):
            p, q = self.V[k], self.V[k + 1]
            e = q - p
            u = float(np.clip((X - p) @ e / (e @ e), 0, 1))
            d = float(np.linalg.norm(p + u * e - X))
            if d < best:
                best, sb = d, self._s0[k] + u * self._len[k]
        return sb
