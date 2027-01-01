"""What happens when. The rule of the whole app: change the scene in OBS, and the camera goes to that scene's shot.

    scene goes on air -> its cover is up already (covers.py) -> the head and zoom go to its shot (motion.py) -> they stand
    still, or the move has ended without that -> the cover fades to the live picture

OBS tells of the new scene when its transition is over. That is the right moment to start: until then the scene before is
still partly on air, with the same camera live in it. The new scene needs no news to look right, its cover is up already.

A shot outside the safe zone (zones.py) is not gone to, and nothing goes to a shot while the zone's edges are being driven: the
live picture shows, and the panel says why.

Stop, or a hand on the stick, ends all that: the cover comes down and the live picture shows. Nothing moves again
until the next scene change (or "Go there").

Shots are kept by the scene's UUID, with its name (rig.app, saved with the rig). A scene without a shot moves nothing. The
places of all of them are put into the head's own stored poses (slots.py), and it goes there by those.

A head that was switched off has lost its poses, and its angles may count from somewhere else: the shots saved before that are
marked "old" until Line up has put them right, and the panel says so."""
from __future__ import annotations

import asyncio
import base64
import copy
import math
import re
import secrets
import socket
import time
from pathlib import Path
from concurrent.futures import TimeoutError as LateError

from fastapi import Body, FastAPI, Request
from fastapi.responses import Response, StreamingResponse

from app_base.cli import ROOT

from . import cameras, stream
from .covers import PREFIX, Covers
from .drawn import STEP_S
from .motion import LOST, OUTSIDE, SPEED, Mover, Shot, from_sdk, to_sdk
from .obslink import ObsError, ObsLink
from .phone import KEY as PHONE_ZOOM
from .phone import Phone, on_mac, qr_svg
from .prompter import FOLDER, RECORD, Prompter
from .response import wrap
from .zones import Zones

KINDS = ("still", "animation", "live")
DEFAULTS = {"camera": None, "cover": "still", "move_speed": SPEED, "shots": {}, "password": "", "streams": {}}
NOT_A_CAMERA = re.compile(r"audio|^image|^color_source|^text_|^slideshow", re.I)
PICTURE_LATE_S = 0.4       # the camera's picture reaches OBS this long after the moment, at most: waited before a still
# another value: the panel in OBS loads itself again
PAGE = int(max(f.stat().st_mtime for f in (Path(__file__).parent / "web").glob("*") if f.suffix in (".html", ".js", ".css")))
SWITCHED_OFF = "The head seems to have been switched off: its angles may count from somewhere else now. Use Line up before you change scenes."
AT_DEG, AT_ZOOM = 0.6, 0.09
SYNC_S = 2.0
LOOK_S = 10.0              # the cameras plugged into the Mac are looked for this often
WAKE_S = 5.0               # the phone's page in OBS has not said anything for this long: OBS loads it again
PHONE = {"uuid": "phone", "name": "Phone", "kind": "phone"}     # chosen without a source in OBS: "uuid" names it here, its safe zone too
STREAM = "http://127.0.0.1:8081/"   # what the address box starts with
CHANGE_S = 60.0             # a change of cameras may take this long: many scenes, a camera that starts slowly
SAVE_S = 8.0                # the head stores a pose within a second or so; it may be putting others back just then
FADING_S = 20.0            # a transition whose end was never told is taken as over after this


def shows(c: dict) -> str:
    """What this chosen camera is, in the words of _of."""
    return "stream:" + c["url"] if c.get("kind") == "stream" else c["uuid"]


def address(port: int) -> str:
    """The panel's address for other devices on the network; "" without one. Nothing is sent: this only asks which way
    a message to the local network would go (to the internet it could be a VPN)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("224.0.0.251", 9))
        except OSError:
            return ""
        ip = s.getsockname()[0]
    return "" if ip.startswith(("127.", "169.254.", "0.")) else f"http://{ip}:{port}/"


class Director:
    def __init__(self, rig, port: int = 8797):
        self.rig, self.side = rig, rig.sides[rig.roles[0]]
        self.app = rig.app
        for k, v in DEFAULTS.items():
            self.app.setdefault(k, v if not isinstance(v, dict) else {})
        for k in ("longest", "speed", "no_zoom"):      # settings there were once
            self.app.pop(k, None)
        self.stills = ROOT / f"stagehand-stills{'-sim' if rig.sim is not None else ''}"
        self.stills.mkdir(exist_ok=True)
        self.scenes: list[dict] = []        # [{"uuid", "name"}] as OBS lists them, top first
        self.inputs: list[dict] = []
        self.has_camera: dict[str, bool] = {}
        self.inside: set[str] = set()       # scenes that have it in a group or in a scene of theirs
        self.plugged: list[dict] = []       # cameras plugged into this Mac
        self._looked = self._awake = 0.0
        self.program: str | None = None
        self.preview: str | None = None
        self.studio = False
        self.pressed: str | None = None     # the scene the panel is putting on air
        self.collection = ""
        self.going: str | None = None       # the scene the camera is on its way to
        self.covered = False                # the scene on air has its cover up
        self.came_from: tuple | None = None # where the drawn camera was when it left (the animation)
        self.note, self.note_t = "", 0.0
        self.lining: str | None = None
        self._gen = 0
        self._way: asyncio.Task | None = None
        self._look: asyncio.Task | None = None
        self._fading = 0.0                  # since when a transition runs (0: none)
        self._tidy = asyncio.Lock()         # one at a time puts covers in order
        self._changing = False              # OBS is changing collections: hands off
        self._port, self._phone_page = port, f"http://127.0.0.1:{port}/phone"
        self._stream_page = f"http://127.0.0.1:{port}/stream.html?id="
        self.zones = Zones(rig)
        self.phone = Phone(self.app, rig.save, rig.say)
        self.phone.wanted = (self.app["camera"] or {}).get("kind") == "phone"
        rig.own_zooms.append(self.phone.zoom_plugin())
        if rig.zoom_key == PHONE_ZOOM:      # saved; the rig did not know it yet
            rig._open_zoom(PHONE_ZOOM)
        self.mover = Mover(rig, rig.roles[0], say=rig.say, speed=lambda: self.app["move_speed"], wanted=self.places,
                           switched_off=self._switched_off)
        self.mover.begin()
        self.prompter = Prompter(self, ROOT / FOLDER, lambda: address(port))
        rig.on_stop = self._stopped
        rig.on_drive = self._by_hand
        rig.on_head = self._head
        self.obs = ObsLink(self._event, self._up, self._down, self.app["password"], rig.say)
        self.covers = Covers(self.obs, f"http://127.0.0.1:{port}")
        asyncio.run_coroutine_threadsafe(self._keep_synced(), self.obs.loop)

    # -- small things --
    def kind(self, uuid: str) -> str:
        return (self.app["shots"].get(uuid) or {}).get("cover") or self.app["cover"]

    def _say(self, msg: str) -> None:
        self.note, self.note_t = msg, time.time()
        if msg:
            self.rig.say(msg)

    def name(self, uuid: str | None) -> str:
        return next((s["name"] for s in self.scenes if s["uuid"] == uuid), "")

    def current(self) -> str | None:
        """The scene the panel is about: the one chosen in OBS (studio mode: in the preview)."""
        return self.preview if self.studio and self.preview else self.program

    def where(self) -> dict | None:
        safe = self.side.safe
        w = safe.last_reported() if safe is not None else None
        if w is None:
            return None
        x = self.rig.zoom.x_now() if self.rig.zoom is not None else None
        return {"pan": round(w.pan, 1), "tilt": round(w.tilt, 1), "zoom": None if x is None else round(x, 2)}

    def _zoom_for(self, shot: dict) -> float | None:
        """Another phone may zoom less than the one the shot was saved with, or not at all: as far as it can."""
        z = self.rig.zoom
        return min(shot["zoom"], z.max_x) if shot["zoom"] and z is not None and self.rig.zoom_key == PHONE_ZOOM and z.max_x else shot["zoom"]

    def at(self, uuid: str) -> bool:
        """Does the camera stand at this scene's shot?"""
        a, b = self.where(), self.app["shots"].get(uuid)
        if a is None or b is None:
            return False
        b = {**b, "zoom": self._zoom_for(b)}
        return abs(wrap(a["pan"] - b["pan"])) < AT_DEG and abs(a["tilt"] - b["tilt"]) < AT_DEG and (
            not a["zoom"] or not b["zoom"] or abs(math.log(a["zoom"] / b["zoom"])) < AT_ZOOM)

    # -- the head's stored poses --
    def places(self) -> list[tuple[float, float]]:
        """Where the shots are, as the head counts: those of the scenes in OBS first. (the mover's thread asks)"""
        here = [s["uuid"] for s in list(self.scenes)]
        shots = dict(self.app["shots"])
        out = []
        for u in [u for u in here if u in shots] + [u for u in shots if u not in here]:
            s = shots[u]
            if s.get("turn") is None:           # saved before there were stored poses, or before the head was switched off
                at = self.mover.place(s["pan"], s["tilt"])
                if at is None:
                    continue
                s["turn"] = from_sdk(*at)["turn"]
            if not self.zones.outside(s):
                out.append(to_sdk(s))
        return out

    def _switched_off(self) -> None:
        for s in list(self.app["shots"].values()):
            s["old"], s["turn"] = True, None
        self.zones.old()
        self.rig.save()

    def warnings(self) -> list[str]:
        """What stays in the panel until it is put right."""
        return [LOST] * self.mover.adrift + [SWITCHED_OFF] * any(s.get("old") for s in list(self.app["shots"].values()))

    # -- OBS: what is in it --
    async def _up(self) -> None:
        self.covers.forget()
        for left in range(60, -1, -1):          # while OBS is still starting it refuses everything
            try:
                await self.obs.call("GetSceneList")
                break
            except ObsError as e:
                if "not ready" not in str(e) or not left:
                    raise
                await asyncio.sleep(0.5)
        self._changing, self._fading = False, 0.0
        await self.prompter.look()
        await self.covers.rename_old()
        await self._read(new=True)
        await self._covers()

    def _down(self) -> None:
        self._gen += 1
        self.prompter.recorded(None)
        self.going, self.covered, self.program, self.preview, self.scenes = None, False, None, None, []
        self.mover.cancel()

    async def _read(self, new: bool = False) -> None:
        """new: just connected, or another collection."""
        o = self.obs
        lst = await o.call("GetSceneList")
        self.scenes = [{"uuid": s["sceneUuid"], "name": s["sceneName"]} for s in reversed(lst["scenes"])]
        if self.program is None:
            self.program = lst["currentProgramSceneUuid"]
        elif self.program != lst["currentProgramSceneUuid"]:
            self._look_again()
        self.preview = lst["currentPreviewSceneUuid"]
        self.studio = (await o.call("GetStudioModeEnabled"))["studioModeEnabled"]
        self.collection = (await o.call("GetSceneCollectionList"))["currentSceneCollectionName"]
        self.inputs = [{"uuid": i["inputUuid"], "name": i["inputName"], "of": await self._of(i)} for i in (await o.call("GetInputList"))["inputs"]
                       if not NOT_A_CAMERA.search(i["inputKind"]) and not i["inputName"].startswith(PREFIX)]
        self.phone.wanted = (self.app["camera"] or {}).get("kind") == "phone" or any(i["of"] == "phone" for i in self.inputs)
        # shots go by UUID. A copied or imported collection has all new ones: there the same name is the same scene. Not
        # later: a new scene may have the name of one that was deleted, and has no shot
        have, shots = {s["uuid"] for s in self.scenes}, self.app["shots"]
        new = new and not have & set(shots)
        for s in self.scenes:
            if s["uuid"] in shots:
                shots[s["uuid"]]["name"] = s["name"]
                continue
            old = new and next((u for u, d in shots.items() if u not in have and d["name"] == s["name"]
                        and d.get("collection") == self.collection), None)
            if old:
                shots[s["uuid"]] = shots.pop(old)
        self.covers.keep(have)

    async def _of(self, i: dict) -> str | None:
        """What this source shows, whatever its name: "phone" (our page), "device:<id>" (a camera plugged in),
        "stream:<address>" (a camera on the network: our page for it, or the address itself in a Browser source)."""
        if i["inputKind"] != "browser_source" and "capture" not in i["inputKind"]:
            return None
        try:
            s = (await self.obs.call("GetInputSettings", inputUuid=i["inputUuid"])).get("inputSettings") or {}
        except ObsError:                # deleted just now
            return None
        url = s.get("url") or ""
        if url == self._phone_page:
            return "phone"
        if url.startswith(self._stream_page):
            url = self.app["streams"].get(url.removeprefix(self._stream_page))
        elif url and url == getattr(self.rig.sim, "page", None):
            url = self.rig.sim.stream
        return f"stream:{url}" if url else f"device:{s['device']}" if s.get("device") else None

    def camera(self) -> dict | None:
        """Its source in OBS, if there is one."""
        c = self.app["camera"]
        if c and c.get("kind"):
            all_ = [i for i in self.inputs if i["of"] == shows(c)]
            return next((i for i in all_ if i["uuid"] == c.get("source")), None) or next(iter(all_), None)
        return c and (next((i for i in self.inputs if i["uuid"] == c["uuid"]), None)
                      or next((i for i in self.inputs if i["name"] == c["name"]), None))

    async def _covers(self) -> None:
        """Every scene has the cover it should have; those not on air have it up."""
        async with self._tidy:
            await self._covers_now()
        await self._find()

    async def _covers_now(self) -> None:
        cam = self.camera()
        if self._changing or (cam is None and not (self.app["camera"] or {}).get("kind")):
            return
        for s in list(self.scenes):
            u, shot = s["uuid"], self.app["shots"].get(s["uuid"])
            if u == self.program and self.going is not None:
                continue                                # on air and on its way: afterwards
            up = u != self.program or self.covered
            still = str(self.stills / shot["still"]) if shot and shot.get("still") else None
            await self.covers.ensure(
                u, s["name"], self.kind(u) if shot and not self.zones.outside(shot) else "live", cam["uuid"] if cam else "", still, shot["size"] if shot else (1920, 1080), up,
                {x["uuid"] for x in self.scenes})
            if u != self.program or self.covered:       # as it is now: another scene may have gone on air meanwhile
                await self.covers.up(u)
            else:
                self.covers.down(u)

    async def _find(self) -> None:
        """Which scenes have the camera: the panel's button says Add in the others."""
        cam = self.camera()
        for u in [s["uuid"] for s in self.scenes] if cam or (self.app["camera"] or {}).get("kind") else []:
            items = (await self.obs.call("GetSceneItemList", sceneUuid=u))["sceneItems"] if cam else []
            self.has_camera[u] = any(i["sourceUuid"] == cam["uuid"] for i in items)
            if cam and not self.has_camera[u] and await cameras.holds(self.obs, u, cam["uuid"]):
                self.inside.add(u)
            else:
                self.inside.discard(u)

    async def _keep_synced(self) -> None:
        """What has no event of its own (the camera moved within a scene, a source renamed) is seen here."""
        while True:
            await asyncio.sleep(SYNC_S)
            if self.obs.up and not self._changing:
                try:
                    await self._read()
                    await self._covers()
                    await self._wake_phone()
                except (ObsError, KeyError, StopIteration) as e:
                    self.rig.say(f"OBS: {e}")

            if time.time() - self._looked > LOOK_S:
                await self.look()

    async def _wake_phone(self) -> None:
        """OBS was there before this program and could not load the phone's page: once more."""
        i, now = next((i for i in self.inputs if i["of"] == "phone"), None), time.time()
        if i is None or self.phone.in_obs():
            self._awake = now
        elif now - self._awake > WAKE_S:
            self._awake = now
            await self.obs.call("PressInputPropertiesButton", inputUuid=i["uuid"], propertyName="refreshnocache")

    async def _event(self, kind: str, d: dict) -> None:
        if kind == "CurrentProgramSceneChanged":
            self._fading = 0.0
            if d["sceneUuid"] != self.program:
                await self._on_air(d["sceneUuid"])
            else:
                self._look_again()      # Duplicate and a new scene: OBS sends this event while it still names the scene before
        elif kind == "SceneTransitionStarted":
            self._fading = time.time()
        elif kind == "SceneTransitionEnded":
            self._fading = 0.0
            self._look_again()
        elif kind == "RecordStateChanged":
            rec = RECORD.get(d["outputState"].removeprefix("OBS_WEBSOCKET_OUTPUT_"))
            if rec:
                self.prompter.recorded(rec)
        elif kind == "CurrentPreviewSceneChanged":
            self.preview = d["sceneUuid"]
        elif kind == "StudioModeStateChanged":
            self.studio = d["studioModeEnabled"]
            await self._read()
        elif kind == "CurrentSceneCollectionChanging":
            self._changing = True
            self._gen += 1
            self.going, self.covered = None, False
            self.mover.cancel()
            self.covers.forget()
        elif kind == "CurrentSceneCollectionChanged":
            self.program = None
            await self._up()
        elif kind in ("SceneCreated", "SceneRemoved", "SceneNameChanged", "SceneListChanged", "InputNameChanged",
                      "InputRemoved", "SceneItemCreated", "SceneItemRemoved", "SceneItemListReindexed") and not self._changing:
            await self._read()
            await self._find()

    def _look_again(self) -> None:
        """Is the scene on air another one than we were told? Asked a moment later, apart from the events: they come first."""
        if self._look is None or self._look.done():
            self._look = asyncio.get_running_loop().create_task(self._look_now())

    async def _look_now(self) -> None:
        for _ in range(2):
            await asyncio.sleep(0.12)
            gen = self._gen
            try:
                now = (await self.obs.call("GetSceneList"))["currentProgramSceneUuid"]
            except ObsError:
                return
            if gen == self._gen and now and now != self.program and not self._changing and time.time() - self._fading > FADING_S:
                await self._read()
                await self._on_air(now)
                return

    # -- a scene goes on air --
    async def _on_air(self, uuid: str) -> None:
        self._gen += 1
        gen, self.program = self._gen, uuid
        shot = self.app["shots"].get(uuid)
        why = "Stopped. The camera stays where it is." if self.prompter.aired(uuid) else self._stays(uuid)
        self._end_lining()
        mine, self.pressed = uuid == self.pressed and self.studio, None
        if mine:
            self.preview = uuid
        self.covered = shot is not None and not why and not self._changing and uuid in self.covers.of
        self.going = None                               # the move there was is over, whatever happens below
        if shot is None or why:                         # the camera stays where it is now
            self.mover.cancel()
        if shot is not None and why:
            self._say(why)
            if self.zones.drive is not None:
                self.zones.drive["msg"] = why
            self._reveal(uuid)
        # those that just left the air, and this one if it was half down
        todo = [self.covers.up(u) for u in self.covers.of if u != uuid or not why]
        if uuid not in self.covers.clean and not self._changing:        # a copy: the first one's cover goes out before that is put up
            todo.insert(0, self.covers.own(uuid, {s["uuid"] for s in self.scenes}))
        if mine:                                        # OBS may have put the scene before there: the panel would be about that one
            todo.append(self.obs.call("SetCurrentPreviewScene", sceneUuid=uuid))
        for t in todo:
            try:
                await t
            except ObsError as e:                       # a scene deleted just now: the camera goes all the same
                self.rig.say(f"OBS: {e}")
        if shot is not None and not why and not self._changing and gen == self._gen:
            await self._go(uuid, gen)

    def _stays(self, uuid: str) -> str:
        """Why the camera does not go to this scene's shot now ("": it goes)."""
        if self.zones.drive is not None:
            return f"The safe zone is being set: the camera does not go to {self.name(uuid)}."
        if self.lining is not None:             # its angles may be wrong
            return "Line up ended, the scene was changed. The camera stays where it is."
        return OUTSIDE if self.zones.outside(self.app["shots"].get(uuid)) else ""

    async def _go(self, uuid: str, gen: int) -> None:
        shot, t0 = self.app["shots"][uuid], time.time()
        self.came_from = next(iter(self.mover.drawn.ahead()), None)
        self.going = uuid
        loop, done = asyncio.get_running_loop(), asyncio.Event()
        end: dict = {}

        def finished(ok: bool, why: str) -> None:
            end.update(ok=ok, why=why)
            loop.call_soon_threadsafe(done.set)
        self.mover.go(Shot(shot["pan"], shot["tilt"], self._zoom_for(shot), shot.get("turn")), finished)

        async def wait() -> None:
            while not done.is_set():        # the mover always says how it ended; if it ever hangs, no cover stays up for good
                try:
                    await asyncio.wait_for(done.wait(), 1.0)
                except asyncio.TimeoutError:
                    if gen != self._gen:
                        return
                    if time.time() > self.mover.until:
                        self._say(f"{self.name(uuid)}: no word that the camera is there. The live picture shows.")
                        self._reveal(uuid)
                        await done.wait()
            if gen != self._gen:
                return
            self.going = None
            if end["ok"]:
                self._say("")
                self.rig.say(f"{self.name(uuid)}: there after {time.time() - t0:.1f} s")
                await asyncio.sleep(0 if not self.covered else 0.15)    # the picture is a little later than the head
            else:
                self._say(end["why"])
            if gen == self._gen:
                self._reveal(uuid)
        if self._way is not None:
            self._way.cancel()
        self._way = loop.create_task(wait())        # kept: asyncio itself holds a task only weakly

    def _reveal(self, uuid: str | None) -> None:
        self.covered = False
        if uuid is not None:
            self.covers.down(uuid)

    def _end_way(self) -> None:
        """Whatever was going on is over; what is on air shows live. (any thread)"""
        self._gen += 1
        self.going = None
        self.mover.cancel()
        if self.covered:
            self.obs.loop.call_soon_threadsafe(self._reveal, self.program)

    def _stopped(self, why: str) -> None:
        self.prompter.stopped()
        self._end_way()
        self.mover.stop()               # also a move this program knows nothing of any more
        if self.obs.up:
            self.note, self.note_t = "Stopped. It moves again at the next scene change.", time.time()

    def _head(self, role: str, head) -> None:
        if head is None:
            self.mover.lost()
        if head is None and self.zones.drive is not None:       # switched off, its angles may count from somewhere else after
            self.zones.cancel()
            self._say("The head was lost. The safe zone was not changed.")

    def _by_hand(self) -> None:
        if self.going is not None or self.covered or self.mover.holds:
            self._end_way()
        self.note = ""

    # -- the panel's buttons --
    async def save(self, shown: str | None = None) -> dict:
        """shown: the scene the panel named when Save was pressed; no other one is saved."""
        await self._read()
        if self._look is not None:
            await self._look
        uuid, cam = self.current(), self.camera()
        on_air = (await self.obs.call("GetSceneList"))["currentProgramSceneUuid"]
        if (shown and shown != uuid) or on_air != self.program:
            return {"ok": False, "msg": "The scene was changed. Not saved."}
        if uuid is None or cam is None:
            return {"ok": False, "msg": "Choose the camera first." if self.app["camera"] is None else "Add the camera to this scene first."}
        if cam["of"] == "phone" and (not self.phone.on() or self.phone.state()["dark"]):
            return {"ok": False, "msg": "The phone is not connected." if not self.phone.on() else "The phone sends no picture."}
        if self.zones.drive is not None:
            return {"ok": False, "msg": "Set the safe zone first, or cancel it."}
        if self.going is not None:
            return {"ok": False, "msg": "Wait until the camera is there."}
        if self.side.safe is None:
            return {"ok": False, "msg": "The head is not connected."}
        t, still_since = time.time(), None
        while True:                     # everything stands still, and its picture has arrived in OBS
            w = await asyncio.to_thread(self.side.safe.wait_rest, 0.0)
            zoom = self.rig.zoom
            xs = [x for a, x in list(zoom.hist) if time.time() - a < 0.4] if zoom is not None else []
            if w is None or (xs and max(xs) - min(xs) > 0.02):
                still_since = None
            elif still_since is None:
                still_since = time.time()
            elif time.time() - still_since > PICTURE_LATE_S:
                break
            if time.time() - t > 4.0:
                return {"ok": False, "msg": "The camera is still moving."}
            await asyncio.sleep(0.05)
        if self.zones.outside({"pan": w.pan, "tilt": w.tilt}):
            return {"ok": False, "msg": "The camera stands outside the safe zone. Not saved."}
        others = [to_sdk(s) for u, s in self.app["shots"].items() if u != uuid and s.get("turn") is not None]
        try:                            # it becomes one of the head's stored poses
            at = await asyncio.wait_for(asyncio.wrap_future(self.mover.save_here(others)), SAVE_S)
        except asyncio.TimeoutError:
            at = None
        if uuid != self.current() or self.going is not None:
            return {"ok": False, "msg": "The scene was changed. Not saved."}
        if at is None:
            return {"ok": False, "msg": "The head did not store the shot. Try again."}
        pic = (await self.obs.call("GetSourceScreenshot", sourceUuid=cam["uuid"], imageFormat="jpg", imageCompressionQuality=95))["imageData"]
        data = base64.b64decode(pic.split(",", 1)[1])
        import cv2
        import numpy as np
        h, wd = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).shape[:2]
        f = self.stills / f"{uuid}-{int(time.time())}.jpg"
        f.write_bytes(data)
        old = self.app["shots"].get(uuid) or {}
        self.app["shots"][uuid] = {"name": self.name(uuid), "collection": self.collection, "cover": old.get("cover"),
                                   **from_sdk(*at), "zoom": zoom.x_now() if zoom is not None else None,
                                   "still": f.name, "size": [wd, h]}
        self.rig.save()
        self._end_lining()
        await self._covers()
        if old.get("still") and old["still"] != f.name:
            (self.stills / old["still"]).unlink(missing_ok=True)
        self._say("")
        return {"ok": True, "msg": f"Shot saved for {self.name(uuid)}."}

    async def add(self, shown: str | None) -> dict:
        """The camera goes into the chosen scene. shown: the scene the panel named when the button was pressed; no other one gets it."""
        await self._read()
        uuid, pick, cam = self.current(), self.app["camera"], self.camera()
        if pick is None:
            return {"ok": False, "msg": "Choose the camera first."}
        if uuid is None or uuid != shown:
            return {"ok": False, "msg": "The scene was changed. Nothing was added."}
        if cam is None and not pick.get("kind"):
            return {"ok": False, "msg": "This source is not in OBS any more."}
        await self._put_camera(uuid)
        return {"ok": True, "msg": f"Added to {self.name(uuid)}."}

    async def _put_camera(self, uuid: str) -> None:
        async with self._tidy:          # pressed twice: the second one finds it there
            pick, cam = self.app["camera"], self.camera()
            if cam is None or not await cameras.holds(self.obs, uuid, cam["uuid"]):
                made = await cameras.add(self.obs, uuid, cam["uuid"] if cam else None, *(self._source(pick) if pick.get("kind") else ("", "", {})))
                if pick.get("kind"):
                    pick["source"] = made
                    self.rig.save()
            await self._read()
            await self._covers_now()
            await self._find()

    def _source(self, c: dict) -> tuple[str, str, dict]:
        """The source in OBS that shows this camera: its name, kind and settings."""
        if c["kind"] == "device":
            return c["name"], cameras.DEVICE_KIND, {"device": c["uuid"].split(":", 1)[1], "device_name": c["name"]}
        url = self._phone_page if c["kind"] == "phone" else self._stream_page + c["uuid"].split(":", 1)[1]
        return c["name"], "browser_source", {"url": url, "shutdown": False, "restart_when_active": False, "css": ""}     # it goes on while no scene with it is on air

    # -- which camera --
    async def look(self) -> dict:
        self._looked = time.time()
        self.plugged = await asyncio.to_thread(cameras.plugged_in)
        return {"ok": True, "msg": ""}

    def _asked(self, d: dict) -> tuple[dict | None, str]:
        """The camera the panel's form describes. -> (it, "") or (None, why not)"""
        kind = d.get("kind")
        if kind == "phone":
            return dict(PHONE), ""
        if kind == "device":
            p = next((p for p in self.plugged if p["id"] == d.get("device")), None)
            return ({"uuid": f"device:{p['id']}", "name": p["name"], "kind": "device"}, "") if p else (
                None, "This camera is not there any more." if d.get("device") else "Choose a device.")
        if kind != "stream":
            return None, "Choose Phone, Stream address or Capture device."
        url = str(d.get("url") or "").strip()
        why = stream.wrong(url)
        if why:
            return None, why
        id_ = next((k for k, u in self.app["streams"].items() if u == url), None) or secrets.token_hex(8)
        return {"uuid": f"stream:{id_}", "name": stream.name(url), "kind": "stream", "url": url}, ""

    async def connect(self, d: dict) -> dict:
        """This is the camera now. d: {"kind": "phone", "stream" or "device", "url", "device" (its id), "zoom" (a plugin's key or "none"),
        "agreed": the scenes the user said yes to}. It takes the old one's place in the scenes with a shot; there are some
        that were not agreed to: nothing is changed and the answer is {"ask": {"to", "from", "scenes": [{"uuid", "name"}], "stays"}}."""
        cam, why = self._asked(d)
        zoom = PHONE_ZOOM if d.get("kind") == "phone" else None if d.get("zoom") in (None, "", "none") else str(d["zoom"])
        if cam is not None and zoom and (zoom == PHONE_ZOOM) != (cam["kind"] == "phone") or zoom and not any(z["key"] == zoom for z in self.rig.zooms()):
            why = why or "This zoom is not installed."
        if self.zones.drive is not None:
            why = "Set the safe zone first, or cancel it."
        if why:
            return {"ok": False, "msg": why}
        await self._read()
        was, now, key = self.app["camera"], self.camera(), shows(cam)
        left: list[str] = []
        if was is None or shows(was) != key and not (now and now["of"] == key and cam["kind"] != "phone"):
            source = next((i["uuid"] for i in self.inputs if i["of"] == key), None)
            agreed = d.get("agreed") or []
            if cam["kind"] == "stream" and source is None and not agreed:
                why = await stream.check(cam["url"])
                if why:
                    return {"ok": False, "msg": why}
            scenes, stays = [], []
            for s in [s for s in self.scenes if s["uuid"] in self.app["shots"]] if now and now["uuid"] != source else []:
                here, inside = await cameras.where(self.obs, s["uuid"], now["uuid"])
                scenes += [s] * here
                stays += [s["name"]] * inside
            if stays and not scenes:
                return {"ok": False, "msg": f"Nothing was changed. In {', '.join(stays)}, {was['name']} is inside a group or another scene: take it out there in OBS first."}
            if any(s["uuid"] not in agreed for s in scenes):
                return {"ok": True, "msg": "", "ask": {"to": cam["name"], "from": was["name"], "scenes": scenes, "stays": stays}}
            async with self._tidy:
                if cam["kind"] == "stream":
                    self.app["streams"][cam["uuid"].split(":", 1)[1]] = cam["url"]      # before OBS opens its page
                done = 0
                for s in scenes:
                    try:
                        source = await cameras.replace(self.obs, s["uuid"], now["uuid"], tuple(self.app["shots"][s["uuid"]]["size"]), source, *self._source(cam))
                        done += 1
                    except ObsError as e:
                        self.rig.say(f"OBS: {s['name']}: {e}")
                        left.append(s["name"])
                        await self._read()          # what was made for it may be gone again
                        source = next((i["uuid"] for i in self.inputs if i["of"] == key), None)
                if scenes and not done:
                    return {"ok": False, "msg": f"Nothing was changed. OBS did not let {was['name']} be replaced in {', '.join(left)}."}
                left += [n for n in stays if n not in left]
                self._end_way()
                self._end_lining()
                if now and (now["of"] or "").startswith("device:"):     # chosen again later, it has the safe zone it had as a source of OBS
                    for z in self.app["zones"].values():
                        if was["uuid"] in z:
                            z.setdefault(now["of"], copy.deepcopy(z[was["uuid"]]))
                self.app["camera"] = {**cam, **({"source": source} if source else {})}
        if zoom != self.rig.zoom_key:
            await asyncio.to_thread(self.rig.use_zoom, zoom)
        self.zones.apply()
        self.rig.save()
        await self._read()
        await self._covers()
        name = self.app["camera"]["name"]
        msg = f"{name} is the camera now." + (f" Not in {', '.join(left)}: {was['name']} could not be replaced there." if left else "")
        if left:
            self._say(msg)
        return {"ok": True, "msg": msg, "left": left}

    async def new_scene(self, name: str) -> dict:
        """A new scene in OBS with the camera in it, chosen there too. While OBS streams or records it is only made: what
        viewers see is changed by nobody but the user."""
        name = " ".join(name.split())[:60]
        await self._read()
        if not name:
            return {"ok": False, "msg": "Give the scene a name."}
        if any(s["name"].casefold() == name.casefold() for s in self.scenes):
            return {"ok": False, "msg": f"There is a scene {name} already."}
        if self.app["camera"] is None or self.camera() is None and not self.app["camera"].get("kind"):
            return {"ok": False, "msg": "Choose the camera first."}
        uuid = (await self.obs.call("CreateScene", sceneName=name))["sceneUuid"]
        await self._read()
        await self._put_camera(uuid)
        live = [(await self.obs.call(q)).get("outputActive") for q in ("GetStreamStatus", "GetRecordStatus")]
        if self.studio:
            await self.obs.call("SetCurrentPreviewScene", sceneUuid=uuid)
        elif any(live):
            return {"ok": True, "msg": f"{name} was made. You are live, so choose it in OBS yourself.", "scene": uuid, "chosen": False}
        else:
            await self.obs.call("SetCurrentProgramScene", sceneUuid=uuid)
        return {"ok": True, "msg": f"{name} was made.", "scene": uuid, "chosen": True}

    async def fresh(self) -> dict:
        """As on the very first start, to try the set-up again. The simulated room only; nothing in OBS is changed."""
        if self.rig.sim is None:
            return {"ok": False, "msg": "Only with the simulated head."}
        self._end_way()
        self._end_lining()
        self.zones.cancel()
        await asyncio.to_thread(self.rig.use_zoom, None)
        await asyncio.to_thread(self.rig.forget_head, self.side.role)
        for k, v in DEFAULTS.items():
            self.app[k] = v if not isinstance(v, dict) else {}
        self.app["zones"] = {}
        self.phone.forget()
        self.phone.wanted = any(i["of"] == "phone" for i in self.inputs)
        self.has_camera, self.inside = {}, set()
        self.zones.apply()
        self.rig.save()
        self._say("")
        return {"ok": True, "msg": "Everything is as on the first start. Make a new scene collection in OBS too."}

    async def go(self) -> dict:
        """To the chosen scene's shot now, without a scene change (after Stop, or in studio mode before it goes on air)."""
        uuid = self.current()
        if uuid not in self.app["shots"]:
            return {"ok": False, "msg": "No shot saved for this scene."}
        why = self._stays(uuid)
        if why:
            return {"ok": False, "msg": why}
        self._gen += 1
        gen = self._gen
        self.covered = uuid == self.program and uuid in self.covers.of
        if self.covered:
            await self.covers.up(uuid)
        if gen == self._gen:
            await self._go(uuid, gen)
        return {"ok": True, "msg": ""}

    async def show(self, uuid: str | None) -> dict:
        """This scene on air, at once, in studio mode too. The camera goes when OBS tells of the new scene, as for any change."""
        if not self.name(uuid):
            return {"ok": False, "msg": "This scene is not in OBS any more."}
        if (await self.obs.call("GetSceneList"))["currentProgramSceneUuid"] != uuid:
            self.pressed = uuid
            await self.obs.call("SetCurrentProgramScene", sceneUuid=uuid)
        elif self.studio:
            await self.obs.call("SetCurrentPreviewScene", sceneUuid=uuid)
        return {"ok": True, "msg": ""}

    async def forget(self, uuid: str) -> dict:
        d = self.app["shots"].pop(uuid, None)
        self.rig.save()
        await self._covers()
        if d and d.get("still"):
            (self.stills / d["still"]).unlink(missing_ok=True)
        return {"ok": True, "msg": "Shot removed."}

    async def set(self, d: dict) -> dict:
        if d.get("cover") in KINDS:
            self.app["cover"] = d["cover"]
        if "move_speed" in d:
            self.app["move_speed"] = max(0.1, min(1.0, float(d["move_speed"])))
        if d.get("scene") in self.app["shots"]:
            k = d.get("scene_cover")
            self.app["shots"][d["scene"]]["cover"] = k if k in KINDS else None
        self.rig.save()
        if self.obs.up:
            await self._covers()
        return {"ok": True, "msg": ""}

    # -- the safe zone --
    async def zone(self, do: str) -> dict:
        z, msg = self.zones, ""
        if self.app["camera"] is None:
            return {"ok": False, "msg": "Choose the camera first."}
        if self.side.safe is None and do != "cancel":
            return {"ok": False, "msg": "The head is not connected."}
        if do == "go":
            self._end_lining()
            self.rig.stop("setting the safe zone")
            z.start()
        elif do == "edge":
            why = await asyncio.to_thread(z.edge)
            if why:
                return {"ok": False, "msg": why}
        elif do == "cancel":
            if z.drive is not None:
                self.rig.stop("safe zone cancelled")
                z.cancel()
        elif do in ("skip", "remove"):
            z.answer(None)
            msg = "Safe zone removed: the head may point anywhere." if do == "remove" else "No limits: the head may point anywhere."
        else:
            return {"ok": False, "msg": f"There is no {do}."}
        self.note = ""
        if z.drive is None and self.obs.up:         # a shot outside it has no cover
            try:
                await self._covers()
            except ObsError as e:                   # done again within SYNC_S
                self.rig.say(f"OBS: {e}")
        return {"ok": True, "msg": msg}

    # -- line up: the head was switched off, so its angles count from somewhere else now --
    def _end_lining(self) -> None:
        """The safe zone is in force again."""
        self.lining, self.zones.lining = None, False
        self.zones.apply()

    async def line_up(self, do: str) -> dict:
        uuid = self.current()
        shot = self.app["shots"].get(uuid)
        if do == "cancel":
            self._end_lining()
        elif self.zones.drive is not None:
            return {"ok": False, "msg": "Set the safe zone first, or cancel it."}
        elif shot is None:
            return {"ok": False, "msg": "Choose a scene that has a shot."}
        elif do == "start":
            self._end_way()
            self.lining, self.zones.lining = uuid, True     # the zone's angles are as wrong as the shots': none until it is done
            self.zones.apply()
            zoom = self.rig.zoom
            if zoom is not None and shot["zoom"]:   # the zoom knows where it is: only that goes to the shot by itself
                self.mover.go(Shot(None, None, shot["zoom"]), lambda ok, why: None)
        elif do == "done" and self.lining == uuid:
            w = await asyncio.to_thread(self.side.safe.wait_rest, 2.0) if self.side.safe is not None else None
            here = self.mover.here()
            if w is None or here is None:
                return {"ok": False, "msg": "The head must be connected and standing still."}
            dp, dt = wrap(w.pan - shot["pan"]), w.tilt - shot["tilt"]
            shots = self.app["shots"].values()
            old = [s for s in shots if s.get("old")] or list(shots)     # those saved since the head was switched on again are right
            if shot not in old:
                return {"ok": False, "msg": "This shot was saved after the head was switched on again. Line up with an older one."}
            ref = dict(shot)
            for s in old:                           # as far apart as they were
                apart = to_sdk(s)[0] - to_sdk(ref)[0] if not s.get("old") and None not in (s.get("turn"), ref.get("turn")) else wrap(ref["pan"] - s["pan"])
                s.update(from_sdk(here[0] + apart, s["tilt"] + dt))
            self.zones.shift(dp, dt, bool(ref.get("old")))
            for s in old:
                s.pop("old", None)
            self._end_lining()
            self.rig.save()
            await self._covers()
            return {"ok": True, "msg": f"All shots{' and the safe zone' if self.zones.zone else ''} moved by {-dp:+.1f}° / {dt:+.1f}°."}
        return {"ok": True, "msg": ""}

    # -- the panel --
    def _shown(self, kind: str) -> str:
        """The device or the address of the camera in use, "" if it is no such one."""
        c = self.app["camera"] or {}
        now = shows(c) if c.get("kind") else (self.camera() or {}).get("of") or ""
        return now.removeprefix(kind) if now.startswith(kind) else ""

    def state(self) -> dict:
        shots, cur, cam, where = self.app["shots"], self.current(), self.camera(), self.where()
        scenes = [{"uuid": s["uuid"], "name": s["name"], "on_air": s["uuid"] == self.program, "current": s["uuid"] == cur,
                   "has_camera": self.has_camera.get(s["uuid"], True), "add": not self.has_camera.get(s["uuid"], True) and s["uuid"] not in self.inside, "going": s["uuid"] == self.going, "at": self.at(s["uuid"]),
                   "outside": self.zones.outside(shots.get(s["uuid"])),
                   "shot": None if s["uuid"] not in shots else {k: shots[s["uuid"]].get(k) for k in ("cover", "still", "zoom")}}
                  for s in self.scenes]
        n = sum(1 for s in scenes if s["shot"])
        line = self.obs.why if not self.obs.up else "Camera on its way to " + self.name(self.going) if self.going else \
            f"{n} of {len(scenes)} scenes have a shot"
        return {"page": PAGE, "line": line, "address": address(self._port), "obs": {"up": self.obs.up, "why": self.obs.why, "needs_password": self.obs.needs_password},
                "studio": self.studio, "camera": cam and {"uuid": cam["uuid"], "name": cam["name"]},
                "camera_chosen": self.app["camera"] and {k: v for k, v in self.app["camera"].items() if k != "url"},
                "devices": self.plugged, "device": self._shown("device:"),
                "phone": self.phone.state(), "phone_in_obs": any(i["of"] == "phone" for i in self.inputs), "phone_scan": self.phone.scanning(),
                "cover": self.app["cover"], "move_speed": self.app["move_speed"], "scenes": scenes,
                "going": self.going, "covered": self.covered, "lining": self.lining, "where": where, "zone": self.zones.state(where), "warnings": self.warnings(),
                "note": self.note if time.time() - self.note_t < 12 else ""}

    def routes(self, app: FastAPI) -> None:
        def ask(coro, longest: float = 10.0) -> dict:
            try:
                return self.obs.run(coro, longest)
            except ObsError as e:
                return {"ok": False, "msg": str(e)}
            except LateError:
                return {"ok": False, "msg": "OBS did not answer."}

        @app.post("/shot/save")
        def save(d: dict | None = Body(None)):
            return ask(self.save((d or {}).get("scene")))

        self.phone.routes(app)
        self.prompter.routes(app)

        @app.post("/camera/add")
        def add(d: dict):
            return ask(self.add(d.get("scene")))

        @app.post("/camera/connect")
        def connect(d: dict):
            return ask(self.connect(d), CHANGE_S)

        @app.post("/camera/look")
        def look():
            return ask(self.look())

        @app.get("/camera/stream")
        def stream_now(q: Request):
            """What the address box starts with: the camera's own address only on this Mac, it may hold a password."""
            return {"url": on_mac(q) and self._shown("stream:") or getattr(self.rig.sim, "stream", None) or STREAM}

        @app.get("/stream/pictures")
        def pictures(q: Request, id: str = ""):
            url = self.app["streams"].get(id)
            if url is None or not on_mac(q):
                return Response(status_code=404)
            return StreamingResponse(stream.pictures(url), media_type="application/octet-stream", headers={"Cache-Control": "no-store"})

        @app.post("/scene/new")
        def new_scene(d: dict):
            return ask(self.new_scene(str(d.get("name") or "")))

        @app.post("/fresh")
        def fresh():
            return ask(self.fresh())

        @app.post("/scene/show")
        def show(d: dict):
            return ask(self.show(d.get("scene")))

        @app.get("/panel/qr.svg")
        def panel_qr():
            url = address(self._port)
            return qr_svg(url) if url else Response(status_code=404)

        @app.post("/shot/go")
        def go():
            return ask(self.go())

        @app.post("/shot/forget")
        def forget(d: dict):
            return ask(self.forget(str(d.get("scene"))))

        @app.post("/set")
        def set_(d: dict):
            return ask(self.set(d))

        @app.post("/lineup")
        def lineup(d: dict):
            return ask(self.line_up(str(d.get("do"))))

        @app.post("/zone")
        def zone(d: dict):
            return ask(self.zone(str(d.get("do"))))

        @app.post("/obs/password")
        def password(d: dict):
            self.app["password"] = str(d.get("password") or "")
            self.rig.save()
            self.obs.reconnect(self.app["password"])
            return {"ok": True, "msg": "Trying it…"}

        @app.get("/still/{name}")
        def still(name: str):
            f = self.stills / name
            if not re.fullmatch(r"[\w-]+\.jpg", name) or not f.is_file():
                return Response(status_code=404)
            return Response(f.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})

        @app.get("/live.jpg")
        def live():
            """The camera's picture as OBS has it, for the line up."""
            cam = self.camera()
            if cam is None or not self.obs.up:
                return Response(status_code=404)
            try:
                p = self.obs.run(self.obs.call("GetSourceScreenshot", sourceUuid=cam["uuid"], imageFormat="jpg", imageWidth=640,
                                               imageCompressionQuality=80))["imageData"]
            except (ObsError, LateError):
                return Response(status_code=404)
            return Response(base64.b64decode(p.split(",", 1)[1]), media_type="image/jpeg", headers={"Cache-Control": "no-store"})

        @app.get("/cover/{uuid}")
        def cover(uuid: str):
            """What the animation needs: where the camera points now and in the next half second, the shot, and the scene's name.
            Degrees to the right and up, from the middle of all shots."""
            shot = self.app["shots"].get(uuid)
            if shot is None:
                return Response(status_code=404)
            to = to_sdk(shot) if shot.get("turn") is not None else self.mover.place(shot["pan"], shot["tilt"]) or (-shot["pan"], shot["tilt"])
            all_ = [to, *self.places()]
            mid = [(min(p[k] for p in all_) + max(p[k] for p in all_)) / 2 for k in (0, 1)]
            path = self.mover.drawn.ahead()
            if self.program == uuid and self.going is None and self.came_from and self.covers.off(uuid) and self.at(uuid):
                path = [self.came_from]     # unseen: OBS shows the last picture drawn first when the scene comes on air again
            return {"name": shot["name"], "still": shot.get("still"), "step": STEP_S,
                    "to": [to[0] - mid[0], to[1] - mid[1], shot["zoom"]], "path": [[p - mid[0], t - mid[1], x] for p, t, x in path]}

    def close(self) -> None:
        self._gen += 1
        self.prompter.close()
        self.phone.close()
        self.mover.close()
        if self.obs.up:
            try:
                self.obs.run(self.covers.all_down(), 5.0)
            except Exception:  # noqa: BLE001
                pass
        self.obs.close()


