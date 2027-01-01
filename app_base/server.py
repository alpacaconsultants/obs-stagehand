"""An app's page and its API: a thin view of the rig (rig.py). `build(rig, web, extra)`: web = the app's own folder of
page files (index.html, ...; the style, the font and the controller code come from smart_tracker/web), extra(app) adds its routes.

GET /state (rig.state(), plus the app's under "app"), /video/A.mjpg, /qr/A.svg, /devices; POST /stick {head, x | key},
/stop, /select, /scan, /head, /forget, /swap, /nudge, /range (not joined), /camera."""
from __future__ import annotations

import asyncio
import io
import socket
import threading
import time
from pathlib import Path
from typing import Callable

import cv2
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from .rig import Rig

BASE = Path(__file__).resolve().parent / "web"
TRACKER = Path(__file__).resolve().parent.parent / "smart_tracker" / "web"      # its look, fonts and controller code
FROM_TRACKER = ("style.css", "pad.js", "fonts/Inter-var.woff2")
NO_CACHE = {"Cache-Control": "no-store"}
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".woff2": "font/woff2"}


def build(rig: Rig, web: Path | None = None, extra: Callable[[FastAPI], None] | None = None,
          app_state: Callable[[], dict] = dict) -> FastAPI:
    app = FastAPI()

    def role(d: dict) -> str:
        if d.get("head") not in rig.sides:
            raise HTTPException(400, f"head must be one of {', '.join(rig.roles)}")
        return d["head"]

    @app.middleware("http")
    async def own_page_only(q: Request, go):
        """Only this app's own page (or a program) may command it, not some other web page open in the browser."""
        origin = q.headers.get("origin")
        if q.method == "POST" and origin and origin.split("//")[-1] != q.headers.get("host"):
            return Response("refused: another web page", status_code=403)
        return await go(q)

    @app.get("/state")
    def state():
        return {**rig.state(), "app": app_state()}

    @app.post("/stop")
    def stop():
        return rig.stop("Stop was pressed")

    # the stick posts come 20 times a second and must stay in order: handled one after the other on one thread
    sticks = threading.Lock()

    @app.post("/stick")
    def stick(d: dict, q: Request):
        with sticks:
            n = {k: float(d.get(k) or 0.0) for k in ("x", "key", "y", "key_y", "zoom")}
            return rig.drive(role(d), **n, who=q.client.host if q.client else "")

    @app.post("/select")
    def select(d: dict):
        return rig.select(role(d))

    @app.post("/scan")
    def scan():
        return rig.scan()

    @app.post("/head")
    def head(d: dict):
        return rig.use_head(role(d), str(d.get("mac") or ""))

    @app.post("/forget")
    def forget(d: dict):
        return rig.forget_head(role(d))

    @app.post("/swap")
    def swap():
        return rig.swap() if len(rig.roles) == 2 else {"ok": False, "msg": "there is one head"}

    @app.post("/nudge")
    def nudge(d: dict):
        return rig.nudge(role(d))

    if not rig.joined:
        @app.post("/range")
        def set_range(d: dict):
            return rig.set_range(role(d), str(d.get("set")))
    else:
        @app.get("/zooms")
        def zooms():
            return {"zooms": rig.zooms()}

        @app.post("/zoom")
        def zoom(d: dict):
            return rig.use_zoom(d.get("key"))

    @app.post("/camera")
    def camera(d: dict):
        return rig.use_camera(role(d), d.get("camera"))

    @app.get("/devices")
    def devices():
        return {"devices": rig.devices(), "can_capture": rig.sim is not None or rig.can_capture()}

    @app.get("/qr/{r}.svg")
    def qr(r: str):
        import segno
        url = getattr(rig.sides[r].cam, "phone_url", None) if r in rig.sides else None
        if not url:
            return Response(status_code=404)
        buf = io.BytesIO()
        segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2)
        return Response(buf.getvalue(), media_type="image/svg+xml", headers=NO_CACHE)

    @app.get("/video/{r}.mjpg")
    async def video(r: str):
        if r not in rig.sides:
            return Response(status_code=404)

        async def gen():
            last, sent = None, 0.0
            yield b"--f\r\n"          # the boundary after each picture at once: the browser shows it only then
            while True:
                cam = rig.sides[r].cam
                frame, _, seq = cam.latest() if cam is not None else (None, 0.0, 0)
                if frame is not None and ((id(cam), seq) != last or time.time() - sent > 1.0):     # a still picture: again
                    last, sent = (id(cam), seq), time.time()
                    j = (await asyncio.to_thread(cv2.imencode, ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82]))[1].tobytes()
                    yield b"Content-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(j) + j + b"\r\n--f\r\n"
                await asyncio.sleep(0.01)
        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=f", headers=NO_CACHE)

    if extra:
        extra(app)

    @app.get("/favicon.ico")
    def icon():
        return Response(status_code=204)

    @app.get("/{name:path}")
    def page(name: str):
        name = name or "index.html"
        for d in [web, BASE] + ([TRACKER] if name in FROM_TRACKER else []):
            f = (d / name).resolve() if d is not None else None
            if f is not None and f.is_file() and f.is_relative_to(d.resolve()) and f.suffix in TYPES:
                return FileResponse(f, media_type=TYPES[f.suffix], headers=NO_CACHE)
        return Response(status_code=404)

    return app


def port_free(port: int, host: str = "127.0.0.1") -> bool:
    for h in {"127.0.0.1", host}:       # macOS lets one program have the port on one of them and another on the other
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((h, port))
            except OSError:
                return False
    return True


def serve(app: FastAPI, port: int, host: str = "127.0.0.1") -> uvicorn.Server:
    """On a thread of its own. -> the server (should_exit = True ends it)."""
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=1))
    threading.Thread(target=server.run, daemon=True, name="uvicorn").start()
    t = time.time()
    while not server.started:
        if time.time() - t > 10:
            raise OSError(f"the page could not start on port {port}")
        time.sleep(0.05)
    return server
