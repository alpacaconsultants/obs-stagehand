"""The safe zone: drive the head to its four edges, and it never points past them. No zone: no limits.

Each camera has its own on each head (rig.app["zones"], saved with the rig):

    {"<pan unit>+<tilt unit>": {"<the camera's uuid in OBS>": {"camera": name, "zone": {"tilt": [low, high],
                                                               "pan": [right, left], "set": "<date>"} or null}}}

null = answered "no limits". Not there = not answered yet: the panel asks, and until then there are no limits.
What holds the zone is response.py; here is only which one is in force: none while its edges are being driven or while
lining up, else that of the camera in use."""
from __future__ import annotations

import json
import shutil
import time
from datetime import date
from pathlib import Path

from .response import wrap

EDGES = (("top", 1), ("bottom", 1), ("left", 0), ("right", 0))     # the order they are asked in; pan 0, tilt 1
LEAST_DEG = 5.0             # two edges closer than this: the head was not driven in between
REST_S = 1.5                # "This is the edge" pressed just after letting go: so long for the head to stand
SAVED_S = 5.0               # the finished map stays in the panel so long
SHOT_OUT_DEG, HEAD_OUT_DEG = 0.25, 0.5      # further past an edge than this is outside (it stops within 0.1 of one)


def keep_old(path: Path) -> None:
    """A saved file from before the safe zone: a copy of it, once, before anything is written to it."""
    copy = path.with_name(path.stem + ".before-safe-zone.json")
    try:
        if not copy.exists() and "zones" not in (json.loads(path.read_text()).get("app") or {}):
            shutil.copy2(path, copy)
    except (OSError, ValueError, AttributeError):       # none yet, or not readable: the rig says so
        pass


def past(zone: dict | None, pan: float, tilt: float) -> float:
    """How far outside the zone this is, in degrees (0: inside, or no zone)."""
    if zone is None:
        return 0.0
    (right, left), (low, high) = zone["pan"], zone["tilt"]
    half = ((left - right) % 360.0) / 2
    return max(0.0, abs(wrap(pan - right - half)) - half, low - tilt, tilt - high)


class Zones:
    def __init__(self, rig):
        self.rig, self.side = rig, rig.sides[rig.roles[0]]
        rig.app.setdefault("zones", {})
        self.drive: dict | None = None      # its edges are being driven: {"i": which is next, "got": {edge: angle}, "msg"}
        self.lining = False
        self._saved, self._saved_t = {}, 0.0
        rig.zone_of = lambda side: self.in_force()
        self.apply()

    # -- which one --
    def _key(self) -> tuple[str, str] | None:
        pair, camera = self.side.pair or {}, self.rig.app.get("camera")
        return (f"{pair['pan']}+{pair['tilt']}", camera["uuid"]) if pair.get("pan") and pair.get("tilt") and camera else None

    def _entry(self) -> dict | None:
        k = self._key()
        return k and (self.rig.app["zones"].get(k[0]) or {}).get(k[1])

    @property
    def answered(self) -> bool:
        return self._entry() is not None

    @property
    def zone(self) -> dict | None:
        return (self._entry() or {}).get("zone")

    def in_force(self) -> dict | None:
        return None if self.drive is not None or self.lining else self.zone

    def apply(self) -> None:
        self.rig.apply_zone(self.side.role)

    def outside(self, shot: dict | None) -> bool:
        """Is this shot outside the zone of the camera in use?"""
        return shot is not None and past(self.zone, shot["pan"], shot["tilt"]) > SHOT_OUT_DEG

    # -- setting it --
    def start(self) -> None:
        self.drive, self._saved_t = {"i": 0, "got": {}, "msg": ""}, 0.0
        self.apply()

    def cancel(self) -> None:
        self.drive = None
        self.apply()

    def answer(self, zone: dict | None) -> None:
        head, camera = self._key()
        self.rig.app["zones"].setdefault(head, {})[camera] = {"camera": self.rig.app["camera"]["name"], "zone": zone}
        self.cancel()
        self.rig.save()

    def edge(self) -> str:
        """The head stands at the edge asked for. -> why not, or "". The fourth one saves the zone. (may take REST_S)"""
        d, safe = self.drive, self.side.safe
        if d is None:
            return "Start setting the safe zone first."
        if safe is None:
            return "The head is not connected."
        if safe.air_rate() != (0.0, 0.0):
            return "Moving…"
        w = safe.wait_rest(REST_S)
        if w is None:
            return "The head has not said where it is yet."
        if self.drive is not d:         # cancelled meanwhile
            return ""
        (key, axis), got = EDGES[d["i"]], d["got"]
        at = round((w.pan, w.tilt)[axis], 1)
        if (key == "bottom" and abs(got["top"] - at) < LEAST_DEG) or (
                key == "right" and not LEAST_DEG <= (got["left"] - at) % 360.0 <= 360.0 - LEAST_DEG):
            return "This is too close to the edge before. Drive the head further."
        got[key], d["msg"] = at, ""
        d["i"] += 1
        if d["i"] == len(EDGES):
            self._saved, self._saved_t = got, time.time()
            self.answer({"tilt": sorted((got["bottom"], got["top"])), "pan": [got["right"], got["left"]], "set": date.today().isoformat()})
        return ""

    def _all(self) -> list[dict]:
        """This head's zones, for every camera."""
        k = self._key()
        return [e["zone"] for e in (self.rig.app["zones"].get(k[0]) or {}).values() if e["zone"]] if k else []

    def old(self) -> None:
        """The head was switched off: these are from before."""
        for z in self._all():
            z["old"] = True

    def shift(self, pan: float, tilt: float, was_off: bool = False) -> None:
        """This head's angles count from somewhere else now: its zones go with it. was_off: only those from before it was switched off."""
        for z in [z for z in self._all() if z.get("old") or not was_off]:
            z.pop("old", None)
            z["pan"] = [round((v + pan) % 360.0, 1) for v in z["pan"]]
            z["tilt"] = [round(v + tilt, 1) for v in z["tilt"]]

    # -- the panel --
    def state(self, where: dict | None) -> dict:
        d, saved = self.drive, time.time() - self._saved_t < SAVED_S
        return {"answered": self.answered, "zone": self.zone, "phase": "drive" if d else "saved" if saved else "",
                "i": d["i"] if d else len(EDGES), "got": dict(d["got"]) if d else self._saved if saved else {}, "msg": d["msg"] if d else "",
                "outside": where is not None and past(self.in_force(), where["pan"], where["tilt"]) > HEAD_OUT_DEG}
