"""./stagehand start --sim: the simulated room (app_base/simroom.py) with a head that keeps stored poses (simradio.py) in it. The
app talks to it with the real edelkrone SDK; only the radio is replaced, by HTTP: `Room` is the app's end.

    .stagehand-env/bin/python -m stagehand_app.simroom --joined [--port 8798]"""
from __future__ import annotations

import argparse
import asyncio
import json
import threading

import cv2
import httpx
import uvicorn
from edelkrone._events import EventStream
from edelkrone.transport import Channel, TransportError, TransportFailure
from fastapi.responses import StreamingResponse

from app_base import simlink, simroom

from . import simradio

CAMERA_ON = "51:3D:00:00:00:01"         # the pan unit


class World(simroom.World):
    def __init__(self):
        super().__init__(joined=True)
        self.heads["A"], self.tilt, self.radio = simradio.pair(macs=(CAMERA_ON, "51:3D:00:00:00:0A"), pan=self.heads["A"].pan())


def build(w: World):
    app = simroom.build(w)

    @app.get("/radio/ads")
    def ads():
        return w.radio.ads()

    @app.post("/radio/connect")
    def connect():
        if w.radio.link is not None or not w.radio.pan.on:
            return {"ok": False}
        simradio.Link(w.radio, None)
        return {"ok": True}

    @app.post("/radio/write")
    def write(d: dict):
        try:
            w.radio.link.write(Channel(d["channel"]), bytes.fromhex(d["packet"]))
        except (AttributeError, TransportError):
            return {"ok": False}
        return {"ok": True}

    @app.post("/radio/disconnect")
    def disconnect():
        if w.radio.link is not None:
            w.radio.link.disconnect()
        return {"ok": True}

    @app.get("/radio/notes")
    async def notes():
        link, loop, q = w.radio.link, asyncio.get_running_loop(), asyncio.Queue()
        for c in Channel:
            link.notifications(c).tap(lambda b, c=c: loop.call_soon_threadsafe(q.put_nowait, {"channel": c.value, "data": b.hex()}))

        async def gen():
            yield b"\n"
            try:
                while link.is_connected and w.radio.pan.on:
                    try:
                        yield json.dumps(await asyncio.wait_for(q.get(), 0.5)).encode() + b"\n"
                    except TimeoutError:
                        yield b"\n"            # still here
            finally:
                link.disconnect()              # the app is gone, or the unit was switched off
        return StreamingResponse(gen(), media_type="application/x-ndjson")
    return app


class Link:
    """The app's end of the one connection (the SDK's DeviceLink)."""

    def __init__(self, room: "Room", device):
        self.room, self.device, self.is_connected = room, device, True
        self.connection_changes, self._notes = EventStream("room.link"), {c: EventStream(f"room.{c.value}") for c in Channel}
        ready = threading.Event()
        threading.Thread(target=self._listen, args=(ready,), daemon=True, name="sim-link").start()
        ready.wait(3.0)

    def notifications(self, channel):
        return self._notes[channel]

    def request_low_latency(self) -> None:
        pass

    def write(self, channel, packet: bytes) -> None:
        if not self.is_connected or not self.room.radio_call("write", channel=channel.value, packet=bytes(packet).hex()):
            raise TransportError(TransportFailure.NOT_CONNECTED, "not connected")

    def disconnect(self) -> None:
        if self.is_connected:
            self.is_connected = False
            self.room.radio_call("disconnect")

    def _listen(self, ready: threading.Event) -> None:
        try:
            with httpx.stream("GET", f"{self.room.url}/radio/notes", timeout=httpx.Timeout(5.0)) as r:
                for line in r.iter_lines():
                    ready.set()
                    if not self.is_connected:
                        return
                    if line.strip():
                        d = json.loads(line)
                        self._notes[Channel(d["channel"])].add(bytes.fromhex(d["data"]))
        except (httpx.HTTPError, ValueError):
            pass
        if self.is_connected:
            self.is_connected = False
            self.connection_changes.add(False)


class Room(simlink.Room):
    def __init__(self, url: str):
        super().__init__(url)
        self.stream, self.page = self.camera(CAMERA_ON), self.url + "/camera"       # the camera's MJPEG; the same as a page
        self._sdk = simradio.SDK(simradio.Radio(self._ads, self._link))
        self.discover, self.connect = self._sdk.discover, self._sdk.connect

    def _ads(self) -> list[dict]:
        try:
            return self._http.get(self.url + "/radio/ads").json()
        except (httpx.HTTPError, ValueError):
            return []

    def _link(self, device) -> Link:
        if not self.radio_call("connect"):
            raise TransportError(TransportFailure.CONNECTION_FAILED, "it does not answer")
        return Link(self, device)

    def radio_call(self, what: str, **body) -> bool:
        try:
            return self._http.post(f"{self.url}/radio/{what}", json=body).json()["ok"]
        except (httpx.HTTPError, ValueError):
            return False


def main() -> None:
    ap = argparse.ArgumentParser(description="The simulated room of Stagehand.")
    ap.add_argument("--port", type=int, default=8798)
    ap.add_argument("--joined", action="store_true", help="always so here")
    a = ap.parse_args()
    cv2.setNumThreads(1)
    print(f"simulated room: http://127.0.0.1:{a.port}", flush=True)
    uvicorn.run(build(World()), host="127.0.0.1", port=a.port, log_level="warning", timeout_graceful_shutdown=1)


if __name__ == "__main__":
    main()
