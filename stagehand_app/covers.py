"""The covers: one source of ours per scene, straight above the camera in that scene, so whatever the scene has on top of
the camera (titles, a logo) stays on top of the cover too.

Every scene has its own. OBS's Duplicate puts the SAME source into the copy, so a cover says whose it is (_owner), and one
that is another scene's is only taken out of the copy: removing the source would take it from its own scene too.

A scene that is NOT on air has its cover up already. So when it goes on air, with any transition and started from anywhere,
its first picture is the cover: nothing has to arrive in time. The cover comes down once the camera is there.

Up and down is an opacity filter on the cover's own source, not the item's visibility: in studio mode OBS puts a copy
of the scene on air, with its own items but the same sources."""
from __future__ import annotations

import asyncio
import re
import time

from .obslink import ObsError, ObsLink

PREFIX = "Cover: "
FILTER, FILTER_KIND = "Stagehand cover", "color_filter_v2"
OLD_FILTER = "OBS Scenes cover"      # what older versions called it: renamed where it is found (rename_old)
KIND = {"still": "image_source", "animation": "browser_source"}
FADE_S = 0.3
PLACE = ("positionX", "positionY", "rotation", "scaleX", "scaleY", "alignment", "cropLeft", "cropRight", "cropTop", "cropBottom",
         "boundsType", "boundsAlignment", "cropToBounds")


class Covers:
    def __init__(self, obs: ObsLink, page: str):
        self.obs, self.page = obs, page
        self.of: dict[str, tuple[str, str]] = {}      # scene uuid -> (the cover's input uuid, its kind)
        self.level: dict[str, float] = {}             # scene uuid -> opacity last asked
        self._fades: dict[str, asyncio.Task] = {}
        self._placed: dict[str, dict] = {}
        self.clean: set[str] = set()                  # scenes looked through for other scenes' covers

    def forget(self) -> None:
        """OBS is gone or shows another collection: what is known of it no longer holds."""
        for t in self._fades.values():
            t.cancel()
        self.of, self.level, self._fades, self._placed, self.clean = {}, {}, {}, {}, set()

    async def rename_old(self) -> None:
        """The covers an older version made get the filter's new name: the same filter, so its settings, its place and
        whether it is on stay as they are."""
        for i in (await self.obs.call("GetInputList"))["inputs"]:
            if not (i["inputName"].startswith(PREFIX) and i.get("inputKind") in KIND.values()):
                continue
            try:
                names = [f["filterName"] for f in (await self.obs.call("GetSourceFilterList", sourceUuid=i["inputUuid"]))["filters"]
                         if f["filterKind"] == FILTER_KIND]
                if OLD_FILTER in names and FILTER not in names:
                    await self.obs.call("SetSourceFilterName", sourceUuid=i["inputUuid"], filterName=OLD_FILTER, newFilterName=FILTER)
            except ObsError:        # deleted just now
                pass

    def keep(self, scenes: set[str]) -> None:
        """Only these scenes are left."""
        for s in set(self.of) - scenes:
            t = self._fades.pop(s, None)
            if t is not None:
                t.cancel()
            self.of.pop(s)
            self.level.pop(s, None)
            self._placed.pop(s, None)

    async def _owner(self, uuid: str) -> str | None:
        """The scene a cover was made for: its page's address or its still's file name says so."""
        now = (await self.obs.call("GetInputSettings", inputUuid=uuid))["inputSettings"]
        m = re.search(r"[?]scene=([^&]+)$", now.get("url") or "") or re.search(r"([^/]+)-\d+[.]jpg$", now.get("file") or "")
        return m and m.group(1)

    async def own(self, scene: str, scenes: set[str]) -> tuple[list[dict], list[dict]]:
        """-> (what is in the scene without covers, its own covers); a cover of another scene is taken out of this one."""
        items = (await self.obs.call("GetSceneItemList", sceneUuid=scene))["sceneItems"]
        rest, ours = [], []
        for i in items:
            if not (i["sourceName"].startswith(PREFIX) and i.get("inputKind") in KIND.values()):
                rest.append(i)
                continue
            uuid = i["sourceUuid"]
            owner = next((s for s, (u, _) in self.of.items() if u == uuid and s in scenes), None) or await self._owner(uuid)
            if owner != scene and owner in scenes:
                try:
                    await self.obs.call("RemoveSceneItem", sceneUuid=scene, sceneItemId=i["sceneItemId"])
                except ObsError:        # taken out already
                    pass
            else:
                ours.append(i)
        self.clean.add(scene)
        return rest, ours

    async def ensure(self, scene: str, name: str, kind: str, camera: str, still: str | None, size, up: bool, scenes: set[str]) -> bool:
        """The scene has the cover of this kind (or none: "live"), above its camera and lined up with it.
        -> is the camera in this scene?"""
        rest, ours = await self.own(scene, scenes)
        cam = next((i for i in rest if i["sourceUuid"] == camera), None)
        want = KIND.get(kind) if cam is not None and (kind != "still" or still) else None
        have = next((i for i in ours if i["inputKind"] == want), None)
        for i in ours:
            if i is not have:
                await self.obs.call("RemoveInput", inputUuid=i["sourceUuid"])
        if want is None:
            self.of.pop(scene, None)
            return cam is not None
        settings = {"file": still, "unload": False} if kind == "still" else {
            "url": f"{self.page}/cover.html?scene={scene}", "width": size[0], "height": size[1], "fps_custom": True, "fps": 60,
            "shutdown": False, "restart_when_active": False, "css": ""}
        if have is None:
            level = 1.0 if up else 0.0
            new = None
            for n in ("", " (2)", " (3)"):
                try:        # hidden until it is in place
                    new = await self.obs.call("CreateInput", sceneUuid=scene, inputName=PREFIX + name + n, inputKind=want,
                                              inputSettings=settings, sceneItemEnabled=False)
                    break
                except ObsError as e:
                    last = e
            if new is None:
                raise last
            uuid, item = new["inputUuid"], new["sceneItemId"]
            await self.obs.call("CreateSourceFilter", sourceUuid=uuid, filterName=FILTER, filterKind=FILTER_KIND,
                                filterSettings={"opacity": level})
            self.level[scene] = level
            self._placed.pop(scene, None)
        else:
            uuid, item = have["sourceUuid"], have["sceneItemId"]
            if have["sourceName"] != PREFIX + name:         # the scene was renamed, or the name was not free yet
                try:
                    await self.obs.call("SetInputName", inputUuid=uuid, newInputName=PREFIX + name)
                except ObsError:
                    pass
            now = (await self.obs.call("GetInputSettings", inputUuid=uuid))["inputSettings"]
            if any(now.get(k) != v for k, v in settings.items()):
                await self.obs.call("SetInputSettings", inputUuid=uuid, inputSettings=settings)
            elif want == "browser_source" and scene not in self.of:     # just connected: OBS may have tried the page too early
                await self.obs.call("PressInputPropertiesButton", inputUuid=uuid, propertyName="refreshnocache")
        self.of[scene] = (uuid, kind)
        # where the camera is in the scene, the cover is too
        t = await self._camera_place(cam, size, still if kind == "still" else None)
        if self._placed.get(scene) != t or have is None:
            await self.obs.call("SetSceneItemTransform", sceneUuid=scene, sceneItemId=item, sceneItemTransform=t)
            self._placed[scene] = t
        at = sorted(i["sceneItemIndex"] for i in rest).index(cam["sceneItemIndex"]) + 1
        if have is None or have["sceneItemIndex"] != at:
            await self.obs.call("SetSceneItemIndex", sceneUuid=scene, sceneItemId=item, sceneItemIndex=at)
        if have is None or not have["sceneItemEnabled"]:
            await self.obs.call("SetSceneItemEnabled", sceneUuid=scene, sceneItemId=item, sceneItemEnabled=True)
        if have is None:
            await self.obs.call("SetSceneItemLocked", sceneUuid=scene, sceneItemId=item, sceneItemLocked=True)
        return True

    @staticmethod
    async def _camera_place(cam: dict, size, still) -> dict:
        c = cam["sceneItemTransform"]
        t = {k: c[k] for k in PLACE if k in c}
        if c.get("boundsType") != "OBS_BOUNDS_NONE":
            t["boundsWidth"], t["boundsHeight"] = c["boundsWidth"], c["boundsHeight"]
        for k, src, n in (("scaleX", "sourceWidth", 0), ("scaleY", "sourceHeight", 1)):
            if c.get(src) and size[n]:          # the still is as big as the camera's picture was then
                t[k] = c[k] * c[src] / size[n]
                for cut in (("cropLeft", "cropRight"), ("cropTop", "cropBottom"))[n]:
                    if cut in c:
                        t[cut] = round(c[cut] * size[n] / c[src])
        return t

    # -- up and down --
    async def _set(self, scene: str, level: float, wait: bool = True) -> None:
        self.level[scene] = level
        do = self.obs.call if wait else self.obs.tell
        await do("SetSourceFilterSettings", sourceUuid=self.of[scene][0], filterName=FILTER,
                 filterSettings={"opacity": round(level, 3)})

    async def up(self, scene: str) -> None:
        """At once."""
        t = self._fades.pop(scene, None)
        if t is not None:
            t.cancel()
        if scene in self.of and self.level.get(scene) != 1.0:
            await self._set(scene, 1.0)

    def off(self, scene: str) -> bool:
        """Nothing of it is to be seen any more."""
        fade = self._fades.get(scene)
        return self.level.get(scene) == 0.0 and (fade is None or fade.done())

    def down(self, scene: str, fade_s: float = FADE_S) -> None:
        """A short fade to the live picture."""
        if scene in self.of and self.level.get(scene) != 0.0 and (scene not in self._fades or self._fades[scene].done()):
            self._fades[scene] = asyncio.get_running_loop().create_task(self._fade(scene, fade_s))

    async def _fade(self, scene: str, fade_s: float) -> None:
        t0, start = time.monotonic(), self.level.get(scene, 1.0)
        while (k := (time.monotonic() - t0) / fade_s) < 1.0:
            await self._set(scene, start * (1.0 - k * k * (3 - 2 * k)), wait=False)
            await asyncio.sleep(1 / 60)
        await self._set(scene, 0.0)

    async def all_down(self) -> None:
        for s in list(self.of):
            t = self._fades.pop(s, None)
            if t is not None:
                t.cancel()
            try:
                await self._set(s, 0.0)
            except ObsError:
                pass


def uncover_all() -> int:
    """For when the program ended without taking its covers off: every cover in the open collection becomes see-through."""
    import json

    import simpleobsws

    from app_base.cli import ROOT

    async def go():
        pw = ""
        for f in ("stagehand.json", "stagehand-sim.json"):
            try:
                pw = pw or json.loads((ROOT / f).read_text())["app"].get("password") or ""
            except (OSError, ValueError, KeyError):
                pass
        ws = simpleobsws.WebSocketClient(url="ws://127.0.0.1:4455", password=pw)
        await asyncio.wait_for(ws.connect(), 3)
        if not await ws.wait_until_identified(3):
            return 1
        inputs = (await ws.call(simpleobsws.Request("GetInputList"))).responseData["inputs"]
        for i in inputs:
            if i["inputName"].startswith(PREFIX):
                for name in (FILTER, OLD_FILTER):       # OBS refuses the one that is not there
                    await ws.call(simpleobsws.Request("SetSourceFilterSettings", {
                        "sourceUuid": i["inputUuid"], "filterName": name, "filterSettings": {"opacity": 0.0}}))
        await ws.disconnect()
        return 0
    try:
        return asyncio.run(go())
    except (OSError, asyncio.TimeoutError):
        return 1
