"""The quick checks: python -m stagehand_app.tests (about five minutes; no hardware, no OBS, no page); with
the name of a part (motion, director, safezone, covered, camera, change, prompter, older) only that one.

The real driver, edelkrone's real SDK, lens control, motion and director run on a simulated radio with a pan and tilt head and
a lens behind it (simradio.py, simrig.py), and on a small stand-in for OBS that keeps scenes, items and filters."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from starlette.requests import Request

from . import director as director_module
from . import drawn as drawn_module
from .director import Director
from .motion import LOST, Mover, Shot
from .obslink import ObsError
from .response import wrap
from .simrig import make, start
from .zones import keep_old

FAILED = []


def check(what: str, ok: bool, more: object = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}  {more}", flush=True)
    if not ok:
        FAILED.append(what)


def until(cond, longest: float = 20.0) -> bool:
    t = time.time()
    while time.time() - t < longest:
        if cond():
            return True
        time.sleep(0.01)
    return False


class FakeOBS:
    """What the director asks of OBS, answered from memory; `changes` is what viewers would notice: (time, scene, opacity)."""
    last: "FakeOBS"

    def __init__(self, on_event, on_up, on_down, password="", say=print):
        FakeOBS.last = self
        self.on_event, self.on_up, self.on_down, self.up, self.why, self.needs_password = on_event, on_up, on_down, True, "", False
        self.scenes = {n: [{"sceneItemId": 1, "sourceUuid": "cam", "sourceName": "Camera", "inputKind": "browser_source"},
                           {"sceneItemId": 2, "sourceUuid": "logo", "sourceName": "Logo", "inputKind": "image_source"}] for n in "abc"}
        self.program, self.opacity, self.n = "a", {}, 10
        self.filters: dict[str, list[dict]] = {}            # source uuid -> its filters, in their order
        self.inputs = {"cam": ("Camera", "browser_source", {}), "cam2": ("Phone", "browser_source", {})}     # uuid -> (name, kind, settings)
        self.pressed: list[str] = []
        self.sizes: dict[str, tuple[int, int]] = {}         # uuid -> the size of its picture, if not 1920 x 1080
        self.refuse = lambda what, d: False                 # OBS says no
        self.asked: list[str] = []
        self.live = False
        self.rec, self.rec_as = "STOPPED", "asked"      # as in RecordStateChanged; asked, refused, silent (it says yes and does nothing), slow
        self.rec_asked: list[str] = []
        self.studio, self.preview = False, None
        self.on_inputs = lambda: None
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro, timeout=10.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        self.up = False

    def air(self, scene: str) -> None:
        self.program = scene
        self.run(self.on_event("CurrentProgramSceneChanged", {"sceneUuid": scene, "sceneName": scene.upper()}))

    async def recording(self, *states: str) -> None:
        for n, s in enumerate(states):
            await asyncio.sleep(0.12 * bool(n))
            self.rec = s
            await self.on_event("RecordStateChanged", {"outputActive": s in ("STARTED", "RESUMED"), "outputState": f"OBS_WEBSOCKET_OUTPUT_{s}", "outputPath": None})

    def duplicate(self, scene: str, new: str) -> None:
        """As OBS 32 does it: the same sources in the copy, the copy on air, and the event for it names the scene before."""
        self.scenes[new] = [dict(i) for i in self.scenes[scene]]
        self.run(self.on_event("SceneCreated", {"sceneUuid": new, "sceneName": new.upper()}))
        before, self.program = self.program, new
        self.run(self.on_event("CurrentProgramSceneChanged", {"sceneUuid": before, "sceneName": before.upper()}))

    def delete(self, scene: str, then: str) -> None:
        del self.scenes[scene]
        self.air(then)
        self.run(self.on_event("SceneRemoved", {"sceneUuid": scene, "sceneName": scene.upper()}))

    def covers(self, scene: str) -> list[str]:
        return [i["sourceUuid"] for i in self.scenes[scene] if i["sourceName"].startswith("Cover: ")]

    def cover(self, scene: str) -> float | None:
        c = self.covers(scene)
        return self.opacity[c[0]] if c else None

    def unplug(self, scene: str, uuid: str) -> None:
        """Somebody deletes a source from a scene; with the last one the source itself is gone."""
        self.scenes[scene] = [i for i in self.scenes[scene] if i["sourceUuid"] != uuid]
        if not any(i["sourceUuid"] == uuid for s in self.scenes.values() for i in s):
            self.inputs.pop(uuid, None)
            self.on_inputs()
        self.run(self.on_event("SceneItemRemoved", {"sceneUuid": scene}))

    async def tell(self, what, **d):
        await self.call(what, **d)

    def size(self, uuid: str) -> dict:
        return dict(zip(("sourceWidth", "sourceHeight"), self.sizes.get(uuid, (1920, 1080))))

    async def call(self, what, **d):
        self.asked.append(what)
        if self.refuse(what, d):
            raise ObsError(f"{what}: 702")
        if what == "GetSceneList":
            return {"scenes": [{"sceneUuid": s, "sceneName": s.upper()} for s in reversed(self.scenes)],
                    "currentProgramSceneUuid": self.program, "currentPreviewSceneUuid": self.preview if self.studio else None}
        if what in ("GetSceneItemList", "GetGroupSceneItemList"):
            return {"sceneItems": [{**i, "sceneItemIndex": n, "sceneItemEnabled": i.get("enabled", True), "sceneItemTransform": {
                "positionX": 0.0, "scaleX": 1.0, "scaleY": 1.0, **self.size(i["sourceUuid"]), "boundsType": "OBS_BOUNDS_NONE", **i.get("transform", {})}} for n, i in enumerate(self.scenes[d["sceneUuid"]])]}
        if what == "CreateInput" and not d["inputName"].startswith("Cover: "):
            if any(d["inputName"] == n for n, _, _ in self.inputs.values()):
                raise ObsError("CreateInput: A source already exists by that input name.")
            self.n += 1
            self.inputs[f"in{self.n}"] = (d["inputName"], d["inputKind"], d["inputSettings"])
            self.scenes[d["sceneUuid"]].append({"sceneItemId": self.n, "sourceUuid": f"in{self.n}", "sourceName": d["inputName"], "inputKind": d["inputKind"]})
            self.on_inputs()
            return {"inputUuid": f"in{self.n}", "sceneItemId": self.n}
        if what == "CreateScene":
            u = d["sceneName"].lower()
            self.scenes[u] = []
            await self.on_event("SceneCreated", {"sceneUuid": u, "sceneName": d["sceneName"]})
            return {"sceneUuid": u}
        if what == "SetCurrentProgramScene":
            before, self.program = self.program, d["sceneUuid"]
            if self.studio:             # "Swap preview and program scenes", as OBS is set at first
                self.preview = before
                await self.on_event("CurrentPreviewSceneChanged", {"sceneUuid": before})
            await self.on_event("CurrentProgramSceneChanged", {"sceneUuid": self.program, "sceneName": self.program.upper()})
        if what == "SetCurrentPreviewScene":
            self.preview = d["sceneUuid"]
            await self.on_event("CurrentPreviewSceneChanged", {"sceneUuid": self.preview})
        if what in ("GetStreamStatus", "GetRecordStatus"):
            return {"outputActive": self.live if what == "GetStreamStatus" else self.rec not in ("STOPPED", "STARTING"), "outputPaused": self.rec == "PAUSED"}
        if what in ("StartRecord", "StopRecord", "ResumeRecord"):
            self.rec_asked.append(what)
            if self.rec_as == "refused" or (what == "StartRecord") != (self.rec == "STOPPED"):
                raise ObsError(f"{what}: 500")
            if self.rec_as != "silent":
                asyncio.ensure_future(self.recording(*{"StartRecord": ("STARTING", "STARTED"), "StopRecord": ("STOPPING", "STOPPED"), "ResumeRecord": ("RESUMED",)}[what]))
            return {}
        if what == "CreateSceneItem":
            self.n += 1
            name, kind, _ = self.inputs[d["sourceUuid"]]
            self.scenes[d["sceneUuid"]].append({"sceneItemId": self.n, "sourceUuid": d["sourceUuid"], "sourceName": name, "inputKind": kind})
            return {"sceneItemId": self.n}
        if what == "SetSceneItemTransform":
            next(i for i in self.scenes[d["sceneUuid"]] if i["sceneItemId"] == d["sceneItemId"])["transform"] = d["sceneItemTransform"]
        if what == "GetSceneItemTransform":
            return {"sceneItemTransform": self.size(next(i["sourceUuid"] for i in self.scenes[d["sceneUuid"]] if i["sceneItemId"] == d["sceneItemId"]))}
        if what in ("SetSceneItemEnabled", "SetSceneItemLocked"):
            next(i for i in self.scenes[d["sceneUuid"]] if i["sceneItemId"] == d["sceneItemId"])[what[12:].lower()] = d["sceneItemEnabled" if what[12:] == "Enabled" else "sceneItemLocked"]
        if what == "GetVideoSettings":
            return {"baseWidth": 1920, "baseHeight": 1080}
        if what == "PressInputPropertiesButton":
            self.pressed.append(d["inputUuid"])
        if what == "GetInputSettings" and d["inputUuid"] in self.inputs:
            return {"inputSettings": self.inputs[d["inputUuid"]][2]}
        if what == "CreateInput":
            self.n += 1
            self.scenes[d["sceneUuid"]].append({"sceneItemId": self.n, "sourceUuid": f"cover{self.n}", "sourceName": d["inputName"],
                                                "inputKind": d["inputKind"], "settings": d["inputSettings"]})
            return {"inputUuid": f"cover{self.n}", "sceneItemId": self.n}
        if what == "RemoveInput":
            for k, items in self.scenes.items():
                self.scenes[k] = [i for i in items if i["sourceUuid"] != d["inputUuid"]]
        if what == "RemoveSceneItem":
            self.scenes[d["sceneUuid"]] = [i for i in self.scenes[d["sceneUuid"]] if i["sceneItemId"] != d["sceneItemId"]]
            left = {i["sourceUuid"] for s in self.scenes.values() for i in s}
            for u in [u for u in self.inputs if u not in left and u not in ("cam", "cam2")] if not d.get("keep") else []:
                self.inputs.pop(u)
                self.on_inputs()
        if what == "SetInputSettings":
            for i in (i for s in self.scenes.values() for i in s if i["sourceUuid"] == d["inputUuid"]):
                i["settings"] = {**i["settings"], **d["inputSettings"]}
        if what == "SetSourceFilterSettings" and not any(i["sourceUuid"] == d["sourceUuid"] for s in self.scenes.values() for i in s):
            raise ObsError("no such source")
        if "SourceFilter" in what:
            of = self.filters.setdefault(d["sourceUuid"], [])
            f = next((f for f in of if f["filterName"] == d.get("filterName")), None)
            if what == "GetSourceFilterList":
                return {"filters": [{**f, "filterIndex": n} for n, f in enumerate(of)]}
            if (f is None) != (what == "CreateSourceFilter") or any(f["filterName"] == d.get("newFilterName") for f in of):
                raise ObsError(f"{what}: {'601' if f else '600'}")
            if what == "SetSourceFilterName":
                f["filterName"] = d["newFilterName"]
            else:
                if f is None:
                    f = {"filterName": d["filterName"], "filterKind": d["filterKind"], "filterEnabled": True, "filterSettings": {}}
                    of.append(f)
                f["filterSettings"] = {**f["filterSettings"], **d["filterSettings"]}
                self.opacity[d["sourceUuid"]] = f["filterSettings"]["opacity"]
        if what == "SetSceneItemIndex":
            items = self.scenes[d["sceneUuid"]]
            i = next(i for i in items if i["sceneItemId"] == d["sceneItemId"])
            items.remove(i)
            items.insert(d["sceneItemIndex"], i)
        if what == "GetInputSettings":
            return {"inputSettings": next(i["settings"] for s in self.scenes.values() for i in s if i["sourceUuid"] == d["inputUuid"])}
        if what == "GetSourceScreenshot":
            import cv2
            import numpy as np
            if d["imageFormat"] == "png":       # a background is solid, a title is not
                a = np.full((36, 64, 4), 255 if d["sourceUuid"].startswith("back") else 100, np.uint8)
                return {"imageData": "data:image/png;base64," + base64.b64encode(cv2.imencode(".png", a)[1]).decode()}
            return {"imageData": "data:image/jpg;base64," + base64.b64encode(cv2.imencode(".jpg", np.zeros((90, 160, 3), np.uint8))[1]).decode()}
        return {"GetStudioModeEnabled": {"studioModeEnabled": self.studio}, "GetSceneCollectionList": {"currentSceneCollectionName": "test"},
                "GetInputList": {"inputs": [{"inputUuid": u, "inputName": n, "inputKind": k} for u, (n, k, _) in self.inputs.items()]
                                 + [{"inputUuid": u, "inputName": n, "inputKind": k} for u, n, k in sorted({
                                    (i["sourceUuid"], i["sourceName"], i["inputKind"]) for s in self.scenes.values() for i in s if i["sourceName"].startswith("Cover: ")})]}}.get(what, {})


def off(sim, shot: Shot) -> float:
    p, t, _ = sim.truth()
    return max(abs((p + shot.pan + 180) % 360 - 180), abs(t - shot.tilt))


def near(sim, shot: Shot, deg: float = 0.6) -> bool:
    return off(sim, shot) < deg and (not shot.zoom or abs(sim.truth()[2] / shot.zoom - 1) < 0.07)


def motion() -> None:
    try:
        moves()
    except Exception as e:  # noqa: BLE001 - a thread that ends must not pass as ok
        check(f"motion: {type(e).__name__}", False, e)


def moves() -> None:
    rig, sim = make(Path(tempfile.mkdtemp()))
    side, m, got = rig.sides["A"], Mover(rig, say=lambda s: None).begin(), []

    def ok(what, good, more=""):
        check(f"motion: {what}", good, more)

    def go(shot, wait=True):
        got.clear()
        t = time.time()
        m.go(shot, lambda done, why: got.append((done, why)))
        if wait:
            until(lambda: got, 26)
        return f"{off(sim, shot):.2f} deg beside, {time.time() - t:.1f} s, {got}"

    def stands(secs=0.4) -> bool:
        w = sim.truth()
        time.sleep(secs)
        return all(abs(x - y) < 0.05 for x, y in zip(w, sim.truth()))

    def turning() -> bool:
        return until(lambda: abs(sim.pan.motor_dps()) > 5.0, 6)

    def sent(what: str, since: int) -> list:
        return [v for _, w, v in sim.head.sent[since:] if w == what]
    try:
        wide, product = Shot(355.5, 9.5, 1.0), Shot(0.0, 0.0, 6.46)     # as far apart as the shots that were missed
        for what, shot in (("to a shot, the very first move", wide), ("back", product), ("and again", wide), ("a small move", Shot(355.0, 8.5, 1.0)),
                           ("a big move", Shot(40.0, -20.0, 5.0))):
            n = len(sim.head.sent)
            more = go(shot)
            by = "angle" if what == "a small move" else "move"
            ok(what, got[0][0] and near(sim, shot, 0.35), more)
            ok(f"  by the SDK's {'move.to()' if by == 'angle' else 'stored pose'}, no joystick",
               sent(by, n) and not sent("joystick", n) and (by == "move" or not sent("move", n)), sim.head.sent[n:][-1][1:])
        took = {}
        for speed in (0.2, 1.0):
            m.speed = lambda v=speed: v
            go(Shot(0.0, 0.0, None))
            took[speed] = m.times["took"]
            go(Shot(40.0, 0.0, None))
        m.speed = lambda: 0.7
        ok("Move speed: slower takes longer", took[0.2] > took[1.0] + 3.0, took)
        go(Shot(330.0, 10.0, 1.0), wait=False)
        turning()
        more = go(product)
        ok("a newer shot on the way wins, though it has to turn round", got[0][0] and near(sim, product, 0.35), more)

        rig.zone_of = lambda s: {"pan": [335.0, 25.0], "tilt": [-15.0, 15.0]}
        rig.apply_zone("A")
        past, end = [0.0], threading.Event()

        def watch():
            while not end.wait(0.005):
                p, t, _ = sim.truth()
                past[0] = max(past[0], abs(p) - 25.0, abs(t) - 15.0)
        threading.Thread(target=watch, daemon=True).start()
        corner = Shot(335.0, 15.0, 1.0)
        more = go(corner)
        ok("a shot at the limits", got[0][0] and near(sim, corner, 0.45) and past[0] < 0.1, f"{more}, {past[0]:.2f} past")
        go(Shot(332.0, 0.0, 1.0))
        ok("a shot outside them is refused, nothing moves", not got[0][0] and "outside" in got[0][1] and stands(), got)
        for y in (1, -1):
            t = time.time()
            while time.time() - t < 3.5:
                side.safe.drive(-20.0, 20.0 * y)
                time.sleep(0.03)
        side.safe.stop()
        ok("by hand against the limits: not past them", past[0] < 0.3, f"{past[0]:.2f} past")
        end.set()

        rig.on_stop = lambda why: m.stop()
        rig.on_head = lambda role, head: head or m.lost()
        go(Shot(340.0, 10.0, 5.0), wait=False)
        turning()
        fast, t = abs(sim.pan.motor_dps()), time.time()
        rig.stop()
        until(lambda: abs(sim.pan.motor_dps()) < 0.05, 5)
        t = time.time() - t
        ok("Stop on the way: it stands, no arrival said", stands(1.5) and off(sim, Shot(340.0, 10.0, 5.0)) > 1.0 and not got, f"it went {fast:.0f} deg/s, stood after {t:.2f} s")
        for deaf in (False, True):
            sim.head.deaf = deaf
            for wait in (0.1, 0.8, 1.6):            # the SDK is still asking; it sends the move; the head has it but stands
                go(product)
                go(Shot(340.0, 10.0, 1.0), wait=False)
                time.sleep(wait)
                rig.stop()
                time.sleep(5.5)
                far = off(sim, product)
                ok(f"Stop {wait} s after a scene change{', on a head that starts all the same' if deaf else ''}: no move comes later", far < 15.0 and stands(1.5) and not got, f"{far:.1f} deg on, {got}")
        sim.head.deaf = False

        rig.zone_of = lambda s: None
        rig.apply_zone("A")
        go(product)
        go(Shot(320.0, 0.0, 1.0), wait=False)
        turning()
        rig.on_drive = m.cancel
        t = time.time()
        while time.time() - t < 3.0:
            rig.drive("A", x=-0.8)
            time.sleep(0.05)
        rig.drive("A")
        time.sleep(1.2)
        ok("the stick on the way: the move ends, then the hand drives", sim.pan.pan() > -20.0 and side.safe.air_rate() == (0.0, 0.0) and stands() and not got, sim.truth())

        go(product)
        go(Shot(320.0, 0.0, 1.0), wait=False)
        turning()
        held = m.slots.held
        sim.head.link.drop()
        ok("connection lost on the way: said plainly", until(lambda: got, 5) and got[0] == (False, LOST) and m.adrift, got)
        ok("  the head goes on to its end by itself", until(lambda: off(sim, Shot(320.0, 0.0, 1.0)) < 0.3, 8), sim.truth())
        ok("  back again: its poses are still known", until(lambda: side.state == "on" and not m.adrift, 45) and m.slots.held == held, m.slots.held)

        places = [Shot(10.0 * k, 0.0, None) for k in range(14)]
        m.wanted = lambda: [m.place(q.pan, q.tilt) for q in places]
        w = sim.truth()
        until(lambda: len(m.slots.held) == 12 and not m.slots.missing(m.wanted()), 60)
        ok("14 shots, 12 slots: the first 12 are put in, nothing moves", len(sim.head.slots) == 12 and stands() and off(sim, Shot(320.0, 0.0, None)) < 0.3 and w == sim.truth())
        fine = [go(q) and got[0][0] and off(sim, q) < 0.35 for q in (places[12], places[13], places[0], places[12])]
        ok("  and each one is reached", all(fine), (fine, m.slots.held))

        sim.pan.gain = sim.tilt.gain = 0.0
        more = go(Shot(300.0, 0.0, None))
        ok("a head that can not turn: it says so", not got[0][0] and "did not get there" in got[0][1], more)
    finally:
        m.close()
        rig.close()


def direct(rig, folder: Path) -> tuple[Director, FakeOBS]:
    director_module.ObsLink, director_module.ROOT = FakeOBS, folder
    d = Director(rig)
    obs = FakeOBS.last
    obs.run(d._up())
    return d, obs


def use(d, uuid: str | None) -> None:
    """The camera is this source in OBS, chosen by the version before."""
    d.app["camera"] = uuid and {"uuid": uuid, "name": FakeOBS.last.inputs[uuid][0]}
    d.zones.apply()
    d.rig.save()
    d.obs.run(d._covers())


def scenes(rig, sim, d, obs) -> None:
    use(d, "cam")
    shots = {"a": Shot(0.0, 0.0, 1.0), "b": Shot(335.0, -10.0, 5.0), "c": Shot(16.0, -3.0, 2.7)}
    for s, shot in shots.items():
        obs.air(s)
        done = []
        d.mover.go(shot, lambda ok, why: done.append(ok))
        until(lambda: done)
        r = obs.run(d.save())
        if not r["ok"]:
            check(f"save {s}", False, r)
    check("each saved shot is one of the head's stored poses, at its angles", all(
        any(abs(p + s["pan"] - 360 * s["turn"]) < 0.02 and abs(t - s["tilt"]) < 0.02 for p, t in sim.head.slots.values()) for s in d.app["shots"].values()), sim.head.slots)
    check("three shots saved, each with its still", all((d.stills / d.app["shots"][s]["still"]).is_file() for s in shots))
    order = [i["sourceName"] for i in obs.scenes["a"]]
    check("the cover: straight above the camera, under the logo", order == ["Camera", "Cover: A", "Logo"], order)
    check("off air it is up already, on air it is down", obs.cover("a") == obs.cover("b") == 1.0 and until(lambda: obs.cover("c") == 0.0, 2))

    obs.air("b")
    seen_early = []
    while d.going == "b":
        if obs.cover("b") < 1.0 and not near(sim, shots["b"]):
            seen_early.append(sim.truth())
        time.sleep(0.01)
    check("covered until the camera is there", not seen_early and near(sim, shots["b"]))
    check("then the live picture", until(lambda: obs.cover("b") == 0.0, 2))
    obs.air("a")
    time.sleep(0.8)
    obs.air("c")
    check("a second scene on the way: stays covered, the first one's is up again", obs.cover("c") == 1.0 and obs.cover("a") == 1.0)
    check("and that one's shot arrives", until(lambda: obs.cover("c") == 0.0) and near(sim, shots["c"]))
    obs.air("b")
    until(lambda: abs(sim.pan.motor_dps()) > 1)
    rig.stop()
    check("Stop: live at once, and it stands", until(lambda: obs.cover("b") == 0.0, 1.5) and d.going is None)
    pressed(rig, sim, d, obs, shots)
    copies(d, obs, sim, shots)
    obs.air("a")
    until(lambda: obs.cover("a") == 0.0)
    d.mover.go = lambda shot, done: setattr(d.mover, "until", time.time() + 3.0)        # it hangs: no word how it ended
    t = time.time()
    obs.air("b")
    until(lambda: obs.cover("b") == 0.0)
    check("the mover hangs: live once every move would be over", 3.0 <= time.time() - t < 5.0, f"{time.time() - t:.1f} s")
    rig.stop()                                  # what is chosen on the way is done after it
    obs.run(d.set({"scene": "a", "scene_cover": "live"}))
    check("Real move: no cover at all", obs.cover("a") is None)
    d.close()


def copies(d, obs, sim, shots) -> None:
    """A scene duplicated in OBS is a new scene without a shot, and leaves the first one alone."""
    def state(s):
        return obs.covers(s), dict(d.app["shots"][s])
    obs.air("a")
    until(lambda: d.going is None and obs.cover("a") == 0.0)
    for kind in ("still", "animation", "live"):
        obs.run(d.set({"scene": "a", "scene_cover": kind}))
        before, new = state("a"), "a " + kind
        obs.duplicate("a", new)
        seen = until(lambda: d.current() == new, 1)
        obs.run(d._covers())
        check(f"duplicate, {kind}: the panel is about the copy, which has no shot and no cover",
              seen and new not in d.app["shots"] and not obs.covers(new), (d.current(), obs.covers(new)))
        check("  the first one keeps its shot and its cover", state("a") == before and len(before[0]) == (kind != "live"))
        done = []
        d.mover.go(Shot(5.0, -2.0, 1.4), lambda ok, why: done.append(ok))
        until(lambda: done)
        r = obs.run(d.save())
        names = [i["sourceName"] for i in obs.scenes[new]]
        check("  Save makes the copy's own shot, still and cover", r["ok"] and state("a") == before and new in d.app["shots"]
              and d.app["shots"][new]["still"] != before[1]["still"] and f"Cover: {new.upper()}" in names, (r["msg"], names))
        obs.delete(new, "a")
        obs.run(d._covers())
        check("  the copy deleted: the first one still has everything, and the camera goes there",
              state("a") == before and until(lambda: d.going is None and near(sim, shots["a"])))
        obs.air("a")
    obs.run(d.set({"scene": "a", "scene_cover": "still"}))
    obs.scenes["plain"] = [dict(i) for i in obs.scenes["b"] if not i["sourceName"].startswith("Cover: ")]
    obs.air("b")
    until(lambda: abs(sim.pan.motor_dps()) > 1)
    obs.air("plain")
    time.sleep(1.2)
    w = sim.truth()
    time.sleep(0.4)
    check("to a scene without a shot during a move: the camera stays put", d.going is None and all(abs(x - y) < 0.05 for x, y in zip(w, sim.truth())), d.going)
    r = obs.run(d.save())
    check("  and it can be saved", r["ok"], r["msg"])
    obs.air("b")
    until(lambda: abs(sim.pan.motor_dps()) > 1)
    obs.duplicate("b", "b copy")
    check("duplicate during a move: the camera stays put, the copy is up, the first one is covered again",
          until(lambda: d.current() == "b copy" and d.going is None, 1) and obs.cover("b") == 1.0 and not obs.covers("b copy"))
    r = obs.run(d.save("b"))
    check("  Save pressed while the panel still named another scene saves nothing", not r["ok"] and "b copy" not in d.app["shots"], r["msg"])


def zones(rig, sim, d, obs, folder: Path) -> None:
    try:
        zones_now(rig, sim, d, obs, folder)
    except Exception as e:  # noqa: BLE001 - a thread that ends must not pass as ok
        check(f"safe zone: {type(e).__name__}", False, e)


def zones_now(rig, sim, d, obs, folder: Path) -> None:
    side = rig.sides["A"]

    def ok(what, good, more=""):
        check(f"safe zone: {what}", good, more)

    def zone(do):
        return obs.run(d.zone(do))

    def aim(pan, tilt, zoom=1.0):
        done = []
        d.mover.go(Shot(pan, tilt, zoom), lambda ok, why: done.append(ok))
        return until(lambda: done, 26) and done[0]

    def hold(x, y, secs):
        """The panel's stick. -> the furthest it turned to the left, truly."""
        time.sleep(0.5)                 # let go before, as after Stop
        until(lambda: not d.mover.holds, 5)
        t, most = time.time(), -math.inf
        while time.time() - t < secs:
            rig.drive("A", x=x, y=y)
            most = max(most, sim.pan.pan())
            time.sleep(0.05)
        rig.drive("A")
        time.sleep(0.8)
        return max(most, sim.pan.pan())

    def look():
        return d.state()["zone"]

    def stays(secs=1.0):
        w = sim.truth()
        time.sleep(secs)
        return all(abs(x - y) < 0.05 for x, y in zip(w, sim.truth()))

    ok("no camera, no question to answer", not zone("go")["ok"])
    use(d, "cam")
    ok("a new camera is asked, and the app sets no limits by itself", not look()["answered"] and side.safe.zone is None and side.range is None)
    zone("skip")
    ok("Skip: answered, no limits", look()["answered"] and look()["zone"] is None and side.safe.zone is None)
    for s, (p, t) in {"a": (10.0, 0.0), "b": (60.0, 5.0)}.items():
        obs.air(s)
        until(lambda: d.going is None)
        aim(p, t)
        obs.run(d.save())
    obs.air("a")
    until(lambda: obs.cover("a") == 0.0)

    zone("go")
    ok("setting it: the first edge is the highest", look()["phase"] == "drive" and look()["i"] == 0)
    hold(0.0, -1.0, 0.3)
    rig.drive("A", x=0.5)
    time.sleep(0.3)
    ok("  not while it moves", zone("edge")["msg"] == "Moving…" and look()["i"] == 0)
    rig.drive("A")
    aim(10.0, 20.0)
    zone("edge")
    ok("  the same place twice is no edge", not zone("edge")["ok"] and look()["i"] == 1)
    aim(10.0, -20.0)
    zone("edge")
    aim(40.0, 0.0)
    rig.drive("A", x=0.5)
    time.sleep(0.1)
    rig.drive("A")
    until(lambda: side.safe.air_rate() == (0.0, 0.0))
    ok("  pressed just after letting go: it waits until the head stands", zone("edge")["ok"])
    ok("  three edges, none in force yet", list(look()["got"]) == ["top", "bottom", "left"] and side.safe.zone is None, look()["got"])
    obs.air("b")
    ok("  a scene change moves nothing, the live picture shows, the panel says so",
       d.going is None and stays() and until(lambda: obs.cover("b") == 0.0, 1) and "B" in look()["msg"], (look()["msg"], d.going, obs.cover("b"), sim.head.sent[-4:]))
    ok("  nor does Go, and no Save, no other camera, no Line up meanwhile", not any(r["ok"] for r in (
        obs.run(d.go()), obs.run(d.save()), obs.run(d.connect({"kind": "phone"})), obs.run(d.line_up("start")))) and d.app["camera"]["uuid"] == "cam")
    rig.stop()
    ok("  Stop leaves the edges as they are", look()["i"] == 3)
    aim(330.0, 0.0)
    zone("edge")
    z = side.safe.zone
    ok("  the fourth: saved and in force", z is not None and look()["phase"] == "saved" and near(sim, Shot(330.0, 0.0, None)) and all(
        abs(x - y) < 0.4 for x, y in zip(z["pan"] + z["tilt"], [330.0, 40.0, -20.0, 20.0])), look()["zone"])
    saved = json.loads(rig.path.read_text())
    ok("  in the file, for this camera on this head", list(saved["app"]["zones"].values()) == [{"cam": {"camera": "Camera", "zone": look()["zone"]}}]
       and "range" not in saved["heads"]["A"])

    obs.air("a")
    ok("a shot inside: it goes there", until(lambda: d.going is None and near(sim, Shot(10.0, 0.0, 1.0))))
    obs.run(d._covers())
    marks = {s["uuid"]: s["outside"] for s in d.state()["scenes"]}
    ok("a shot outside: marked, and no cover on it", marks == {"a": False, "b": True, "c": False} and obs.cover("b") is None and until(lambda: obs.cover("a") == 0.0, 1), (marks, obs.cover("a"), obs.cover("b")))
    obs.air("b")
    ok("  the scene change moves nothing and says why", d.going is None and stays() and "outside" in d.state()["note"] and not d.covered, d.state()["note"])
    ok("  nor does Go", "outside" in obs.run(d.go())["msg"] and stays(0.5))

    zone("go")
    aim(70.0, 0.0)
    zone("cancel")
    ok("Cancel: the old zone is in force again", side.safe.zone == z and look()["phase"] == "" and look()["outside"])
    r = obs.run(d.save())
    ok("  a shot out there is not saved", not r["ok"] and "outside" in r["msg"], r["msg"])
    obs.air("a")
    ok("  a scene change from out there comes back in", until(lambda: d.going is None and near(sim, Shot(10.0, 0.0, 1.0))))

    aim(38.0, 0.0)
    sim.pan.hand(-40.0, 0.65)           # to the left: 26 degrees
    time.sleep(1.2)
    at = sim.pan.pan()
    ok("turned by hand to outside: the panel shows it", at > 60.0 and look()["outside"], f"{at - 40:.1f} deg past")
    most = hold(-1.0, 0.0, 2.0)
    ok("  not driven further out", most < at + 0.1, f"{most - at:+.2f} deg")
    hold(1.0, 0.0, 3.0)
    ok("  driven back in", sim.pan.pan() < 39.0 and not look()["outside"], f"{sim.pan.pan() - 40:.1f} deg past")
    most = hold(-1.0, 0.0, 3.0)
    ok("  and then not out again", most < 40.3, f"{most - 40:.2f} deg past")

    use(d, "cam2")
    ok("another camera: asked, no limits", not look()["answered"] and side.safe.zone is None)
    zone("skip")
    use(d, "cam")
    ok("back: its own zone in force", side.safe.zone == z)

    obs.air("c")
    aim(25.0, 5.0)
    obs.run(d.save())
    obs.air("a")
    until(lambda: d.going is None)
    before = json.loads(json.dumps(d.app))
    obs.run(d.line_up("start"))
    lifted = side.safe.zone
    obs.run(d.line_up("cancel"))
    ok("Line up: none meanwhile; Cancel puts it back", lifted is None and side.safe.zone == z)
    obs.run(d.line_up("start"))
    until(lambda: not d.mover.moving)
    obs.air("c")
    ok("  a scene change ends it and moves nothing, the zone as it was", d.lining is None and side.safe.zone == z and d.going is None
       and stays() and near(sim, Shot(10.0, 0.0, None)) and until(lambda: obs.cover("c") == 0.0, 1), sim.truth())
    obs.air("a")
    until(lambda: d.going is None)
    sim.pan._pan += 30.0                # switched off and on: its angles count from somewhere else, the camera did not turn
    sim.tilt._pan += 4.0
    time.sleep(0.6)
    obs.run(d.line_up("start"))
    r = obs.run(d.line_up("done"))
    was, now = before["shots"]["b"], d.app["shots"]["b"]
    ok("  They match: the zone moves as far as the shots", abs(now["pan"] - was["pan"] - 30.0) < 0.5 and abs(now["tilt"] - was["tilt"] - 4.0) < 0.5 and all(
        abs((x - y - by + 180) % 360 - 180) < 0.11 for x, y, by in zip(side.safe.zone["pan"] + side.safe.zone["tilt"], z["pan"] + z["tilt"],
            [now["pan"] - was["pan"]] * 2 + [now["tilt"] - was["tilt"]] * 2)), (r["msg"], side.safe.zone))
    z = side.safe.zone

    zone("go")
    sim.pan.power(False)
    ok("the head lost while setting it: over, the zone as it was", until(lambda: look()["phase"] == "", 5) and look()["zone"]["pan"] == z["pan"])
    d.close()
    rig.close()
    sim.pan.power(True)                         # switched off and on again: from here its angles count from 0
    time.sleep(1.0)
    was = json.loads(rig.path.read_text())["app"]["shots"]

    again, sim2 = start(rig.path, of=sim)       # the program started again
    d2, obs2 = direct(again, folder)
    now = again.sides["A"].safe.zone
    ok("after a restart: in force", now["pan"] == z["pan"] and now["tilt"] == z["tilt"], now)
    ok("the head was switched off: the panel says so", until(lambda: "switched off" in " ".join(d2.state()["warnings"]), 8), d2.state()["warnings"])
    w = sim2.truth()
    until(lambda: not d2.mover.slots.missing(d2.places()))
    ok("  its poses are put in again, nothing moves", len(sim2.head.slots) >= 1 and w == sim2.truth(), sim2.head.slots)
    obs2.air("a")                               # it goes to where "a" would be now; then it is put right by hand
    until(lambda: d2.going is None)
    obs2.run(d2.line_up("start"))
    until(lambda: not d2.mover.moving)
    r = obs2.run(d2.line_up("done"))
    until(lambda: not d2.mover.slots.missing(d2.places()))
    ok("  Line up: the note is gone, the new places are in the head", r["ok"] and not d2.state()["warnings"] and
       {tuple(p) for p in d2.places()} <= set(sim2.head.slots.values()), (r["msg"], sim2.head.slots))
    now = d2.app["shots"]
    ok("  the shots are as far apart as before", all(abs((now[k]["pan"] - now["a"]["pan"] - was[k]["pan"] + was["a"]["pan"] + 180) % 360 - 180) < 0.05 for k in was), now)
    obs2.run(d2.zone("remove"))
    ok("Remove: no limits, and not asked again", again.sides["A"].safe.zone is None and d2.zones.answered)
    d2.close()
    again.close()
    third, _ = start(rig.path, of=sim)
    d3, _ = direct(third, folder)
    time.sleep(2.0)
    ok("only the program started again: no note, the poses are still there", not d3.state()["warnings"] and d3.mover.slots.held, d3.mover.slots.held)
    d3.close()
    third.close()

    old = json.loads(rig.path.read_text())      # a file from before: its limits were made by the app itself
    del old["app"]["zones"]
    old["heads"]["A"].update(range=[148.9, 328.9], tilt_range=[40.8, 130.8])
    f = folder / "old.json"
    f.write_text(json.dumps(old))
    keep_old(f)
    third, _ = start(f, of=sim)
    d3, _ = direct(third, folder)
    new = json.loads(f.read_text())
    ok("a file from before: a copy is kept, its limits are not taken over, the rest is",
       json.loads((folder / "old.before-safe-zone.json").read_text()) == old and third.sides["A"].safe.zone is None and not d3.zones.answered
       and new["heads"]["A"]["unit"] == third.sides["A"].pair["pan"] and new["zoom"] == old["zoom"]
       and all(d3.app[k] == v for k, v in old["app"].items() if k not in ("poses", "shots")))
    d3.close()
    third.close()


def covered_now(rig, sim, d, obs, folder: Path) -> None:
    """The cover stays until the camera is there, however slow; the animation's camera goes with the real one."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    d.routes(app)
    page = TestClient(app)
    use(d, "cam")
    obs.run(d.set({"longest": 3, "speed": 2.0}))
    saved = json.loads(rig.path.read_text())["app"]
    check("the settings there were once are dropped", not {"longest", "speed"} & (set(d.app) | set(d.state()) | set(saved)), list(saved))
    shots = {"a": Shot(352.2, 8.2, 1.2), "b": Shot(320.0, -12.0, 5.7), "c": Shot(20.0, 0.0, 2.5)}
    for s, shot in shots.items():
        obs.air(s)
        done = []
        d.mover.go(shot, lambda ok, why: done.append(ok))
        until(lambda: done, 40)
        obs.run(d.save())

    def look(scene):
        """What the page of this scene draws now, as the shots are kept (pan growing to the right), and the truth."""
        got = page.get(f"/cover/{scene}").json()
        to, (p, t, x) = got["to"], got["path"][0]
        return time.time(), wrap(p - to[0] - shots[scene].pan), t - to[1] + shots[scene].tilt, x, *sim.truth()

    def way(scene, more=lambda: None):
        """-> what is drawn and true every 50 ms, until the cover is off; the ones with the cover not fully up before the camera was there."""
        rows, early = [], []
        while not rows or d.going or obs.cover(scene) > 0.0:
            now = look(scene)
            if rows and not d.going and obs.cover(scene) == 0.0:
                break                       # it is off: the page goes back to where the camera came from, unseen
            rows.append(now)
            if obs.cover(scene) < 1.0 and not near(sim, shots[scene]):
                early.append(rows[-1])
            more()
            time.sleep(0.05)
        return rows, early

    def differ(rows):
        e = sorted(max(abs(wrap(r[1] - r[4])), abs(r[2] - r[5])) for r in rows)
        z = sorted(abs(r[3] / r[6] - 1) * 100 for r in rows)
        there = [next(r[0] for r in rows if abs(wrap(rows[-1][4] - r[k])) < 0.3) - rows[0][0] for k in (4, 1)]
        return (f"drawn beside true: median {e[len(e) // 2]:.2f}, most {e[-1]:.2f} deg; zoom median {z[len(z) // 2]:.0f}, most {z[-1]:.0f} %; "
                f"there: true {there[0]:.2f} s, drawn {there[1]:.2f} s")

    def smooth(rows):
        """No jump: never faster than the page may catch up with the fastest head. (a difference between two pictures)"""
        most = drawn_module.FASTEST * 32.0 / 0.7
        return all(abs(wrap(b[k] - a[k])) <= most * (b[0] - a[0]) for a, b in zip(rows, rows[1:]) for k in (1, 2))

    def onward(rows):
        s = math.copysign(1.0, wrap(rows[-1][1] - rows[0][1]))
        return all(s * wrap(b[1] - a[1]) > -0.01 for a, b in zip(rows, rows[1:]))

    for kind in ("still", "animation"):
        obs.run(d.set({"cover": kind, "move_speed": 0.1}))
        for s in ("a", "b"):
            obs.air(s)
            rows, early = way(s)
            check(f"{kind}, Move speed 10 %: covered until the camera is there", not early and near(sim, shots[s]), f"{rows[-1][0] - rows[0][0]:.1f} s, {early[:1]}")
            check("  drawn: smooth, never backwards, on the shot when the camera is", smooth(rows) and onward(rows) and abs(wrap(rows[-1][1] - rows[-1][4])) < 0.3, differ(rows))
    obs.run(d.set({"move_speed": 0.7}))
    obs.air("a")
    rows, early = way("a")
    check("animation, Move speed 70 %: the same", not early and smooth(rows) and onward(rows), differ(rows))
    obs.air("b")
    until(lambda: abs(sim.pan.motor_dps()) > 10, 8)
    time.sleep(0.3)
    before = look("b")
    obs.air("c")
    after = look("c")
    check("a scene change on the way: the new page goes on from where the camera was drawn", smooth([before, after]), (before[1:3], after[1:3]))
    rows, early = way("c")
    check("  smooth and covered to the newest shot", not early and smooth(rows) and near(sim, shots["c"]) and abs(wrap(rows[-1][1] - rows[-1][4])) < 0.3, differ(rows))
    obs.air("b")
    until(lambda: abs(sim.pan.motor_dps()) > 10, 8)
    rig.stop()
    check("Stop: live at once", until(lambda: obs.cover("b") == 0.0, 1.5))
    beside = lambda r: max(abs(wrap(r[1] - r[4])), abs(r[2] - r[5]))        # noqa: E731
    soon = look("b")
    check("  the drawn camera stands where the real one does, once the head has said where", until(lambda: beside(look("b")) < 0.3, 6), f"{beside(soon):.1f} deg beside when the cover was off")
    d.close()


def pressed(rig, sim, d, obs, shots) -> None:
    """A scene pressed in the panel; the panel open on two devices; its address."""
    went, go = [], d.mover.go
    d.mover.go = lambda *a: (went.append(1), go(*a))
    r = obs.run(d.show("c"))
    check("a scene pressed in the panel: on air, the camera goes there, once", r["ok"] and obs.program == "c" and until(lambda: obs.cover("c") == 0.0)
          and near(sim, shots["c"]) and len(went) == 1, (r, went))
    r = obs.run(d.show("c"))
    time.sleep(0.5)
    check("  the one on air pressed: nothing happens", r["ok"] and d.going is None and obs.cover("c") == 0.0 and len(went) == 1, (r, went))
    check("  one that is gone: said", not obs.run(d.show("gone"))["ok"] and obs.program == "c")
    obs.studio, obs.preview = True, "a"
    obs.run(obs.on_event("StudioModeStateChanged", {"studioModeEnabled": True}))
    obs.run(d.show("b"))
    check("  in studio mode: on air at once, and the panel is about that scene", obs.program == "b" and obs.preview == d.current() == "b" and len(went) == 2, (obs.program, obs.preview))
    until(lambda: d.going is None)
    obs.run(obs.call("SetCurrentPreviewScene", sceneUuid="a"))
    obs.run(d.show("b"))
    check("  the one on air pressed: the panel is about it again", obs.preview == d.current() == "b" and len(went) == 2 and d.going is None, obs.preview)
    obs.run(obs.call("SetCurrentProgramScene", sceneUuid="a"))
    check("  Transition in OBS: the preview stays OBS's own", obs.preview == d.current() == "b", obs.preview)
    obs.studio = False
    obs.run(obs.on_event("StudioModeStateChanged", {"studioModeEnabled": False}))
    d.mover.go = go
    rig.stop()

    held = rig.drive("A", key=1.0, who="phone")["ok"]
    time.sleep(0.05)
    rig.stop()
    rig.drive("A", who="dock")                  # the dock lets go of its own arrow
    r = rig.drive("A", key=1.0, who="phone"), rig.drive("A", zoom=0.5, who="phone")
    check("Stop on one device: an arrow or zoom button still held on the other no longer counts", held and all(x.get("stopped") for x in r), r)
    rig.drive("A", who="phone")
    fast, t = 0.0, time.time()
    while fast < 1 and time.time() - t < 8:
        r = rig.drive("A", key=1.0, who="phone")
        time.sleep(0.05)
        fast = abs(sim.pan.motor_dps())
    check("  let go and pressed again: it does", r["ok"] and fast > 1, (r, fast))
    check("  that device goes away with the arrow held: the head stops", until(lambda: abs(sim.pan.motor_dps()) < 0.05, 2), sim.pan.motor_dps())
    rig.stop()

    real = director_module.socket.socket

    class Nowhere(real):
        def connect(self, to):
            raise OSError("no route")
    director_module.socket.socket = Nowhere
    none = d.state()["address"]
    director_module.socket.socket = real
    check("no network: no address", none == "", none)
    obs.air("b")
    rig.stop()


def director() -> None:
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder)
    try:
        scenes(rig, sim, *direct(rig, folder))
    finally:
        rig.close()


def safezone() -> None:
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder, seed=3)
    zones(rig, sim, *direct(rig, folder), folder)


def covered() -> None:
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder, seed=5)
    rig.app.update(longest=3.0, speed=2.0)      # saved by the version before
    try:
        covered_now(rig, sim, *direct(rig, folder), folder)
    finally:
        rig.close()


class StandIn:
    """A phone with the Headcam page open, the relay between it and us, and our own page (in the panel, in OBS) that holds the link."""

    def __init__(self, d, obs, port: int):
        from fastapi import FastAPI

        from app_base.server import serve

        from . import phone as phone_module
        self.d, self.obs, self.port = d, obs, port
        self.offer, self.answers, self.n, self.sid = None, {}, 0, ""
        self.here = False                   # the phone's page is open
        self.link = None                    # the page that has the phone
        self.zoom, self.can_zoom, self.levels = 1.0, True, []
        self.pages: dict[str, asyncio.Task] = {}
        relay, ours = FastAPI(), FastAPI()

        @relay.get("/api/rooms/{room}/offer")
        def get(room: str):
            o = self.offer
            return {"offer": o and {"sid": o[0], "sdp": "v=0", "age_s": time.time() - o[1]}}

        @relay.post("/api/rooms/{room}/answer")
        def post(room: str, a: dict):
            self.answers[a["sid"]] = a["sdp"]
            return {}
        d.routes(ours)
        phone_module.RELAY = f"http://127.0.0.1:{port + 1}"
        self.servers = [serve(ours, port), serve(relay, port + 1)]
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        obs.on_inputs = self.sources

    def sources(self) -> None:
        """OBS opens the page of each Browser source."""
        there = any(s.get("url", "").endswith("/phone") for _, _, s in self.obs.inputs.values())
        (self.open if there else self.shut)("obs")

    def open(self, name: str) -> None:
        if name not in self.pages:
            self.pages[name] = asyncio.run_coroutine_threadsafe(self.page(name), self.loop)

    def shut(self, name: str) -> None:
        if name in self.pages:
            self.pages.pop(name).cancel()

    def call(self) -> None:
        """The phone's page asks for a link."""
        self.n += 1
        self.sid = f"{self.n:032x}"
        self.offer = (self.sid, time.time())

    def scan(self) -> None:
        self.here = True
        self.call()

    def leave(self) -> None:
        self.here, self.offer, self.link = False, None, None

    async def page(self, name: str) -> None:
        import websockets
        sid = ""

        async def speak(ws):
            while True:
                await asyncio.sleep(0.1)
                if self.here and sid and sid in self.answers and self.sid == sid:
                    self.link = name
                    m = {"t": "zoom", "supported": self.can_zoom, **({"min": 1.0, "max": 8.0, "z": self.zoom} if self.can_zoom else {})}
                    await ws.send(json.dumps({"sid": sid, "phone": m}))
        try:
            async with websockets.connect(f"ws://127.0.0.1:{self.port}/phone/link" + ("?wait" if name == "panel" else ""),
                                          user_agent_header="Mozilla/5.0 OBS/32.0" if name.startswith("obs") else "Mozilla/5.0") as ws:
                await ws.send(json.dumps({"sid": "", "hello": 1, "new": True}))
                talk = asyncio.create_task(speak(ws))
                try:
                    async for text in ws:
                        m = json.loads(text)
                        if m["do"] == "answer":
                            sid = m["sid"]
                            await ws.send(json.dumps({"sid": sid, "sdp": "v=0 from " + name}))
                        elif m["do"] == "zoom":
                            self.zoom = m["z"]
                            self.levels.append(m["z"])
                        elif m["do"] == "leave":
                            sid = ""
                            self.dropped(name)
                finally:
                    talk.cancel()
        finally:
            self.dropped(name)

    def dropped(self, name: str) -> None:
        """The link ended at our side: the phone, if it is there, asks again."""
        if self.link == name:
            self.link = None
            if self.here:
                self.call()

    def close(self) -> None:
        for s in self.servers:
            s.should_exit = True


def cameras_now(rig, sim, d, obs, folder: Path) -> None:
    import httpx

    from . import cameras as cameras_module
    from .phone import KEY
    p = StandIn(d, obs, 18797)
    phone = d.phone

    def ok(what, good, more=""):
        check(f"camera: {what}", good, more)

    def st():
        return d.state()

    def scene(s):
        return next(x for x in st()["scenes"] if x["uuid"] == s)

    def names(s):
        return [i["sourceName"] for i in obs.scenes[s]]

    def add(s):
        r = obs.run(d.add(s))
        obs.run(d._covers())
        return r

    def aim(shot):
        done = []
        d.mover.go(shot, lambda ok, why: done.append(ok))
        return until(lambda: done, 26) and done[0]
    for s in obs.scenes:            # no camera in them, a background and a title
        obs.scenes[s] = [{"sceneItemId": 1, "sourceUuid": "back", "sourceName": "Background", "inputKind": "image_source",
                          "transform": {"width": 1920, "height": 1080, "positionY": 0.0}},
                         {"sceneItemId": 2, "sourceUuid": "title", "sourceName": "Title", "inputKind": "image_source",
                          "transform": {"width": 1920, "height": 1080, "positionY": 0.0}}]
    before = json.dumps(obs.scenes)

    # the phone, scanned first
    obs.run(d.connect({"kind": "phone"}))
    obs.run(d._covers())
    ok("a phone chosen: its zoom comes with it, the code shows, every scene offers Add", rig.zoom_key == KEY and st()["phone"]["state"] == "scan"
       and all(x["add"] for x in st()["scenes"]), (rig.zoom_key, st()["phone"]))
    base = f"http://127.0.0.1:{p.port}"
    ok("  an ordinary browser can not take the phone", httpx.get(base + "/phone", headers={"User-Agent": "Mozilla/5.0"}).status_code == 403
       and httpx.get(base + "/phone?wait").status_code == 200 and httpx.get(base + "/phone/qr.svg").status_code == 200)
    far = {"X-Forwarded-For": "192.0.2.7", "User-Agent": "Mozilla/5.0 OBS/32.0"}       # as uvicorn sees another device
    ok("  nor a panel on another device, which may use the rest", httpx.get(base + "/phone?wait", headers=far).status_code == 403
       and httpx.get(base + "/phone", headers=far).status_code == 403 and httpx.get(base + "/phone/qr.svg", headers=far).status_code == 200)

    async def link():
        import websockets
        async with websockets.connect(f"ws://127.0.0.1:{p.port}/phone/link?wait", additional_headers={"X-Forwarded-For": "192.0.2.7"}):
            pass
    try:
        asyncio.run(link())
        refused = False
    except Exception as e:  # noqa: BLE001
        refused = "403" in str(e)
    ok("  nor its link", refused and not phone.pages)
    p.open("panel")
    p.scan()
    ok("scanned before Add: connected, the panel holds it", until(lambda: st()["phone"]["state"] == "on", 6) and p.link == "panel", st()["phone"])
    ok("  nothing was added to OBS", json.dumps(obs.scenes) == before and len(obs.inputs) == 2)
    ok("  no Save before Add", not obs.run(d.save())["ok"])
    r = obs.run(d.add("b"))
    ok("Add pressed while the panel still named another scene adds nothing", not r["ok"] and json.dumps(obs.scenes) == before, r["msg"])
    r = add("a")
    cam = d.camera()
    ok("Add: a source of its own name, above the background, under the title", r["ok"] and names("a") == ["Background", "Phone (2)", "Title"], (r, names("a")))
    t = obs.scenes["a"][1].get("transform", {})
    ok("  it fills the picture and goes on off air", t.get("boundsWidth") == 1920 and t.get("boundsHeight") == 1080 and t.get("boundsType") == "OBS_BOUNDS_SCALE_OUTER"
       and obs.inputs[cam["uuid"]][2]["shutdown"] is False, t)
    t0 = time.time()
    ok("  OBS has the phone now, the panel let go", until(lambda: p.link == "obs" and st()["phone"]["state"] == "on", 8), f"{time.time() - t0:.1f} s")
    add("a")
    ok("  pressed twice: there once", names("a").count("Phone (2)") == 1)
    ok("  Save is offered here, Add in the others", not scene("a")["add"] and scene("b")["add"] and scene("c")["add"])
    until(lambda: rig.zoom.x_now() is not None, 5)
    for s, shot in {"a": Shot(0.0, 0.0, 1.0), "b": Shot(20.0, 5.0, 4.0)}.items():
        obs.air(s)
        until(lambda: d.going is None)
        add(s)
        good = aim(shot)
        r = obs.run(d.save())
        ok(f"  {s.upper()}: aimed with the phone's zoom, saved", good and r["ok"] and abs(d.app["shots"][s]["zoom"] / shot.zoom - 1) < 0.07, (r["msg"], d.app["shots"].get(s, {}).get("zoom")))
    ok("  the same source in both scenes", [i["sourceUuid"] for s in "ab" for i in obs.scenes[s]].count(cam["uuid"]) == 2 and d.camera()["uuid"] == cam["uuid"])
    obs.air("a")
    ok("  a scene change moves head and zoom, covered", obs.cover("a") == 1.0 and until(lambda: d.going is None and obs.cover("a") == 0.0) and abs(p.zoom - 1.0) < 0.08, p.zoom)

    # it drops out
    obs.air("b")
    until(lambda: d.going is None and obs.cover("b") == 0.0)
    until(lambda: phone.level is not None and abs(phone.level / p.zoom - 1) < 0.01, 3)
    was = p.zoom
    p.leave()
    ok("the phone drops out: the panel says so, the source stays", until(lambda: st()["phone"]["state"] == "gone", 14) and "Phone (2)" in names("b"), st()["phone"])
    r = obs.run(d.save())
    ok("  Save says why not", not r["ok"] and "phone" in r["msg"], r["msg"])
    obs.air("a")
    ok("  the head still goes to the shots", until(lambda: d.going is None and obs.cover("a") == 0.0) and near(sim, Shot(0.0, 0.0, None)))
    obs.air("b")
    until(lambda: d.going is None)
    p.zoom = 1.0                    # its camera was off
    p.scan()
    ok("  back: by itself, zoomed as before", until(lambda: st()["phone"]["state"] == "on" and abs(p.zoom / was - 1) < 0.03, 8), (st()["phone"], was, p.zoom))
    p.offer = ("f" * 32, time.time())
    time.sleep(7.0)
    ok("a second phone does not take the picture", "f" * 32 not in p.answers and st()["phone"]["state"] == "on", st()["phone"])

    # what people do in OBS
    until(lambda: st()["phone"]["state"] == "on", 8)
    obs.inputs[cam["uuid"]] = ("My phone", *obs.inputs[cam["uuid"]][1:])
    obs.run(d._read())
    ok("renamed in OBS: still the phone", d.camera() and d.camera()["name"] == "My phone" and not scene("a")["add"])
    obs.unplug("b", cam["uuid"])
    obs.run(d._covers())
    ok("deleted from one scene: Add there, its cover is gone", scene("b")["add"] and not scene("a")["add"] and not obs.covers("b"))
    obs.unplug("a", cam["uuid"])
    obs.run(d._covers())
    ok("deleted everywhere: no covers left, the panel has the phone again", d.camera() is None and not obs.covers("a") and scene("a")["add"]
       and until(lambda: p.link == "panel" and st()["phone"]["state"] == "on", 10), (p.link, st()["phone"]))
    ok("  Add puts it back", add("b")["ok"] and not scene("b")["add"] and until(lambda: p.link == "obs", 8))

    # the program starts again
    saved = json.loads(rig.path.read_text())
    ok("saved: the phone, its room and its zoom", saved["app"]["camera"]["uuid"] == "phone" and saved["zoom"] == KEY and len(saved["app"]["phone_room"]) == 32)
    p.shut("obs")
    ok("OBS could not load the phone's page: it is asked to again", until(lambda: d.camera()["uuid"] in obs.pressed, 14))
    p.open("obs, an old one")
    time.sleep(1.0)
    p.sources()
    ok("  OBS still has the page of a removed source: the new one gets the phone", until(lambda: p.link == "obs", 8), p.link)
    p.shut("obs, an old one")

    # a phone that can not zoom
    p.can_zoom = False
    ok("a phone without zoom: always 1x, no fault", until(lambda: st()["phone"]["zoom"] is False and rig.zoom.x_now() == 1.0, 14) and not rig.zoom.fault, rig.zoom.view())
    obs.air("a")
    until(lambda: d.going is None)
    t0 = time.time()
    obs.air("b")
    until(lambda: d.going is None)
    ok("  a shot saved with zoom: the head goes, the zoom is not waited for", near(sim, Shot(20.0, 5.0, None)) and not st()["note"] and d.at("b"), (f"{time.time() - t0:.1f} s", st()["note"]))

    # a camera plugged into the Mac
    cameras_module.plugged_in = lambda: [{"id": "0x1", "name": "HDMI Card"}, {"id": "0x2", "name": "Webcam"}]
    ok("plugged-in cameras are in the list, a new one within seconds", until(lambda: [s["name"] for s in st()["devices"]] == ["HDMI Card", "Webcam"], 14), st()["devices"])
    d.app["shots"] = {}             # what a change does to scenes with a shot: the part "change"
    n = len(obs.inputs)
    obs.run(d.connect({"kind": "device", "device": "0x1", "zoom": "none"}))
    ok("  chosen: no zoom, not the phone's; nothing added yet", rig.zoom_key is None and len(obs.inputs) == n and scene("c")["add"])
    obs.air("c")
    r = add("c")
    made = obs.inputs[d.camera()["uuid"]]
    ok("  Add", r["ok"] and made[:2] == ("HDMI Card", "macos-avcapture") and made[2]["device"] == "0x1" and names("c") == ["Background", "HDMI Card", "Title"], (made, names("c")))
    ok("  the panel knows which of the list it is", st()["device"] == "0x1")
    aim(Shot(5.0, 0.0, None))
    ok("  Save", obs.run(d.save())["ok"])

    # a camera that was in OBS already
    obs.scenes["c"].insert(1, {"sceneItemId": 90, "sourceUuid": "cam", "sourceName": "Camera", "inputKind": "browser_source"})
    use(d, "cam")
    obs.run(d._covers())
    ok("a camera from OBS: Save where it is, Add where it is not", not scene("c")["add"] and scene("a")["add"] and d.camera()["uuid"] == "cam")
    obs.scenes["a"].append({"sceneItemId": 91, "sourceUuid": "c", "sourceName": "C", "sourceType": "OBS_SOURCE_TYPE_SCENE", "inputKind": None})
    obs.run(d._covers())
    ok("  in a scene inside the scene: no Add, as before", not scene("a")["add"] and not scene("a")["has_camera"])
    obs.air("b")
    ok("  Add: the same source", add("b")["ok"] and any(i["sourceUuid"] == "cam" for i in obs.scenes["b"]) and "cam" in obs.inputs)
    d.close()
    # the panel's own button for a new scene
    obs.run(d.connect({"kind": "phone"}))
    n = len(obs.scenes)
    ok("a new scene needs a name of its own", not obs.run(d.new_scene("  "))["ok"] and not obs.run(d.new_scene("a"))["ok"] and len(obs.scenes) == n)
    r = obs.run(d.new_scene("Close"))
    ok("a new scene: made with the camera in it, and chosen", r["ok"] and obs.program == "close" and scene("close")["has_camera"]
       and not scene("close")["add"] and not scene("close")["shot"], (r, names("close")))
    obs.live = True
    r = obs.run(d.new_scene("Later"))
    ok("  while live it is made, not put on air", r["ok"] and not r["chosen"] and obs.program == "close" and scene("later")["has_camera"], r)
    obs.live = False
    room, there = d.app["phone_room"], json.dumps(obs.scenes)
    r = obs.run(d.fresh())
    ok("start fresh: no camera, head, shots or safe zones, a new code; OBS as it was", r["ok"] and d.app["camera"] is None and not d.app["shots"]
       and not d.app["zones"] and rig.sides["A"].unit is None and d.app["phone_room"] != room and json.dumps(obs.scenes) == there, r)
    rig.sim, was = None, rig.sim
    p.leave()
    obs.run(d.connect({"kind": "phone"}))
    ok("  the phone is not said to be gone: a code to scan", until(lambda: st()["phone"]["state"] == "scan", 12), st()["phone"])
    ok("  never with a real head", not obs.run(d.fresh())["ok"])
    # a zoom plugin written while it runs (with the simulated head the installed ones are not offered)
    own, os.environ["SMART_TRACKER_PLUGINS"] = folder / "plugins", str(folder / "plugins")
    own.mkdir()
    before = rig.zooms()
    (own / "new_lens.py").write_text((Path(__file__).resolve().parent.parent / "examples" / "zoom_plugins" / "template.py").read_text())
    (own / "broken.py").write_text("def nonsense(:")
    ok("a new zoom plugin is in the list without a restart, one with an error does no harm",
       {z["key"] for z in rig.zooms()} == {z["key"] for z in before} | {"new_lens"}, rig.zooms())
    del os.environ["SMART_TRACKER_PLUGINS"]
    rig.sim = was
    p.close()


def change_now(rig, sim, d, obs, folder: Path) -> None:
    """Which camera: the three choices, and a change that takes the old one's place."""
    import httpx
    from fastapi import FastAPI
    from fastapi.responses import Response, StreamingResponse

    from app_base.server import serve

    from . import cameras as cameras_module
    from .phone import KEY
    cameras_module.plugged_in = lambda: [{"id": "0x1", "name": "HDMI Card"}, {"id": "0x2", "name": "Webcam"}]
    obs.run(d.look())

    def ok(what, good, more=""):
        check(f"change: {what}", good, more)

    def connect(**k):
        return obs.run(d.connect(k), 30)

    def sources(s):
        return [i["sourceUuid"] for i in obs.scenes[s] if not i["sourceName"].startswith("Cover: ")]

    def everything():
        return json.dumps([obs.scenes, {u: i for u, i in obs.inputs.items()}, d.app, rig.zoom_key], sort_keys=True)

    def fresh(camera, *with_shot, **more):
        """Three scenes with the old camera in each, shots for some. "cam2" shows the device 0x1."""
        obs.refuse = lambda what, a: False
        obs.sizes = {}
        obs.inputs = {"cam": ("Camera", "browser_source", {}), "cam2": ("Hagibis", "macos-avcapture", {"device": "0x1"})}
        old = "cam2" if camera == "cam2" else "cam"
        obs.scenes = {n: [{"sceneItemId": 1, "sourceUuid": old, "sourceName": obs.inputs[old][0], "inputKind": obs.inputs[old][1]},
                          {"sceneItemId": 2, "sourceUuid": "logo", "sourceName": "Logo", "inputKind": "image_source"}] for n in "abc"}
        obs.scenes.update(more)
        d.covers.forget()
        d.app["shots"] = {}
        for s in with_shot:
            (d.stills / f"{s}-1.jpg").write_bytes(b"x")
            d.app["shots"][s] = {"name": s.upper(), "collection": "test", "cover": None, "pan": 0.0, "tilt": 0.0, "turn": 0, "zoom": None, "still": f"{s}-1.jpg", "size": [1920, 1080]}
        obs.run(d._read())
        use(d, camera)

    # a camera on the network, two of them: one breaks off
    app, on = FastAPI(), {"up": True, "asked": 0, "login": ""}
    import cv2
    import numpy as np
    jpeg = cv2.imencode(".jpg", np.zeros((90, 160, 3), np.uint8))[1].tobytes()

    @app.get("/cam")
    async def mjpeg(q: Request):
        on["asked"] += 1
        on["login"] = q.headers.get("authorization") or ""
        if not on["up"]:
            return Response(status_code=503)

        async def gen():
            while on["up"]:
                yield b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpeg) + jpeg + b"\r\n"
                await asyncio.sleep(0.05)
        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=f")

    @app.get("/page")
    def page():
        return Response("<html>", media_type="text/html")
    ours = FastAPI()
    d.routes(ours)
    servers = [serve(app, 18811), serve(ours, 18812)]
    base, web = "http://127.0.0.1:18811", httpx.Client(base_url="http://127.0.0.1:18812", timeout=30)
    url = f"{base}/cam?user=me&pwd=secret"

    # the first camera
    fresh(None)
    r = connect(kind="device", device="0x2", zoom="lens")
    ok("the first camera, a capture device: no question, its zoom with it, nothing added", r["ok"] and "ask" not in r and d.app["camera"] == {"uuid": "device:0x2", "name": "Webcam", "kind": "device"}
       and rig.zoom_key == "lens" and len(obs.inputs) == 2 and d.state()["device"] == "0x2", r)
    ok("  not one that is gone, nor an unknown zoom, nor none at all", not any(connect(**k)["ok"] for k in (
        {"kind": "device", "device": "0x9"}, {"kind": "device", "device": ""}, {"kind": "device", "device": "0x1", "zoom": "nope"}, {"kind": "device", "device": "0x1", "zoom": KEY}, {"kind": "cam"}))
       and d.app["camera"]["uuid"] == "device:0x2")
    fresh(None)
    r = web.post("/camera/connect", json={"kind": "phone"}).json()
    ok("a phone: no question, its own zoom", r["ok"] and d.app["camera"]["kind"] == "phone" and rig.zoom_key == KEY, r)
    fresh(None)
    before = everything()
    bad = {u: connect(kind="stream", url=u, zoom="none")["msg"] for u in ("rtsp://1.2.3.4/x", "1.2.3.4/x", "", "javascript:alert(1)", "http://", "http://a b/", "http://x:99999/", f"{base}/page", f"{base}/none", "http://127.0.0.1:18819/")}
    ok("a stream address that is none: a plain message for each, nothing changed", all(bad.values()) and "http://" in bad["rtsp://1.2.3.4/x"] and "MJPEG" in bad[f"{base}/page"] and everything() == before, bad)
    said: list[str] = []
    rig.say, say = said.append, rig.say
    r = connect(kind="stream", url=f" {url} ", zoom="lens")
    ok("a stream address: chosen after its first picture", r["ok"] and d.app["camera"]["kind"] == "stream" and d.app["camera"]["name"] == "Stream 127.0.0.1:18811" and rig.zoom_key == "lens", r)
    obs.run(d.add("a"))
    name, kind, made = obs.inputs[d.camera()["uuid"]]
    ok("  Add: a Browser source with our page, once", kind == "browser_source" and made["url"].startswith("http://127.0.0.1:8797/stream.html?id=") and made["width"] == 1920 and made["shutdown"] is False
       and obs.run(d.add("b"))["ok"] is False and sources("a").count(d.camera()["uuid"]) == 1, made)
    ok("  its address is in no message, no state and not in OBS", "secret" not in json.dumps([d.state(), r, said, made]), said)
    rig.say = say
    id_ = d.app["camera"]["uuid"].split(":")[1]
    ok("  another device gets neither its address nor its picture", "secret" in web.get("/camera/stream").json()["url"]
       and "secret" not in web.get("/camera/stream", headers={"X-Forwarded-For": "192.0.2.7"}).text
       and web.get(f"/stream/pictures?id={id_}", headers={"X-Forwarded-For": "192.0.2.7"}).status_code == 404 and web.get("/stream/pictures?id=x").status_code == 404)
    with web.stream("GET", f"/stream/pictures?id={id_}") as s:
        data, n = s.iter_raw(), 0
        one = next(data)
        on["up"], asked = False, on["asked"]
        time.sleep(1.5)
        on["up"] = True
        while on["asked"] == asked or n < 40:
            got = next(data)
            n += 1
        ok("  the picture comes through, and again after a break without a new page", one[4:] .startswith(jpeg[:50]) and int.from_bytes(one[:4], "big") == len(jpeg) and len(got) >= len(jpeg), on)
    n = len(obs.inputs)
    before = json.dumps(d.app["camera"])
    ok("  the same address again: the same camera", connect(kind="stream", url=url, zoom="lens")["ok"] and json.dumps(d.app["camera"]) == before and len(obs.inputs) == n)
    connect(kind="stream", url=base.replace("//", "//me:pw@") + "/cam", zoom="none")
    ok("  a name and password in the address are used", on["login"].startswith("Basic "))
    fresh(None)
    obs.inputs["cam"] = ("My stream", "browser_source", {"url": f"{base}/cam"})
    connect(kind="stream", url=f"{base}/cam", zoom="none")
    ok("a stream address that is a source in OBS already: that one", d.camera() and d.camera()["uuid"] == "cam")

    # a camera that was chosen as a source in OBS by the version before
    fresh("cam2", "a", "b")
    zone = {"camera": "Hagibis", "zone": {"tilt": [-20.0, 20.0], "pan": [330.0, 40.0], "set": "x"}}
    head = d.zones._key()[0]
    d.app["zones"] = {head: {"cam2": zone}}
    obs.run(asyncio.to_thread(rig.use_zoom, "lens"))
    lens, before = rig.zoom, everything()
    r = connect(kind="device", device="0x1", zoom="lens")
    ok("a source of OBS from before, its device chosen: the same camera, nothing is asked or changed", r["ok"] and "ask" not in r and everything() == before and rig.zoom is lens and d.zones.zone == zone["zone"], r)
    ok("  the form knows it", d.state()["device"] == "0x1" and d.state()["camera_chosen"] == {"uuid": "cam2", "name": "Hagibis"})

    # the question
    obs.asked.clear()
    r = connect(kind="phone")
    ok("another camera: asked first, by the scenes with a shot", r.get("ask") == {"to": "Phone", "from": "Hagibis", "scenes": [{"uuid": u, "name": u.upper()} for u in "ab"], "stays": []}, r)
    ok("  Cancel: nothing at all has changed", everything() == before and not any(a.startswith(("Set", "Create", "Remove")) for a in obs.asked) and rig.zoom is lens, obs.asked)
    ok("  a yes to other scenes than there are now: asked again", "ask" in connect(kind="phone", agreed=["a"]) and everything() == before)
    items = obs.scenes["a"]
    items[0]["transform"] = {"positionX": 100.0, "positionY": 50.0, "scaleX": 0.5, "scaleY": 0.5, "sourceWidth": 1920, "sourceHeight": 1080, "alignment": 5, "rotation": 0.0,
                             "cropLeft": 192, "cropRight": 0, "cropTop": 0, "cropBottom": 108}
    items[0]["locked"] = items[0]["sceneItemLocked"] = True
    items.insert(1, {"sceneItemId": 5, "sourceUuid": "frame", "sourceName": "Frame", "inputKind": "image_source"})
    items.append({"sceneItemId": 6, "sourceUuid": "cam2", "sourceName": "Hagibis", "inputKind": "macos-avcapture", "enabled": False,
                  "transform": {"positionX": 9.0, "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": 400.0, "boundsHeight": 300.0}})
    obs.sizes["cam2"] = (1920, 1080)
    c, shots, stills = json.dumps(obs.scenes["c"]), json.dumps(d.app["shots"]), sorted(f.name for f in d.stills.iterdir())
    make_size = obs.size
    obs.asked.clear()
    obs.size = lambda u: {"sourceWidth": 1280, "sourceHeight": 720} if u.startswith("in") else make_size(u)
    r = connect(kind="phone", agreed=["a", "b"])
    new = (d.camera() or {}).get("uuid")
    ok("Change camera: the new one in the old one's place, twice where it was twice, the old one gone", r["ok"] and not r["left"] and sources("a") == [new, "frame", "logo", new] and sources("b") == [new, "logo"], (r, sources("a"), sources("b")))
    ok("  the new one goes in before the old one goes out", obs.asked.index("CreateInput") < obs.asked.index("CreateSceneItem") < obs.asked.index("RemoveSceneItem"))
    there = [i for i in obs.scenes["a"] if i["sourceUuid"] == new]
    t = there[0]["transform"]
    ok("  a smaller picture fills the same area, the same part cut off", (t["positionX"], t["positionY"], t["boundsWidth"], t["boundsHeight"], t["boundsType"]) == (100.0, 50.0, 864.0, 486.0, "OBS_BOUNDS_SCALE_OUTER")
       and (t["cropLeft"], t["cropBottom"]) == (128, 72) and there[0]["locked"], t)
    t = there[1]["transform"]
    ok("  one with a box of its own keeps it, hidden stays hidden", (t["positionX"], t["boundsType"], t["boundsWidth"], t["boundsHeight"]) == (9.0, "OBS_BOUNDS_SCALE_INNER", 400.0, 300.0) and there[1]["enabled"] is False, t)
    ok("  shots and stills stay; the scene without a shot is not touched", json.dumps(d.app["shots"]) == shots and sorted(f.name for f in d.stills.iterdir()) == stills and json.dumps(obs.scenes["c"]) == c)
    order = [i["sourceName"] for i in obs.scenes["b"]]
    ok("  the covers are above the new one", order == ["Phone", "Cover: B", "Logo"], order)
    mark = {s["uuid"]: s["add"] for s in d.state()["scenes"]}
    ok("  Add only where it is not", mark == {"a": False, "b": False, "c": True} and d.phone.wanted and rig.zoom_key == KEY, mark)
    ok("  its own safe zone: asked", not d.zones.answered)
    obs.size = make_size
    obs.inputs["cam2"] = ("Hagibis", "macos-avcapture", {"device": "0x1"})
    r = connect(kind="device", device="0x1", zoom="lens", agreed=["a", "b"])
    ok("  and back: the source that is still in OBS, with the safe zone it had", r["ok"] and sources("b") == ["cam2", "logo"] and d.zones.zone == zone["zone"] and new not in obs.inputs and not d.phone.wanted, (r, sources("b")))
    d.app["zones"] = {}

    # nothing to replace
    fresh("cam")
    before = json.dumps(obs.scenes)
    r = connect(kind="device", device="0x2", zoom="none")
    ok("no scene has a shot: no question, no scene is touched", r["ok"] and "ask" not in r and json.dumps(obs.scenes) == before and d.app["camera"]["uuid"] == "device:0x2", r)
    fresh("cam", "a")
    obs.scenes["a"] = obs.scenes["a"][1:]
    ok("  nor for a scene with a shot but without the camera", "ask" not in connect(kind="device", device="0x2", zoom="none"))

    # what can't be changed
    nested = [{"sceneItemId": 1, "sourceUuid": "c", "sourceName": "C", "sourceType": "OBS_SOURCE_TYPE_SCENE", "inputKind": None}]
    fresh("cam", "a", "b", b=nested)
    was = json.dumps(nested)
    r = connect(kind="device", device="0x2", zoom="none")
    ok("inside another scene: the question says so", [s["uuid"] for s in r["ask"]["scenes"]] == ["a"] and r["ask"]["stays"] == ["B"], r)
    r = connect(kind="device", device="0x2", zoom="none", agreed=["a"])
    ok("  that one stays as it was and is named", r["ok"] and r["left"] == ["B"] and "B" in r["msg"] and json.dumps(obs.scenes["b"]) == was and "cam" in sources("c") and "cam" not in sources("a"), r)
    fresh("cam", "b", b=nested)
    before = everything()
    r = connect(kind="device", device="0x2", zoom="none")
    ok("  no other scene: nothing is changed, it says why", not r["ok"] and "B" in r["msg"] and everything() == before, r["msg"])
    for what in ("CreateInput", "SetSceneItemTransform", "RemoveSceneItem"):
        fresh("cam", "a", "b")
        old = sources("b")

        def no(w, a, what=what):
            if a.get("sceneUuid") != "b" or str(a.get("inputName")).startswith("Cover"):
                return False
            return w in (what, "CreateSceneItem") if what == "CreateInput" else w == what and (what != "RemoveSceneItem" or a["sceneItemId"] == 1)
        obs.refuse = no
        r = connect(kind="device", device="0x2", zoom="none", agreed=["a", "b"])
        obs.refuse = lambda w, a: False
        ok(f"OBS refuses {what} in one scene: that one stays as it was and is named", r["ok"] and r["left"] == ["B"] and sources("b") == old and "cam" not in sources("a")
           and d.app["camera"]["uuid"] == "device:0x2" and sources("a").count(d.camera()["uuid"]) == 1, (r, sources("a"), sources("b")))
    fresh("cam", "a", "b")
    obs.refuse = lambda w, a: w in ("CreateInput", "CreateSceneItem")
    before = json.dumps([obs.scenes, d.app])
    r = connect(kind="device", device="0x2", zoom="none", agreed=["a", "b"])
    ok("  in all of them: the old camera stays", not r["ok"] and "A, B" in r["msg"] and json.dumps([obs.scenes, d.app]) == before, r)

    # where a picture of another kind goes
    base_t = {"positionX": 500.0, "positionY": 100.0, "scaleX": -1.0, "scaleY": 1.0, "alignment": 5, "rotation": 0.0}
    t = cameras_module.same_place(base_t, (400, 300), (1920, 1080))
    ok("a mirrored one stays mirrored, in the same area", (t["positionX"], t["boundsWidth"], t["scaleX"]) == (100.0, 400.0, -1.0), t)
    t = cameras_module.same_place({**base_t, "alignment": 0, "rotation": 90.0}, (400, 300), (0, 0))
    ok("  held at its middle: it does not move", (t["positionX"], t["positionY"], t["rotation"]) == (500.0, 100.0, 90.0), t)

    # the phone's code, while another camera is the one in use
    fresh("cam", "a")
    web.post("/camera/scan")
    ok("the phone's code on the screen: the old camera stays the one in use", d.state()["phone_scan"] and not d.phone.wanted and d.app["camera"]["uuid"] == "cam")
    ok("  backed out: the program stops looking for the phone", until(lambda: not d.state()["phone_scan"], 8) and d.app["camera"]["uuid"] == "cam")
    for x in servers:
        x.should_exit = True


def change() -> None:
    from . import phone as phone_module
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder, seed=11)
    director_module.cameras.plugged_in, phone_module.RELAY = lambda: [], "http://127.0.0.1:18819"
    try:
        change_now(rig, sim, *direct(rig, folder), folder)
    finally:
        rig.close()


def camera() -> None:
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder, seed=7)
    director_module.cameras.plugged_in = lambda: []
    try:
        cameras_now(rig, sim, *direct(rig, folder), folder)
    finally:
        rig.close()


def prompter_now(rig, sim, d, obs, folder: Path) -> None:
    import httpx

    from app_base.server import build, serve

    from . import prompter as module
    p, scripts, went = d.prompter, folder / module.FOLDER, []
    module.UNSEEN_S, module.LEAD_S = 1.0, 0.05

    def ok(what, good, more=""):
        check(f"teleprompter: {what}", good, more)

    def write(name, text):
        (scripts / name).write_text(text if isinstance(text, str) else json.dumps(text))

    def script(name, *parts):
        write(name, {"title": name, "parts": list(parts)})
        return do("open", file=name)

    base = "http://127.0.0.1:18893"
    server = serve(build(rig, Path(module.__file__).parent / "web", d.routes, d.state), 18893)
    web = httpx.Client(base_url=base, timeout=10)

    def do(what, **more):
        return web.post("/teleprompter/do", json={"do": what, **more}).json()

    def look():
        return web.get("/teleprompter/state?reading=1").json()

    def bad(name):
        return next(x for x in web.get("/teleprompter/scripts").json()["scripts"] if x["file"] == name).get("bad", "")

    # the shots are there; the head is let go only in the last part
    for s, pan in {"a": 0.0, "b": 20.0}.items():
        d.app["shots"][s] = {"name": s.upper(), "collection": "test", "cover": "live", "pan": pan, "tilt": 0.0, "zoom": 1.0, "turn": None, "still": None, "size": [160, 90]}
    shown, show = [], d.show

    async def counted(uuid):
        shown.append(uuid)
        return await show(uuid)
    d.show = counted
    go = d.mover.go
    d.mover.go = lambda shot, done: (went.append(shot.pan), done(True, ""))
    settle = lambda: time.sleep(0.25)       # noqa: E731

    # the files
    ok("an empty folder: an empty list", web.get("/teleprompter/scripts").json()["scripts"] == [])
    write("good.json", {"title": "Good", "parts": [{"camera": "A"}, {"say": "One two"}, {"do": "Press"}, {"camera": "b"}, {"say": "Three", "do": "Smile"}, {"seconds": 2}, {"camera": "A"}]})
    wrong = {"comma.json": ('{"title": "x",\n"parts": [{"say": "a"}\n{"say": "b"}]}', "line 3"), "key.json": ('{"title": "x", "parts": [{"say": "a"}, {"text": "b"}]}', "part 2"),
             "twice.json": ('{"title": "x", "parts": [{"say": "a", "say": "b"}]}', "twice"), "title.json": ('{"parts": [{"say": "a"}]}', "title"),
             "none.json": ('{"title": "x", "parts": []}', "empty"), "list.json": ("[]", "title"), "secs.json": ('{"title": "x", "parts": [{"say": "a", "seconds": NaN}]}', "seconds"),
             "cams.json": ('{"title": "x", "parts": [{"camera": "A"}, {"camera": "B"}, {"say": "a"}]}', "part 2"), "deep.json": ("[" * 100000, "JSON"), "say.json": ('{"title": "x", "parts": [{"say": 5}]}', "part 1")}
    for n, (text, _) in wrong.items():
        write(n, text)
    (scripts / "bytes.json").write_bytes(b"\xff\xfe\x00")
    (scripts / "dir.json").mkdir()
    (scripts / "notes.txt").write_text("not a script")
    rows = web.get("/teleprompter/scripts").json()["scripts"]
    ok("a new file is in the list without a restart, broken ones do it no harm", len(rows) == 13 and next(x for x in rows if x["file"] == "good.json")["title"] == "Good", [x["file"] for x in rows])
    said = {n: bad(n) for n in wrong}
    ok("  each broken one says what is wrong", all(w in said[n] for n, (_, w) in wrong.items()) and bad("bytes.json") and bad("dir.json"), said)
    s = module.read(scripts / "good.json")["steps"]
    ok("camera changes belong to the part after them", [(x["say"], x["do"], x["camera"]) for x in s] ==
       [("One two", None, "A"), (None, "Press", None), ("Three", "Smile", "b"), (None, None, None), (None, None, "A")], s)
    ok("the example in the repository is right", module.read(Path(module.__file__).parent.parent / module.FOLDER / "example.json")["title"])
    long = "Good morning! This is the fastest coffee I know, and you can make it half asleep. Try it. " + "word " * 30
    r = module.lines(long)
    ok("long text: in lines of a dozen words at most, nothing lost, cut at a sentence or a comma first", " ".join(r).split() == long.split()
       and max(len(x.split()) for x in r) <= module.LINE and r[:2] == ["Good morning!", "This is the fastest coffee I know,"], r)
    r = module.parse(json.dumps({"title": "x", "parts": [{"camera": "A", "do": "Smile", "say": long, "seconds": 20}]}))["steps"]
    ok("  its camera change and what to do come once, with the first; its seconds stay the same together", [x["camera"] for x in r] == ["A"] + [None] * (len(r) - 1)
       and [x["do"] for x in r] == ["Smile"] + [None] * (len(r) - 1) and abs(sum(x["seconds"] for x in r) - 20) < 0.001, r)
    manual = (Path(module.__file__).parent / "README.md").read_text().split("## Teleprompter scripts")[1]
    ok("  and the one in the manual", len(module.parse(manual[manual.index("    {\n"):manual.index("\n    }\n") + 6])["steps"]) >= 6)
    (folder / "outside.json").write_text('{"title": "Secret", "parts": [{"say": "x"}]}')
    away = [do("open", file=f) for f in ("../outside.json", str(folder / "outside.json"), "..%2Foutside.json", "good.json/../../outside.json", "", None, 5)]
    ok("a name that leads out of the folder opens nothing", not any(r["ok"] for r in away) and look()["script"] is None
       and web.get("/teleprompter/../outside.json").status_code == 404, away[0]["msg"])
    ok("  a broken one doesn't open either", not do("open", file="key.json")["ok"])

    # moving on by hand; OBS records all the while, so nothing is asked before the start
    obs.run(obs.recording("STARTED"))
    obs.air("c")
    went.clear()
    r = do("open", file="good.json")
    settle()
    ok("opened: at the start, nothing has moved", r["ok"] and r["script"]["at"] == -1 and not shown and r["camera"]["coming"]["name"] == "A" and r["camera"]["coming"]["parts"] == 1, r["camera"])
    r = do("next", at=-1)
    settle()
    ok("Start: the first part, its scene on air", r["script"]["at"] == 0 and obs.program == "a" and shown == ["a"] and went == [0.0], (shown, went))
    r = do("next", at=0)
    ok("  the change that comes is told before", r["camera"]["coming"]["name"] == "b" and r["camera"]["coming"]["parts"] == 1 and shown == ["a"], r["camera"])
    run = r["script"]["run"]
    both = [threading.Thread(target=do, args=("next",), kwargs={"run": run, "at": 1}) for _ in range(2)]
    [t.start() for t in both], [t.join() for t in both]
    settle()
    ok("two pages press at the same moment: one step, one change", look()["script"]["at"] == 2 and shown == ["a", "b"] and went == [0.0, 20.0], (look()["script"]["at"], shown))
    ok("  a press for another script does nothing", do("next", run=run - 1, at=2)["script"]["at"] == 2)
    do("next"), do("back"), do("back")
    settle()
    r = look()
    ok("Back: the words go back, the camera stays, the page offers the change", r["script"]["at"] == 1 and obs.program == "b" and shown == ["a", "b"] and r["camera"]["offer"] == "A", r["camera"])
    do("camera")
    settle()
    ok("  pressed: it changes", obs.program == "a" and shown[-1] == "a")
    do("next")
    settle()
    ok("  and on again: the part's own change", obs.program == "b" and shown == ["a", "b", "a", "b"], shown)
    for _ in range(9):
        do("next")
    settle()
    r = look()
    ok("the end: on the last shot, and it stays there", r["script"]["at"] == 5 and obs.program == "a" and r["camera"]["coming"] is None and r["camera"]["offer"] is None, r["camera"])
    do("keep", q=r["ask"]["id"]), obs.air("b"), shown.clear()
    r = do("again")
    settle()
    ok("  Back to start: before the first part, on the scene the script starts from", r["script"]["at"] == -1 and not r["playing"] and shown == ["a"] and obs.program == "a", shown)
    shown.clear()

    # what can not be done
    d.app["shots"].pop("c", None)
    r = script("odd.json", {"say": "x"}, {"camera": "Kitchen"}, {"say": "y"}, {"camera": "C"}, {"say": "z"}, {"camera": "B"}, {"say": "<img src=x>"})
    ok("a scene that isn't in OBS, or has no shot: said before it starts", r["script"]["problems"] == ["There is no scene “Kitchen” in OBS. This camera change will be skipped.",
       "“C” has no saved shot. The scene will change, but the camera will not move."], r["script"]["problems"])
    went.clear()
    do("next")
    a = do("next")
    ok("  not in OBS: skipped with a note, the reading goes on; the one without a shot comes like any other", "Kitchen" in a["camera"]["skipped"] and not shown and obs.program == "a"
       and a["camera"]["coming"]["name"] == "C" and not a["camera"]["coming"]["skipped"], (a["camera"], shown))
    do("next")
    settle()
    b = look()
    ok("  no shot: OBS changes, the head gets no move, nothing is left over", obs.program == "c" and shown == ["c"] and not went and d.going is None and not d.covered
       and not b["note"] and not b["camera"]["skipped"] and b["camera"]["offer"] is None and b["camera"]["text"] == "On air: C", b["camera"])
    obs.air("a")
    settle()
    went.clear()
    module.CHANGING_S, secs = 0.0, module.CHANGING_S       # as if the change was a while ago
    r = look()["camera"]["offer"]
    do("camera")
    module.CHANGING_S = secs
    settle()
    b = look()
    ok("  another scene was chosen in OBS: the page offers it, and it changes", r == "C" and obs.program == "c" and not went and b["camera"]["offer"] is None and not b["note"], (r, b["camera"], b["note"]))
    for prev in ("a", "c"):                 # the second: it is on air already
        do("back"), do("back")
        if prev == "a":
            obs.air("a")
        obs.studio, obs.preview = True, "b"
        obs.run(obs.on_event("StudioModeStateChanged", {"studioModeEnabled": True}))
        settle()
        went.clear()
        do("next"), do("next")
        settle()
        b = look()
        ok(f"  in studio mode, with {prev.upper()} on air: the same", obs.program == "c" and not went and b["script"]["at"] == 2 and b["camera"]["offer"] is None and not b["note"], (b["camera"], b["note"]))
    obs.studio, obs.preview = False, None
    obs.run(obs.on_event("StudioModeStateChanged", {"studioModeEnabled": False}))
    shown.clear()

    from app_base import cli
    get, cli._get = cli._get, lambda *a: {"name": "stagehand", "app": d.state()}
    try:
        write("noshot.json", {"title": "x", "parts": [{"camera": "C", "say": "x"}]})
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            codes = [module.check([str(scripts / f)], folder) for f in ("noshot.json", "odd.json")]
    finally:
        cli._get = get
    said = said.getvalue().splitlines()
    ok("  check: without a shot it is OK, with a note; not in OBS is wrong", codes == [0, 1] and "OK  1 lines" in said[0] and "Note: “C” has no saved shot." in said[0] and "WRONG" in said[1], said)
    do("next")
    settle()
    ok("  the next good one happens", obs.program == "b" and shown == ["b"])

    # auto-play
    shown.clear()
    script("auto.json", {"camera": "A", "say": "x", "seconds": 0.6}, {"do": "y", "seconds": 0.6}, {"camera": "B", "say": "z", "seconds": 0.6})
    t, seen = time.time(), {}
    r = do("play")
    until(lambda: look()["script"]["at"] == 0, 1)
    r = look()
    ok("Auto-play: the seconds to the next change", r["playing"] and 1.0 < r["camera"]["coming"]["seconds"] <= 1.25, r["camera"]["coming"])
    counts, second = [], threading.Thread(target=lambda: [(look(), time.sleep(0.05)) for _ in range(30)])
    second.start()
    while time.time() - t < 4 and look()["playing"]:
        r = look()
        seen.setdefault(r["script"]["at"], time.time() - t)
        if r["camera"]["coming"] and r["script"]["at"] >= 0:
            counts.append(r["camera"]["coming"]["seconds"])
        time.sleep(0.03)
    took = time.time() - t
    second.join()
    ok("  each part its time, then it stands at the end", abs(seen.get(1, 9) - 0.6) < 0.25 and abs(seen.get(2, 9) - 1.2) < 0.3 and abs(took - 1.8) < 0.4 and look()["script"]["at"] == 3, (seen, took))
    ok("  the seconds only go down; each change once, with two pages asking", counts == sorted(counts, reverse=True) and shown == ["a", "b"], shown)
    module.LEAD_S = 0.6

    def afresh():
        r = do("again")
        if r["ask"]:
            do("keep", q=r["ask"]["id"])
        settle()
        shown.clear()
        return do("play")
    r = afresh()
    time.sleep(0.3)
    m = look()["script"]
    ok("  3, 2, 1 first: nothing changes yet", r["script"]["at"] == m["at"] == -1 and 0 < m["lead"] < r["script"]["lead"] <= 0.6 and not shown, m["lead"])
    ok("  then it begins", until(lambda: look()["script"]["at"] == 0, 1) and until(lambda: shown == ["a"], 1))
    afresh()
    ok("  a tap skips the rest of it", do("next")["script"]["at"] == 0 and look()["playing"])
    afresh()
    web.post("/stop")
    time.sleep(0.8)
    ok("  Stop ends it: nothing begins", look()["script"]["at"] == -1 and not look()["playing"])
    module.LEAD_S = 0.05
    words = {"say": " ".join(["word"] * 140), "do": None, "camera": None, "seconds": None}
    ok("  a part without seconds: by its words and the reading speed", module.secs(words, 140) == 60 and module.secs(words, 70) == 120)
    ok("  the speed is kept, within limits", do("speed", value=9999)["speed"] == module.FASTEST and json.loads(rig.path.read_text())["app"]["reading_speed"] == module.FASTEST and not do("speed", value="x")["ok"])
    do("speed", value=140)
    shown.clear()
    script("long.json", {"say": "x", "seconds": 0.5}, {"say": "y", "seconds": 30}, {"camera": "A", "say": "z"})
    do("play")
    time.sleep(0.7)
    r = do("back")
    time.sleep(0.6)
    ok("Back in auto-play: it pauses", not r["playing"] and look()["script"]["at"] == 0)
    do("play")
    time.sleep(0.2)
    r = do("pause")
    time.sleep(0.5)
    ok("Pause: it stands", r["script"]["at"] == look()["script"]["at"] == 0 and look()["script"]["done"] == r["script"]["done"] > 0.1)
    do("play"), do("next")
    ok("a tap in auto-play goes on sooner, and it goes on playing", look()["playing"] and look()["script"]["at"] == 1)
    web.post("/stop")
    ok("Stop pauses it too", not look()["playing"] and look()["note"] == "Stopped.", look()["note"])
    script("alone.json", {"say": "x", "seconds": 1.6}, {"camera": "A", "say": "y", "seconds": 5})
    do("play")
    for _ in range(4):                      # another program looks, nobody reads
        time.sleep(0.5)
        r = web.get("/teleprompter/state").json()
    ok("nobody reads: it pauses by itself, no camera change", not r["playing"] and "not open" in r["note"] and r["script"]["at"] == 0 and not shown, (r["note"], shown))

    # Stop between the press and OBS
    calls, call = [], obs.call

    async def slow(what, **more):
        if what == "GetSceneList":
            await asyncio.sleep(0.2)
        return await call(what, **more)
    obs.call = slow
    script("fast.json", {"camera": "A", "say": "x"}, {"camera": "B", "say": "y"}, {"camera": "A", "say": "z"})
    obs.air("c")
    do("next"), do("next"), do("next")
    until(lambda: obs.program == "a", 3)
    settle()
    ok("three changes in a row: it ends on the newest", obs.program == "a" and shown[-1] == "a", shown)
    obs.call = call

    async def refuse(uuid):
        raise ObsError("no answer")
    d.show = refuse
    do("back"), do("next", at=1), do("back"), do("back"), do("next")
    settle()
    ok("OBS refuses: said, the reading goes on", "was not changed" in look()["note"] and look()["script"]["at"] == 1, look()["note"])
    d.show = counted
    obs.up = False
    r = do("next")
    ok("OBS is gone: said, the reading goes on", r["script"]["at"] == 2 and "OBS is not connected" in r["camera"]["text"], r["camera"])
    obs.up = True

    # the browser on this Mac
    opened = []
    module.open_url = opened.append
    far = {"X-Forwarded-For": "192.0.2.7"}
    ok("Open in my browser: this Mac only, always the same address", web.post("/teleprompter/browser", headers=far).status_code == 403
       and web.post("/teleprompter/browser", headers={"Origin": "http://evil.example"}).status_code == 403
       and web.post("/teleprompter/browser?url=http://evil.example", json={"url": "http://evil.example"}).status_code == 200 and opened == [base + "/teleprompter"], opened)
    opened.clear()
    ok("Watch the tutorial, in the dock: the same", web.post("/tutorial", headers=far).status_code == 403
       and web.post("/tutorial", headers={"Origin": "http://evil.example"}).status_code == 403
       and web.post("/tutorial").status_code == 200 and opened == [module.TUTORIAL] and f'href="{module.TUTORIAL}"' in web.get("/").text, opened)
    ok("the page is there, on another device too", "teleprompter.js" in web.get("/teleprompter", headers=far).text)

    recording(ok, module, d, obs, web, do, look, script)
    back_to_start(ok, module, d, obs, web, do, look, script, shown, went)
    obs.run(obs.recording("STARTED"))

    # for real: the head goes, the page says so
    d.mover.go = go
    moving(ok, sim, d, obs, web, do, look, script)
    obs.run(obs.recording("STARTED"))
    obs.air("b")
    until(lambda: d.going is None)
    script("move.json", {"camera": "A", "say": "x"})
    do("next")
    ok("the camera moves: the page says so", until(lambda: look()["camera"]["now"] == "moving", 2) and look()["camera"]["text"] == "Moving to A…", look()["camera"])
    ok("  and when it is there", until(lambda: look()["camera"]["now"] == "there") and near(sim, Shot(0.0, 0.0, None)), look()["camera"])
    ok("closed: the list again, on every page", do("close")["script"] is None and look()["script"] is None)
    d.close()
    server.should_exit = True


def recording(ok, module, d, obs, web, do, look, script) -> None:
    """What the teleprompter asks about recording in OBS. The camera changes nothing here."""
    module.CONFIRM_S, module.LEAD_S = 0.6, 0.1
    now = lambda *s: obs.run(obs.recording(*s))         # noqa: E731 - somebody presses it in OBS itself

    def fresh(rec, how="asked"):
        obs.rec_as = how
        now(rec)
        r = script("rec.json", {"say": "x", "seconds": 30}, {"say": "y", "seconds": 30})
        obs.rec_asked.clear()
        return r

    def say(what, **more):
        return do(what, q=(look()["ask"] or {}).get("id"), **more)

    def at():
        return look()["script"]["at"]

    def answered():
        return until(lambda: not (look()["ask"] or {}).get("busy"), 3)

    # before the start
    r = fresh("STARTED")
    ok("OBS records: the page says so, Start asks nothing", r["recording"] == "on" and do("play")["ask"] is None and look()["playing"] and until(lambda: at() == 0, 2) and not obs.rec_asked, r["recording"])
    for how in ("play", "next"):
        fresh("STOPPED")
        r = do(how)
        time.sleep(0.2)
        ok(f"OBS doesn't record: {how} asks first, nothing begins", r["ask"]["of"] == "start" and r["recording"] == "off" and at() == -1 and not look()["playing"] and not obs.rec_asked, r["ask"])
        first, r = r["ask"]["id"], do(how)
        ok("  pressed again: the same question", r["ask"]["id"] == first and r["script"]["at"] == -1)
        r = say("record")
        ok("  Record and start: it waits for OBS", r["ask"]["busy"] and r["script"]["at"] == -1 and not r["playing"], r["ask"])
        ok("  and begins only when OBS records", until(lambda: look()["ask"] is None, 2) and look()["recording"] == "on" and obs.rec == "STARTED" and until(lambda: at() == 0, 2)
           and look()["playing"] == (how == "play") and obs.rec_asked == ["StartRecord"], obs.rec_asked)
    do("again"), say("keep")
    r = do("play")
    ok("Back to start in the middle, Keep recording, Start: not asked again", r["ask"] is None and r["playing"])
    until(lambda: at() == 0, 2)
    now("STOPPED")
    ok("  it is stopped in OBS while the script runs: the page says so, the reading goes on", look()["recording"] == "off" and look()["playing"] and look()["ask"] is None)
    do("pause")
    ok("  going on after a pause: not asked", do("play")["playing"] and look()["ask"] is None)
    web.post("/stop")
    do("again")
    r = do("play")
    ok("  Back to start and Start now: asked", r["ask"]["of"] == "start" and not r["playing"])
    r = say("start")
    ok("Start without recording: it begins, OBS is asked nothing", r["ask"] is None and r["playing"] and obs.rec_asked == ["StartRecord"], obs.rec_asked)

    fresh("STOPPED")
    r = do("play")["ask"]["id"]
    both = [threading.Thread(target=do, args=("record",), kwargs={"q": r}) for _ in range(4)]
    [t.start() for t in both], [t.join() for t in both]
    until(lambda: at() == 0, 2)
    ok("two devices press Record at the same moment: OBS is asked once", obs.rec_asked == ["StartRecord"] and look()["ask"] is None, obs.rec_asked)
    do("again"), now("STOPPED")
    do("play")
    ok("  an answer to an old question does nothing", do("start", q=r)["ask"] and do("record")["ask"] and do("record", q=r)["ask"]["busy"] is False and at() == -1 and obs.rec_asked == ["StartRecord"])
    say("start")
    ok("  answered on one device, it is closed on the other", look()["ask"] is None and do("record", q=r + 1)["ask"] is None and obs.rec_asked == ["StartRecord"])
    for what in ("back", "stop"):
        fresh("STOPPED")
        do("play")
        do("back") if what == "back" else web.post("/stop")
        ok(f"{what} at the question: the start page again", look()["ask"] is None and at() == -1 and not look()["playing"] and not obs.rec_asked)
    do("play"), say("record"), web.post("/stop")
    time.sleep(0.6)
    ok("Stop while OBS is starting: nothing begins", at() == -1 and not look()["playing"] and look()["ask"] is None)

    fresh("STOPPED", "refused")
    do("play"), say("record"), answered()
    r = look()
    ok("OBS refuses: said, not started", "refused" in r["ask"]["why"] and not r["playing"] and r["script"]["at"] == -1, r["ask"])
    obs.rec_as = "asked"
    say("record")
    ok("  Try again: it begins", until(lambda: look()["playing"], 2) and look()["recording"] == "on")
    fresh("STOPPED", "silent")
    do("next"), say("record"), answered()
    r = look()
    ok("OBS says yes and doesn't record: said, not started", "did not confirm" in r["ask"]["why"] and r["recording"] == "off" and r["script"]["at"] == -1, r["ask"])
    now("STARTED")
    ok("  it records after all: nothing begins by itself", look()["recording"] == "on" and at() == -1 and look()["ask"])
    now("PAUSED")
    ok("  paused after that: the old reason is gone", look()["recording"] == "paused" and look()["ask"]["why"] == "")
    now("RESUMED")
    ok("  Start: it begins as it was chosen first, by taps", do("play")["script"]["at"] == 0 and not look()["playing"])

    fresh("PAUSED")
    r = do("play")
    ok("paused in OBS is not recording: asked", r["recording"] == "paused" and r["ask"], r["ask"])
    say("record")
    ok("  Resume and start", until(lambda: look()["playing"], 2) and look()["recording"] == "on" and obs.rec_asked == ["ResumeRecord"], obs.rec_asked)
    fresh("STOPPED")
    now("STARTED", "STOPPING")
    do("play"), say("record")
    time.sleep(0.2)
    ok("OBS is still finishing a file: that is not recording", not look()["playing"] and look()["ask"]["busy"] and not obs.rec_asked, obs.rec_asked)
    now("STOPPED")
    ok("  the new recording comes after it", until(lambda: look()["playing"], 2) and obs.rec_asked == ["StartRecord"])

    fresh("STOPPED")
    obs.up = False
    r = do("play")
    ok("OBS is gone: asked, he can start", r["recording"] is None and r["ask"]["of"] == "start")
    say("record"), answered()
    ok("  Record from an old page: not started, said", "not connected" in look()["ask"]["why"] and at() == -1 and not obs.rec_asked, look()["ask"])
    ok("  Start without recording: it begins", say("start")["playing"])
    obs.up = True
    fresh("STOPPED")
    d._down()
    ok("connected again: it asks OBS what it records", look()["recording"] is None and (obs.run(d._up()), look()["recording"])[1] == "off")

    # the end
    def end(rec, how="asked"):
        fresh("STARTED", how)
        do("next"), now(rec), do("next")
        return do("next")
    r = end("STOPPED")
    ok("the end, OBS doesn't record: nothing is asked", r["script"]["at"] == 2 and r["ask"] is None and not r["was"])
    r = end("STARTED")
    ok("the end while it records: asked, also when it was started in OBS", r["ask"]["of"] == "stop" and r["was"] and obs.rec == "STARTED" and not obs.rec_asked, r["ask"])
    for what in ("next", "play", "pause", "record", "start", "end"):
        do(what)
    web.post("/stop")
    time.sleep(0.2)
    ok("  a clicker's presses, a press without the question, and Stop: it goes on recording, the question stays", look()["ask"] == r["ask"] and obs.rec == "STARTED" and not obs.rec_asked and at() == 2)
    r = r["ask"]["id"]
    both = [threading.Thread(target=do, args=("end",), kwargs={"q": r}) for _ in range(4)]
    [t.start() for t in both], [t.join() for t in both]
    ok("  Stop recording, pressed on two devices: OBS is asked once, and it stopped", until(lambda: look()["ask"] is None, 2) and look()["recording"] == "off" and look()["was"] and obs.rec_asked == ["StopRecord"], obs.rec_asked)
    end("STARTED")
    r = say("keep")
    ok("Keep recording: closed, it records on", r["ask"] is None and r["recording"] == "on" and not obs.rec_asked)
    do("again")
    ok("  Back to start, Start: not asked, it still records", do("play")["playing"] and look()["ask"] is None)
    end("STARTED"), now("STOPPING", "STOPPED")
    ok("stopped in OBS meanwhile: the question is closed", look()["ask"] is None and look()["was"] and look()["recording"] == "off" and not obs.rec_asked)
    ok("paused at the end: asked too", end("PAUSED")["ask"]["of"] == "stop" and say("end")["ask"]["busy"] and until(lambda: look()["recording"] == "off", 2))
    for how, word in (("refused", "refused"), ("silent", "did not confirm")):
        end("STARTED", how), say("end"), answered()
        ok(f"the stop is {how}: said, the question stays", word in look()["ask"]["why"] and look()["recording"] == "on", look()["ask"])
    obs.rec_as = "asked"
    say("end")
    ok("  Try again: stopped", until(lambda: look()["recording"] == "off", 2) and look()["ask"] is None)
    end("STARTED")
    obs.up = False
    say("end"), answered()
    ok("OBS is gone at the end: not said to be stopped", look()["recording"] is None and look()["ask"] and not obs.rec_asked)
    obs.up = True
    fresh("STARTED")
    do("play"), until(lambda: at() == 0, 2), do("pause"), do("back"), do("close")
    ok("Stop, pause, back and closing never touch the recording", obs.rec == "STARTED" and not obs.rec_asked and look()["ask"] is None)


def back_to_start(ok, module, d, obs, web, do, look, script, shown, went) -> None:
    """Back to start ends the take: the start page, the question while OBS records, then the scene the script starts from."""
    module.CONFIRM_S, module.LEAD_S = 0.6, 0.3
    now = lambda *s: obs.run(obs.recording(*s))         # noqa: E731
    settle = lambda: time.sleep(0.25)                   # noqa: E731
    obs.rec_as = "asked"

    def take(rec="STARTED", how="next", first="A", air="c"):
        """In the second line, on B; "c" was on air before."""
        now("STARTED")
        script("take.json", {"say": "x", "seconds": 30, **({"camera": first} if first else {})}, {"camera": "B", "say": "y", "seconds": 30}, {"say": "z", "seconds": 30})
        obs.air(air)
        do(how), do("next")
        if how == "play":
            do("next")
        until(lambda: obs.program == "b", 2)
        now(rec)
        obs.rec_asked.clear(), shown.clear(), went.clear()

    def say(what):
        return do(what, q=(look()["ask"] or {}).get("id"))

    def start_page(r):
        return r["script"]["at"] == -1 and not r["playing"] and r["ask"] is None

    for how in ("play", "next", "paused"):
        take("STOPPED", "next" if how == "next" else "play")
        playing = look()["playing"]
        if how == "paused":
            do("pause")
        r = do("again")
        settle()
        time.sleep(0.3)
        ok(f"Back to start ({how}), not recording: the start page, the first scene and its shot, nothing starts", playing == (how != "next") and start_page(r) and start_page(look())
           and obs.program == "a" and shown == ["a"] and went == [0.0] and not obs.rec_asked, (r["ask"], shown, went))
    do("again")
    settle()
    ok("  again on the start page: nothing", shown == ["a"] and start_page(look()))

    for rec in ("STARTED", "PAUSED"):
        for answer in ("keep", "end"):
            take(rec, "play")
            r = do("again")
            settle()
            ok(f"Back to start, {rec}: asked, OBS stays as it is", r["ask"]["of"] == "stop" and r["script"]["at"] == -1 and not r["playing"] and obs.program == "b" and not shown and obs.rec == rec and not obs.rec_asked, r["ask"])
            for what in ("next", "play", "back", "again", "record", "start", "end", "keep"):
                do(what)
            settle()
            ok("  presses without its button: the question stays, nothing starts or stops", look()["ask"] == r["ask"] and look()["script"]["at"] == -1 and not look()["playing"] and not shown and not obs.rec_asked)
            at_change, show = [], d.show

            async def seen(uuid, show=show, at_change=at_change):
                at_change.append(obs.rec)
                return await show(uuid)
            d.show = seen
            say(answer)
            until(lambda: shown, 2)
            d.show = show
            settle()
            ok(f"  {answer}: the start page, then the first scene" + (", once it has stopped" if answer == "end" else ""), start_page(look()) and obs.program == "a" and shown == ["a"] and went == [0.0]
               and at_change == ["STOPPED" if answer == "end" else rec] and obs.rec_asked == (["StopRecord"] if answer == "end" else []), (at_change, obs.rec_asked))
    for how, word in (("refused", "refused"), ("silent", "did not confirm")):
        take()
        obs.rec_as = how
        do("again"), say("end")
        until(lambda: not look()["ask"]["busy"], 3)
        r = do("play")
        ok(f"the stop is {how}: said, the question stays, no scene change", word in r["ask"]["why"] and r["script"]["at"] == -1 and not r["playing"] and not shown and obs.rec == "STARTED", r["ask"])
        obs.rec_as = "asked"
        say("end")
        ok("  Try again: stopped, then the first scene", until(lambda: obs.program == "a", 2) and obs.rec == "STOPPED" and start_page(look()))
    take()
    do("again"), now("STOPPING")
    settle()
    ok("stopped in OBS itself: it waits until it has stopped", look()["ask"] and not shown)
    now("STOPPED")
    ok("  then the first scene", until(lambda: obs.program == "a", 2) and start_page(look()))
    take("STOPPING")
    r = do("again")
    settle()
    ok("  Back to start while OBS stops: the same", r["ask"] and not shown and (now("STOPPED"), until(lambda: obs.program == "a", 2))[1] and start_page(look()))

    take("STARTED")
    run = look()["script"]["run"]
    both = [threading.Thread(target=do, args=("again",), kwargs={"run": run, "at": 1}) for _ in range(4)]
    [t.start() for t in both], [t.join() for t in both]
    q = look()["ask"]["id"]
    both = [threading.Thread(target=do, args=(w,), kwargs={"q": q, "run": run, "at": -1}) for w in ("end", "keep", "end", "keep")]
    [t.start() for t in both], [t.join() for t in both]
    until(lambda: obs.program == "a", 2)
    settle()
    ok("two devices press it, and answer, at the same moment: one question, one change", start_page(look()) and shown == ["a"] and len(obs.rec_asked) <= 1, (shown, obs.rec_asked))

    # what drops the way back
    def dropped(what, act, page=True):
        take()
        do("again"), act()
        settle()
        now("STOPPED")
        settle()
        ok(f"{what} at the question: no way back any more", not shown and (not page or start_page(look())), shown)
    dropped("Stop", lambda: web.post("/stop"))
    take()
    do("again"), web.post("/stop")
    ok("  the question stays after Stop, and it records on", look()["ask"]["of"] == "stop" and obs.rec == "STARTED" and not obs.rec_asked)
    say("keep")
    settle()
    ok("  answered: the start page, nothing moves", start_page(look()) and not shown and not went and obs.program == "b")
    dropped("the scene changed by hand", lambda: obs.air("c"))
    ok("  that scene stays", obs.program == "c")
    dropped("another script", lambda: script("other.json", {"camera": "A", "say": "x"}))
    dropped("closing", lambda: do("close"), page=False)
    take()
    do("again"), d._down()
    r = look()
    ok("OBS is gone at the question: the start page, and it says to look there", start_page(r) and "still recording" in r["note"], r["note"])
    obs.run(d._up())
    settle()
    ok("  connected again: nothing changes by itself", not shown and look()["recording"] == "on")

    # while OBS is busy with the change
    call = obs.call

    async def slow(what, **more):
        if what == "SetCurrentProgramScene":
            await asyncio.sleep(0.3)
        return await call(what, **more)
    for what in ("a line", "the way back"):
        take("STOPPED")
        do("back")
        obs.air("c")
        went.clear()
        obs.call = slow
        do("next") if what == "a line" else (do("next"), time.sleep(0.5), went.clear(), do("again"))
        time.sleep(0.1)
        web.post("/stop")
        time.sleep(0.6)
        ok(f"Stop while OBS changes the scene for {what}: the camera doesn't move after it", not went and d.going is None and not d.covered and obs.program == ("b" if what == "a line" else "a"), (went, obs.program))
        obs.call = call
        obs.air("c"), obs.air("a")
        settle()
        ok("  the next change by hand moves it as ever", went == [0.0], went)
    take("STARTED")
    obs.call = slow
    do("again"), say("keep"), time.sleep(0.1), do("next")
    time.sleep(0.9)
    ok("Start during the way back: the script goes on, on its first scene", look()["script"]["at"] == 0 and obs.program == "a" and look()["ask"] is None, obs.program)
    obs.call = call

    # which scene
    take("STOPPED", first=None)
    do("again")
    settle()
    ok("the first line has no camera: the scene that was on air before the script", obs.program == "c" and shown == ["c"], shown)
    take("STOPPED", first=None)
    do("back"), do("back")
    now("STARTED")
    do("next"), now("STOPPED"), do("again")
    settle()
    ok("  also after going back to the start page with ← and on again", obs.program == "c", obs.program)
    obs.scenes["gone"] = []
    obs.run(d._read())
    take("STOPPED", first=None, air="gone")
    del obs.scenes["gone"]
    obs.run(d._read())
    r = do("again")
    settle()
    ok("  that one is not in OBS any more: nothing changes", start_page(r) and not shown and obs.program == "b" and not look()["note"], look()["note"])
    take("STOPPED", first="Kitchen")
    r = do("again")
    settle()
    ok("the first scene is not in OBS: skipped, the start page says so", start_page(r) and not shown and obs.program == "b" and "Kitchen" in r["script"]["problems"][0], shown)
    take("STOPPED", first="C", air="a")
    do("again")
    settle()
    ok("the first scene has no saved shot: only the scene changes", obs.program == "c" and not went and d.going is None and not d.covered and not look()["note"], went)
    obs.studio, obs.preview = True, "c"
    obs.run(obs.on_event("StudioModeStateChanged", {"studioModeEnabled": True}))
    take()
    do("again"), say("end")
    until(lambda: obs.program == "a", 2)
    settle()
    ok("studio mode: the same", obs.program == "a" and went == [0.0] and obs.rec == "STOPPED" and start_page(look()), (obs.program, went))
    obs.studio, obs.preview = False, None
    obs.run(obs.on_event("StudioModeStateChanged", {"studioModeEnabled": False}))

    # in the 3, 2, 1, and at the end
    now("STOPPED")
    script("take.json", {"camera": "A", "say": "x", "seconds": 30})
    do("play"), say("record")
    until(lambda: look()["playing"], 2)
    r = do("again")
    time.sleep(0.5)
    ok("Back to start in the 3, 2, 1: it doesn't begin, and it asks", r["ask"]["of"] == "stop" and look()["script"]["at"] == -1 and not look()["playing"])

    def end():
        take()
        do("next"), do("next")
        return look()
    r = end()
    say("keep")
    r = do("again")
    settle()
    ok("the end, Keep recording, Back to start: not asked again, the first scene", start_page(r) and obs.program == "a" and shown == ["a"] and obs.rec == "STARTED" and not obs.rec_asked, (r["ask"], shown))
    end()
    say("keep"), do("back")
    ok("  back in the script after it, then Back to start: asked", do("again")["ask"])
    end()
    say("end")
    until(lambda: obs.rec == "STOPPED", 2)
    settle()
    before = list(shown)
    r = do("again")
    settle()
    ok("the end, Stop recording: the scene stays until Back to start is pressed", not before and start_page(r) and shown == ["a"])
    q = end()["ask"]["id"]
    r = do("again")
    settle()
    ok("Back to start at the open question of the end: the same question first", r["ask"]["id"] == q and r["script"]["at"] == -1 and not shown and do("next")["script"]["at"] == -1)
    say("keep")
    ok("  answered: the start page, the first scene", until(lambda: obs.program == "a", 2) and start_page(look()))


def moving(ok, sim, d, obs, web, do, look, script) -> None:
    """Stop camera and Back to start while the simulated head really turns."""
    obs.run(obs.recording("STOPPED"))
    d.app["shots"]["b"] = {**d.app["shots"]["b"], "pan": 40.0, "turn": None}
    obs.air("a")
    until(lambda: d.going is None)

    def turned():
        """From the first shot, in degrees; the simulated head's true place: what it reports while it moves comes late."""
        return off(sim, Shot(0.0, 0.0, None))

    def to_b():
        script("way.json", {"camera": "A", "say": "x", "seconds": 60}, {"camera": "B", "say": "y", "seconds": 60})
        do("play"), do("start", q=look()["ask"]["id"])
        do("next"), do("next")
        return until(lambda: d.going == "b", 3) and until(lambda: 3 < turned() < 37, 10)

    def stands():
        time.sleep(0.8)
        a = turned()
        time.sleep(1.2)
        return abs(turned() - a) < 0.1 and d.going is None and not d.mover.holds

    on = to_b()
    r = web.post("/stop").json()
    s = look()
    ok("Stop camera in the middle of a move: it stands, the script waits where it is", on and r["ok"] and stands() and 3 < turned() < 39 and s["script"]["at"] == 1 and not s["playing"] and s["script"]["done"] > 0
       and obs.rec == "STOPPED" and look()["script"]["done"] == s["script"]["done"], turned())
    ok("  Play goes on with the words, the camera still stands", do("play")["playing"] and stands() and look()["camera"]["offer"] == "B", look()["camera"])
    do("again")
    ok("Back to start after that: the camera goes to the first shot", until(lambda: d.at("a") and d.going is None) and near(sim, Shot(0.0, 0.0, None)), d.where())
    on = to_b()
    do("again")
    ok("Back to start in the middle of a move: it turns round to the first shot", on and until(lambda: obs.program == "a", 2) and until(lambda: d.at("a") and d.going is None) and look()["script"]["at"] == -1, d.where())
    on = to_b()
    until(lambda: d.at("b") and d.going is None)
    do("again")
    until(lambda: turned() < 35, 10)
    web.post("/stop")
    ok("Stop camera on the way back: it stands, nothing goes on by itself", on and stands() and turned() > 3 and look()["script"]["at"] == -1 and not look()["playing"], turned())


def prompter() -> None:
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder, seed=9)
    try:
        prompter_now(rig, sim, *direct(rig, folder), folder)
    finally:
        rig.close()


def older() -> None:
    """What an older version left in OBS; the simulated zoom's name; --port."""
    folder = Path(tempfile.mkdtemp())
    rig, sim = make(folder, seed=13)
    try:
        renamed(rig, sim, *direct(rig, folder))
        port(rig, folder)
    finally:
        rig.close()


def renamed(rig, sim, d, obs) -> None:
    use(d, "cam")
    for s in "ab":
        obs.air(s)
        obs.run(d.save())
    obs.run(d.set({"cover": "animation"}))
    until(lambda: d.going is None)
    obs.run(d._covers())
    until(lambda: obs.cover("a") == 1.0 and obs.cover("b") == 0.0)
    # as the version before left them: the old name, with a filter of the user's before it and one after; one is switched off
    old = {u: obs.filters[u][0] for s in "ab" for u in obs.covers(s)}
    for n, (u, f) in enumerate(old.items()):
        f.update(filterName="OBS Scenes cover", filterEnabled=n == 0, filterSettings={**f["filterSettings"], "contrast": 0.25})
        obs.filters[u] = [{"filterName": "Sharpen", "filterKind": "sharpness_filter_v2", "filterEnabled": True, "filterSettings": {}}, f,
                          {"filterName": "LUT", "filterKind": "clut_filter", "filterEnabled": True, "filterSettings": {}}]
    # a source of the user's own whose filter only happens to have that name
    obs.filters["logo"] = [{"filterName": "OBS Scenes cover", "filterKind": "color_filter_v2", "filterEnabled": True, "filterSettings": {}}]
    want = json.loads(json.dumps(obs.filters).replace("OBS Scenes cover", "Stagehand cover"))
    want["logo"] = json.loads(json.dumps(obs.filters["logo"]))
    items = json.dumps(obs.scenes)

    def begin():
        """OBS is connected, as at a start of the program."""
        obs.asked.clear()
        obs.run(d._up())
        return [w for w in obs.asked if w in ("SetSourceFilterName", "CreateSourceFilter", "CreateInput", "RemoveInput", "RemoveSourceFilter")]
    asked = begin()
    check("a cover's filter from the version before: the new name", len(old) == 2 and asked == ["SetSourceFilterName"] * 2, asked)
    check("  its settings, order and on or off as they were, no second one", until(lambda: obs.filters == want, 3), obs.filters)    # (the one on air fades)
    check("  the covers themselves are the same", json.dumps(obs.scenes) == items)
    asked = begin()
    check("  the next start changes nothing", asked == [] and until(lambda: obs.filters == want, 3) and json.dumps(obs.scenes) == items, asked)
    obs.air("a")
    check("  it still goes up and down by it", until(lambda: obs.cover("a") == 0.0 and obs.cover("b") == 1.0), (obs.cover("a"), obs.cover("b")))
    d.close()

    from app_base import simlink
    real, rig.sim, was = rig.sim, None, rig.sim
    try:
        check("the simulated zoom is not offered with a real head", not any(z["simulated"] or z["name"] == simlink.SIM_ZOOM for z in rig.zooms()), rig.zooms())
    finally:
        rig.sim = was
    room = simlink.Room("http://127.0.0.1:18798")       # nobody is there: only its plugin is asked for
    rig.sim = room
    try:
        check("  with the simulated room it is, with the key older saved files have", [(z["key"], z["name"], z["simulated"]) for z in rig.zooms() if z["key"] != "phone_in_obs"]
              == [("panasonic_fz_esp32_bridge", "Simulated zoom", True)], rig.zooms())
    finally:
        rig.sim = real


def port(rig, folder: Path) -> None:
    """./stagehand start --port N: the pages that OBS loads are at that port too. (no head, no OBS, no page: only as far as the app is made)"""
    import runpy
    import signal

    from app_base import cli
    from app_base import rig as rig_module
    apps, made = [], []
    was = cli.ROOT, cli.run, rig_module.Rig, sys.argv, [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]
    cli.ROOT, sys.argv = folder, ["stagehand"]
    cli.run = lambda app: apps.append(app) or 0
    rig_module.Rig = lambda *a, **k: rig

    class Enough(Exception):
        pass
    try:
        with contextlib.suppress(SystemExit):
            runpy.run_module("stagehand_app", run_name="__main__")
        app, make_it = apps[0], apps[0].make

        def as_far(r):
            made.append(make_it(r)[0].__self__)
            raise Enough
        app.make = as_far
        with contextlib.suppress(Enough):
            was[1](app, ["start", "--no-browser", "--port", "18871"])
        d = made[0]
        check("--port: the covers, the phone's page and a stream's page are at that port", all(u.startswith("http://127.0.0.1:18871") for u in (
            d.covers.page, d._phone_page, d._stream_page)), (d.covers.page, d._phone_page, d._stream_page))
        d.close()
    finally:
        cli.ROOT, cli.run, rig_module.Rig, sys.argv = was[:4]
        for s, h in zip((signal.SIGINT, signal.SIGTERM, signal.SIGHUP), was[4]):
            signal.signal(s, h)


PARTS = {f.__name__: f for f in (motion, director, safezone, covered, camera, change, prompter, older)}


def main(which: list[str]) -> int:
    """Each part in a program of its own, all at once: the simulated heads run in real time."""
    if len(which) == 1:
        try:
            PARTS[which[0]]()
        except Exception as e:  # noqa: BLE001
            check(f"{which[0]}: {type(e).__name__}", False, e)
        return bool(FAILED)
    t = time.time()
    parts = {n: subprocess.Popen([sys.executable, "-m", "stagehand_app.tests", n], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for n in which or PARTS}
    bad = []
    for n, p in parts.items():
        print(f"--- {n}\n{p.communicate()[0]}", flush=True)
        if p.returncode:
            bad.append(n)
    print(f"{'ALL OK' if not bad else 'FAILED: ' + ', '.join(bad)} ({time.time() - t:.0f} s)")
    return bool(bad)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
