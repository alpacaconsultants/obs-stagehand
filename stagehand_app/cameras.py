"""Putting the camera into a scene (the panel's Add button) or in another one's place, and which cameras are plugged into this Mac."""
from __future__ import annotations

import asyncio
import json
import math
import subprocess
import sys

from .covers import PLACE
from .obslink import ObsError, ObsLink

DEVICE_KIND = "macos-avcapture"         # OBS: "Video Capture Device"
NOT_THESE = ("OBS Virtual Camera",)
LONG_SIDE = 1920                        # a phone's picture is smaller than this: more pixels only cost
SIZE_S = 3.0                            # a capture device just made tells its size within this


def plugged_in() -> list[dict]:
    """HDMI capture cards and webcams: [{"id": as OBS keeps it, "name"}]. macOS lists them, OBS is not asked."""
    if sys.platform != "darwin":
        return []
    try:
        out = subprocess.run(["system_profiler", "SPCameraDataType", "-json"], capture_output=True, timeout=10).stdout
        found = json.loads(out).get("SPCameraDataType") or []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    return [{"id": c["spcamera_unique-id"], "name": c["_name"]} for c in found
            if c.get("spcamera_unique-id") and c.get("_name") and c["_name"] not in NOT_THESE]


async def holds(obs: ObsLink, scene: str, camera: str, group: bool = False, seen: set | None = None) -> bool:
    """Is the camera in this scene, also in a group or in a scene that is in it?"""
    seen = seen if seen is not None else set()
    if scene in seen:
        return False
    seen.add(scene)
    for i in (await obs.call("GetGroupSceneItemList" if group else "GetSceneItemList", sceneUuid=scene))["sceneItems"]:
        if i["sourceUuid"] == camera:
            return True
        if (i.get("isGroup") or i.get("sourceType") == "OBS_SOURCE_TYPE_SCENE") and await holds(
                obs, i["sourceUuid"], camera, bool(i.get("isGroup")), seen):
            return True
    return False


async def where(obs: ObsLink, scene: str, camera: str) -> tuple[bool, bool]:
    """-> (it is in this scene itself, it is in a group or a scene that is in it)"""
    items = (await obs.call("GetSceneItemList", sceneUuid=scene))["sceneItems"]
    inside = False
    for i in items:
        if i.get("isGroup") or i.get("sourceType") == "OBS_SOURCE_TYPE_SCENE":
            inside = inside or await holds(obs, i["sourceUuid"], camera, bool(i.get("isGroup")), {scene})
    return any(i["sourceUuid"] == camera for i in items), inside


async def _solid(obs: ObsLink, uuid: str) -> bool:
    """Nothing can be seen through this source (a frame or a logo has holes)."""
    import base64

    import cv2
    import numpy as np
    try:
        p = (await obs.call("GetSourceScreenshot", sourceUuid=uuid, imageFormat="png", imageWidth=64))["imageData"]
    except ObsError:                    # it has no picture
        return False
    a = cv2.imdecode(np.frombuffer(base64.b64decode(p.split(",", 1)[1]), np.uint8), cv2.IMREAD_UNCHANGED)
    return a is not None and (a.ndim < 3 or a.shape[2] < 4 or int(a[..., 3].min()) > 250)


async def _place(obs: ObsLink, items: list[dict], w: int, h: int) -> int:
    """At the bottom, so titles and logos stay on top; but above what fills the picture and would hide it (a background)."""
    at = 0
    for i in items:
        t = i["sceneItemTransform"]
        x, y, ww, hh = (float(t.get(k) or 0.0) for k in ("positionX", "positionY", "width", "height"))
        if i["sceneItemEnabled"] and t.get("alignment", 5) == 5 and not t.get("rotation") and x <= 1 and y <= 1 \
                and x + ww >= w - 1 and y + hh >= h - 1 and await _solid(obs, i["sourceUuid"]):
            at = i["sceneItemIndex"] + 1
    return at


async def _item(obs: ObsLink, scene: str, camera: str | None, name: str, kind: str, settings: dict, w: int, h: int) -> tuple[int, str, bool]:
    """The source is in the scene, not yet to be seen. camera: the one there is; None = it is made, of this kind.
    -> (its item, its uuid, was it there)"""
    if camera is not None:
        try:
            return (await obs.call("CreateSceneItem", sceneUuid=scene, sourceUuid=camera, sceneItemEnabled=False))["sceneItemId"], camera, True
        except ObsError:                # removed by another program: OBS lists it until its scenes were on air again
            pass
    if kind == "browser_source":
        k = min(1.0, LONG_SIDE / max(w, h))
        settings = {**settings, "width": round(w * k), "height": round(h * k)}
    for n in range(1, 10):
        try:
            new = await obs.call("CreateInput", sceneUuid=scene, inputName=name + (f" ({n})" if n > 1 else ""), inputKind=kind,
                                 inputSettings=settings, sceneItemEnabled=False)
            return new["sceneItemId"], new["inputUuid"], False
        except ObsError as e:
            if "already exists" not in str(e) or n == 9:
                raise
    raise AssertionError


async def _size(obs: ObsLink, scene: str, item: int) -> tuple[float, float]:
    t = (await obs.call("GetSceneItemTransform", sceneUuid=scene, sceneItemId=item)).get("sceneItemTransform") or {}
    return t.get("sourceWidth") or 0, t.get("sourceHeight") or 0


async def add(obs: ObsLink, scene: str, camera: str | None, name: str, kind: str, settings: dict) -> str:
    """The source goes into the scene and fills the picture. -> its uuid"""
    v = await obs.call("GetVideoSettings")
    w, h = v["baseWidth"], v["baseHeight"]
    items = (await obs.call("GetSceneItemList", sceneUuid=scene))["sceneItems"]
    at = await _place(obs, items, w, h)
    item, camera, was = await _item(obs, scene, camera, name, kind, settings, w, h)
    cw, ch = await _size(obs, scene, item) if was else (0, 0)
    turned = cw and ch and (cw > ch) != (w > h)         # an upright picture on a wide canvas: all of it, not a strip
    await obs.call("SetSceneItemTransform", sceneUuid=scene, sceneItemId=item, sceneItemTransform={
        "positionX": 0, "positionY": 0, "alignment": 5, "rotation": 0, "boundsType": "OBS_BOUNDS_SCALE_INNER" if turned else "OBS_BOUNDS_SCALE_OUTER",
        "boundsAlignment": 0, "boundsWidth": w, "boundsHeight": h})
    await obs.call("SetSceneItemIndex", sceneUuid=scene, sceneItemId=item, sceneItemIndex=at)
    await obs.call("SetSceneItemEnabled", sceneUuid=scene, sceneItemId=item, sceneItemEnabled=True)
    return camera


def same_place(old: dict, was: tuple[float, float], new: tuple[float, float]) -> dict:
    """The transform that puts a picture of size `new` where one of size `was` is: the same area, filled; the same part cut off."""
    t = {k: old[k] for k in PLACE if k in old}
    crop = {k: old.get(k) or 0 for k in ("cropLeft", "cropRight", "cropTop", "cropBottom")}
    for k, n in (("cropLeft", 0), ("cropRight", 0), ("cropTop", 1), ("cropBottom", 1)):
        if was[n] and new[n]:
            t[k] = round(crop[k] * new[n] / was[n])
    sx, sy = old.get("scaleX", 1.0), old.get("scaleY", 1.0)
    t["scaleX"], t["scaleY"] = math.copysign(1.0, sx), math.copysign(1.0, sy)       # mirrored stays mirrored; the size is in the bounds
    if old.get("boundsType", "OBS_BOUNDS_NONE") != "OBS_BOUNDS_NONE":
        return {**t, "boundsWidth": old["boundsWidth"], "boundsHeight": old["boundsHeight"]}
    w, h = (was[0] - crop["cropLeft"] - crop["cropRight"]) * sx, (was[1] - crop["cropTop"] - crop["cropBottom"]) * sy
    align, a = old.get("alignment", 5), math.radians(old.get("rotation") or 0.0)
    # without bounds a mirrored picture lies on the other side of its position
    dx = (w - abs(w)) * (0.5 if align & 1 else -0.5 if align & 2 else 0.0)
    dy = (h - abs(h)) * (0.5 if align & 4 else -0.5 if align & 8 else 0.0)
    return {**t, "positionX": (old.get("positionX") or 0.0) + dx * math.cos(a) - dy * math.sin(a),
            "positionY": (old.get("positionY") or 0.0) + dx * math.sin(a) + dy * math.cos(a),
            "boundsType": "OBS_BOUNDS_SCALE_OUTER", "boundsAlignment": 0, "boundsWidth": max(1.0, abs(w)), "boundsHeight": max(1.0, abs(h)),
            "cropToBounds": True}


async def replace(obs: ObsLink, scene: str, old: str, size: tuple[float, float], camera: str | None, name: str, kind: str, settings: dict) -> str:
    """The source takes the place of `old` in this scene, each time that is in it; then `old` goes. Refused by OBS: the scene is as
    it was, and ObsError. size: old's, for when it has no picture now. -> the uuid"""
    v = await obs.call("GetVideoSettings")
    olds = [i for i in (await obs.call("GetSceneItemList", sceneUuid=scene))["sceneItems"] if i["sourceUuid"] == old]
    if not olds:
        raise ObsError("the camera is not in this scene any more")
    new: list[tuple[int, int]] = []         # (the old item, the one in its place)
    try:
        for n, i in enumerate(olds):
            item, camera, _ = await _item(obs, scene, camera, name, kind, settings, v["baseWidth"], v["baseHeight"])
            new.append((i["sceneItemId"], item))
            t, now = i["sceneItemTransform"], await _size(obs, scene, item)
            end = asyncio.get_running_loop().time() + SIZE_S
            while not now[0] and any(t.get(k) for k in ("cropLeft", "cropRight", "cropTop", "cropBottom")) and asyncio.get_running_loop().time() < end:
                await asyncio.sleep(0.1)        # just made: its size comes with its first picture
                now = await _size(obs, scene, item)
            was = (t["sourceWidth"], t["sourceHeight"]) if t.get("sourceWidth") and t.get("sourceHeight") else size
            await obs.call("SetSceneItemTransform", sceneUuid=scene, sceneItemId=item, sceneItemTransform=same_place(t, was, now))
            await obs.call("SetSceneItemIndex", sceneUuid=scene, sceneItemId=item, sceneItemIndex=i["sceneItemIndex"] + n)
            await obs.call("SetSceneItemEnabled", sceneUuid=scene, sceneItemId=item, sceneItemEnabled=i["sceneItemEnabled"])
            if i.get("sceneItemLocked"):
                await obs.call("SetSceneItemLocked", sceneUuid=scene, sceneItemId=item, sceneItemLocked=True)
        while new:
            await obs.call("RemoveSceneItem", sceneUuid=scene, sceneItemId=new[0][0])
            new.pop(0)
    except ObsError:
        for _, item in new:
            try:
                await obs.call("RemoveSceneItem", sceneUuid=scene, sceneItemId=item)
            except ObsError:
                pass
        raise
    return camera
