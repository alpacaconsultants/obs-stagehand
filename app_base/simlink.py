"""The connection to a simulated room running as its own program (simroom.py): it stands in for the `edelkrone` module,
so the real head driver runs on it unchanged. discover() / connect(mac=...) give the same objects the SDK does, as far
as the driver uses them. And `camera(mac)`: the address of the picture of the camera on that head."""
from __future__ import annotations

import json
import sys
import threading
from types import SimpleNamespace

import httpx

from .simhead import Feed, SimError

SIM_ZOOM = "Simulated zoom"     # what the panel calls it


def status_of(d: dict):
    tilt = d.get("tilt")
    return SimpleNamespace(pose=SimpleNamespace(pan_deg=d["pan"], tilt_deg=tilt),
                           layout=SimpleNamespace(name="PAN_ONLY" if tilt is None else "PAN_TILT"),
                           modules_responding=d.get("modules"), is_moving=d["moving"], battery_percent=d["battery"],
                           activity=SimpleNamespace(name="IDLE"))


class Device:
    def __init__(self, room: "Room", d: dict):
        self._room, self._mac = room, d["mac"]
        self.info = SimpleNamespace(name=d["name"], mac=d["mac"], firmware="sim", radio_firmware="sim", firmware_ok=True,
                                    layout=SimpleNamespace(name="PAN_ONLY"), axes=["pan"])
        self.status_updates, self.connection_changes = Feed(), Feed()
        self.is_connected, self._closing = True, False
        self.status = status_of(d["status"])
        self.info.layout = self.status.layout
        self.info.axes = ["pan"] if d["status"].get("tilt") is None else ["pan", "tilt"]
        self.move = SimpleNamespace(joystick=self._joystick, stop=self._stop)
        threading.Thread(target=self._listen, daemon=True, name="sim-link").start()

    def _call(self, what: str, **body):
        return self._room.call(f"/sdk/{self._mac}/{what}", body)

    def _joystick(self, *, pan: float = 0.0, tilt: float = 0.0) -> None:
        self._call("joystick", pan=pan, tilt=tilt)

    def _stop(self, *, settle: float = 2.0) -> None:
        if self.is_connected:
            self._call("stop")

    def poll_position(self, *, every: float | None = 0.25) -> None:
        self._call("poll", every=every)

    def disconnect(self) -> None:
        self._closing, self.is_connected = True, False
        try:
            self._call("disconnect")
        except SimError:
            pass

    def _listen(self) -> None:
        try:
            with httpx.stream("GET", f"{self._room.url}/sdk/{self._mac}/events", timeout=httpx.Timeout(5.0)) as r:
                for line in r.iter_lines():
                    if self._closing:
                        return
                    if line.strip():
                        self.status = status_of(json.loads(line))
                        self.status_updates.emit(self.status)
        except (httpx.HTTPError, ValueError):
            pass
        if not self._closing:
            self.is_connected = False
            self.connection_changes.emit(False)


class Room:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self._http = httpx.Client(timeout=5.0)

    def call(self, path: str, body: dict | None = None):
        try:
            r = self._http.post(self.url + path, json=body or {})
            d = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise SimError("no_radio", f"the simulated room does not answer ({type(e).__name__})") from e
        if d.get("error"):
            raise SimError(d["error"], d.get("message") or "")
        return d

    def discover(self, *, seconds: float = 8.0, transport=None):
        return [SimpleNamespace(name=u["name"], mac=u["mac"], signal=u["signal"], layout=SimpleNamespace(name="NONE"),
                                modules=[], recognised=True) for u in self.call("/sdk/discover")["units"]]

    def connect(self, name=None, mac=None, *, with_modules=None, timeout: float = 20.0, transport=None) -> Device:
        return Device(self, self.call(f"/sdk/{mac}/connect", {"with": list(with_modules or [])}))

    def zoom_plugin(self):
        """The Panasonic's own zoom plugin, on the room's lens instead of the relay. Its key stays the plugin's: it is in saved files."""
        from pathlib import Path

        from smart_tracker.zoom import load
        info = load(Path(__file__).resolve().parent.parent / "examples/zoom_plugins/panasonic_fz_esp32_bridge.py")
        sys.modules[info.cls.__module__].URL = self.url
        info.name = SIM_ZOOM
        return info

    def camera(self, mac: str) -> str:
        return f"{self.url}/video/{mac}.mjpg"
