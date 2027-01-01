"""The simulated room as its own program: HeadONEs (simhead.py) with a camera on each, in the room of room.py. An app
connects to it over HTTP (simlink.py) and reads the cameras as ordinary video streams. Its page shows the room from
above; there a head can be turned "by hand", switched off, or made to stop reporting.

    .stagehand-env/bin/python -m app_base.simroom [--heads 2] [--port 8794]
    .stagehand-env/bin/python -m app_base.simroom --joined        one pan and tilt head (two HeadONEs joined), a camera with a zoom

Another room is another program that answers the same addresses: build(World(...)) here, with its own picture on top."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import threading
import time
from pathlib import Path

import cv2
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from .room import Room2D, make_room, wrapd
from .simhead import SimError, SimHead, SimSDK
from .simlens import SimLens, fov_deg, routes as zoom_routes

WEB = Path(__file__).resolve().parent / "web"
FPS, SIZE = 25.0, (640, 360)
HAND_DPS, HAND_GAIN = 40.0, 5.0      # how a hand turns a head to where it is dragged
HAND_GONE_S = 1.0                    # the page's last word about a hand is this old: let go


class World:
    def __init__(self, n: int = 2, seed: int = 1, joined: bool = False):
        """joined: head A stands on a second HeadONE for tilt, and its camera has a zoom (simlens.py)."""
        n = 1 if joined else n
        self.room = Room2D(make_room("wall", sep=2.0))
        mid = self.room.painting_readings()
        mid = mid[len(mid) // 2]
        self.heads = {}
        for i, r in enumerate("AB"[:n]):
            start = mid[1 + i] + (8.0 if i == 0 else -8.0)
            self.heads[r] = SimHead(r, f"51:3D:00:00:00:0{i + 1}", pan=start, seed=seed + i)
        self.tilt = SimHead("tilt", "51:3D:00:00:00:0A", pan=0.0, seed=seed + 7, sdk_sign=1) if joined else None
        self.lens = SimLens() if joined else None
        self.sdk = SimSDK(list(self.heads.values()) + ([self.tilt] if joined else []))
        self.to: dict[str, tuple[float, float]] = {}       # role -> (world angle the hand turns it to, said at)
        threading.Thread(target=self._hands, daemon=True, name="hands").start()

    def by_mac(self, mac: str) -> tuple[str, SimHead]:
        return next((r, h) for r, h in self.heads.items() if h.mac == mac)

    def _hands(self) -> None:
        while True:
            time.sleep(0.02)
            for r, (ang, t) in list(self.to.items()):
                h = self.heads[r]
                if time.time() - t > HAND_GONE_S:
                    self.to.pop(r, None)
                    h.hand(0.0)
                    continue
                err = wrapd(ang - self.room.world(r, h.pan()))         # + = to the camera's left
                h.hand(-max(-HAND_DPS, min(HAND_DPS, HAND_GAIN * err)), 0.1)

    def picture(self, role: str) -> bytes:
        pan = self.heads[role].pan()
        img = self.room.render(role, pan, *SIZE) if self.tilt is None else \
            self.room.render_ptz(role, pan, self.tilt.pan(), fov_deg(self.lens.x()), *SIZE)
        return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()

    def state(self) -> dict:
        heads = {}
        for i, (r, h) in enumerate(self.heads.items(), 1):
            pan = h.pan()
            hit = self.room.hit(r, pan)
            heads[r] = {"n": i, "at": [float(x) for x in self.room.P[r]], "angle": round(wrapd(float(self.room.world(r, pan))), 2),
                        "hit": None if hit is None else [float(x) for x in hit], "hand": h.handed() or r in self.to,
                        "on": h.on, "silent": h.silent, "connected": h.device is not None, "motor": abs(h.motor_dps()) > 0.05}
        return {"heads": heads, "walls": [[float(x) for x in p] for p in self.room.V],
                "paintings": [{"x": float(p["x"]), "y": float(p["y"]), "color": [int(c) for c in p["color"]]}
                              for p in self.room.paintings]}


def _with_its_program() -> None:
    """The room ends with the program that started it, also when that one was killed."""
    while os.getppid() == int(os.environ["ROOM_OF"]):
        time.sleep(1.0)
    os._exit(0)


def build(w: World) -> FastAPI:
    if os.environ.get("ROOM_OF"):
        threading.Thread(target=_with_its_program, daemon=True).start()
    app = FastAPI()

    @app.exception_handler(SimError)
    async def sim_error(_, e: SimError):
        return JSONResponse({"error": e.reason, "message": e.message})

    @app.get("/")
    def index():
        return FileResponse(WEB / "simroom.html", headers={"Cache-Control": "no-store"})

    @app.get("/state")
    def state():
        return w.state()

    @app.post("/hand")
    async def hand(q: Request):
        d = await q.json()
        h = w.heads[d["head"]]
        if "to" in d and d["to"] is not None:
            w.to[d["head"]] = (float(d["to"]), time.time())
        else:
            w.to.pop(d["head"], None)
            dps = max(-60.0, min(60.0, float(d.get("dps") or 0.0)))
            h.hand(dps, float(d.get("s") or 0.3) if dps else None)
        return {"ok": True}

    @app.post("/power")
    async def power(q: Request):
        d = await q.json()
        h = w.heads[d["head"]]
        if "on" in d:
            h.power(bool(d["on"]))
        if "silent" in d:
            h.silent = bool(d["silent"])
        return {"ok": True}

    @app.get("/video/{mac}.mjpg")
    async def video(mac: str):
        role, _ = w.by_mac(mac)

        async def gen():
            while True:
                t = time.time()
                j = await asyncio.to_thread(w.picture, role)
                yield b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(j) + j + b"\r\n"
                await asyncio.sleep(max(0.001, 1 / FPS - (time.time() - t)))
        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=f")

    if w.tilt is not None:
        zoom_routes(app, w.lens)

        @app.get("/camera")
        def camera_page():
            """The camera's picture alone, as a page: what goes into OBS as a browser source."""
            mac = next(iter(w.heads.values())).mac
            return Response(f'<!doctype html><title>Camera</title><style>body{{margin:0;background:#000}}img{{width:100vw;height:100vh;'
                            f'object-fit:cover;display:block}}</style><img src="/video/{mac}.mjpg">', media_type="text/html")

    # -- the heads' radio, for simlink.py --
    @app.post("/sdk/discover")
    def discover():
        return {"units": [{"name": u.name, "mac": u.mac, "signal": u.signal} for u in w.sdk.discover()]}

    def status(d) -> dict:
        s = d.status
        return {"pan": s.pose.pan_deg, "tilt": s.pose.tilt_deg, "modules": s.modules_responding, "moving": s.is_moving,
                "battery": s.battery_percent}

    def device(mac: str):
        d = w.by_mac(mac)[1].device
        if d is None:
            raise SimError("not_connected", f"{mac} is not connected")
        return d

    @app.post("/sdk/{mac}/connect")
    def connect(mac: str, body: dict):
        d = w.sdk.connect(mac=mac, with_modules=body.get("with") or None)
        return {"name": d.info.name, "mac": d.info.mac, "status": status(d)}

    @app.post("/sdk/{mac}/{what}")
    def call(mac: str, what: str, body: dict):
        d = device(mac)
        if what == "joystick":
            d.move.joystick(pan=float(body.get("pan") or 0.0), tilt=float(body.get("tilt") or 0.0))
        elif what == "stop":
            d.move.stop()
        elif what == "poll":
            d.poll_position(every=body.get("every"))
        elif what == "disconnect":
            d.disconnect()
        return {"ok": True}

    @app.get("/sdk/{mac}/events")
    async def events(mac: str):
        d = device(mac)
        loop, q = asyncio.get_running_loop(), asyncio.Queue()
        d.status_updates.tap(lambda s: loop.call_soon_threadsafe(q.put_nowait, status(d)))
        d.connection_changes.tap(lambda c: loop.call_soon_threadsafe(q.put_nowait, None))

        async def gen():
            try:
                while d.is_connected:
                    try:
                        s = await asyncio.wait_for(q.get(), 1.0)
                    except TimeoutError:
                        yield b"\n"            # still here, nothing new
                        continue
                    if s is None:
                        return
                    yield json.dumps(s).encode() + b"\n"
            finally:
                if d.is_connected:             # the app is gone: its connection with it
                    d.disconnect()
        return StreamingResponse(gen(), media_type="application/x-ndjson")

    @app.get("/favicon.ico")
    def icon():
        return Response(status_code=204)

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="A simulated room with HeadONEs and cameras.")
    ap.add_argument("--heads", type=int, choices=(1, 2), default=2)
    ap.add_argument("--port", type=int, default=8794)
    ap.add_argument("--joined", action="store_true", help="one pan and tilt head with a zoom camera")
    a = ap.parse_args()
    cv2.setNumThreads(1)      # small pictures: threads only cost here
    print(f"simulated room: http://127.0.0.1:{a.port}", flush=True)
    uvicorn.run(build(World(a.heads, joined=a.joined)), host="127.0.0.1", port=a.port, log_level="warning", timeout_graceful_shutdown=1)


if __name__ == "__main__":
    main()
