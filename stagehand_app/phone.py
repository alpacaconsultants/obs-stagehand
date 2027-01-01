"""A phone as the camera: it opens a web page (Headcam), and its picture goes over the Wi-Fi
straight into OBS. Only the handshake goes through Headcam's relay, and this program does it.

One page of ours holds the link to the phone (web/phone.html), and tells this program over a websocket what the phone says:

- in OBS, the Browser source "Phone": it shows the picture. It is there once somebody pressed Add.
- before that, the panel: a hidden frame in it, without a picture. So a phone that is scanned first is connected at once.

The page in OBS always goes first: when it turns up the panel lets go, and the phone links again by itself (a second or two)."""
from __future__ import annotations

import asyncio
import io
import json
import math
import re
import secrets
import threading
import time
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

from smart_tracker.zoom import PluginInfo

RELAY = "https://headcam.alpacaconsultants.com"
KEY = "phone_in_obs"            # its zoom, as the rig names it
OCTAVES_PER_S = 2.0
OFFER_S = 16.0                  # the phone waits 15 s for its answer, then asks anew
SILENT_S = 2.5                  # it says something 5 times a second: quiet for this long, it is gone
LINK_S = 12.0                   # a link that has not come about after this will not
SCAN_S = 6.0                    # the panel says every 2 s that it shows the code
AGAIN_S = 8.0                   # a phone just lost is usually back within this (the panel hands it to OBS)


class Page:
    """One of our pages, and what the phone said through it."""

    def __init__(self, ws: WebSocket, obs: bool):
        self.ws, self.obs = ws, obs
        self.sid, self.sid_t = "", 0.0          # the phone's attempt it was given
        self.heard = 0.0
        self.hidden = False                     # locked, or another app or tab is in front: the camera is off
        self.zoom: dict | None = None
        self.size: tuple[int, int] | None = None
        self.dark = False                       # connected, but its camera gives no picture (another page or app has it)


class Phone:
    def __init__(self, app: dict, save, say):
        """app: what is saved. The room stays the same, so a phone need not scan again."""
        self.app, self.save, self.say = app, save, say
        if not re.fullmatch(r"[0-9a-f]{32}", app.get("phone_room") or ""):
            app["phone_room"] = secrets.token_hex(16)
            save()
        self.wanted = False
        self.scan_t = 0.0                       # a panel shows the code, while another camera is still the one in use
        self.no_relay = False
        self.pages: list[Page] = []
        self.on_t = 0.0                         # when it was last there
        self.level: float | None = None         # its zoom then: it starts at 1x when its camera was off
        self.start_t = time.time()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._done: set[str] = set()
        self._was = ""
        self._end = threading.Event()
        threading.Thread(target=self._ask, daemon=True, name="phone").start()

    @property
    def url(self) -> str:
        return f"{RELAY}/?room={self.app['phone_room']}"

    # -- how it is --
    def holder(self) -> Page | None:
        pages = list(self.pages)
        return next((p for p in pages if p.obs), pages[0] if pages else None)

    def on(self) -> bool:
        p = self.holder()
        return p is not None and time.time() - p.heard < SILENT_S and not p.hidden

    def scanning(self) -> bool:
        return time.time() - self.scan_t < SCAN_S

    def in_obs(self) -> bool:
        return any(p.obs for p in list(self.pages))

    def state(self) -> dict:
        p, now = self.holder(), time.time()
        linking = p is not None and p.sid and now - p.sid_t < LINK_S and not p.heard
        s = "on" if self.on() else "gone" if p is not None and p.hidden else "link" if linking or now - self.on_t < AGAIN_S or (
            self.app.get("phone_seen") and now - self.start_t < AGAIN_S) else "gone" if self.on_t else "scan"
        z = p.zoom if p is not None and s == "on" else None
        return {"state": s, "no_relay": self.no_relay, "dark": s == "on" and p.dark, "zoom": None if z is None else bool(z.get("supported")),
                "no_wifi": s in ("scan", "gone") and p is not None and bool(p.sid) and not p.heard,
                "upright": s == "on" and p.size is not None and p.size[1] > p.size[0]}

    def forget(self) -> None:
        """Another code, and no phone was ever here."""
        self.app["phone_room"] = secrets.token_hex(16)
        self.app.pop("phone_seen", None)
        self.on_t = 0.0

    # -- the handshake: its offer from the relay, our page's answer back --
    def _ask(self) -> None:
        with httpx.Client(timeout=6.0) as http:
            while not self._end.wait(3.0 if self.on() else 0.6 if self.pages else 1.0):
                if self.on():
                    self.on_t = time.time()
                wanted = self.wanted or self.scanning()
                was, self._was = self._was, self.state()["state"] if wanted else ""
                if self._was != was and self._was in ("on", "gone"):
                    self.say("the phone is connected" if self._was == "on" else "the phone is gone")
                if not wanted:
                    continue
                try:
                    r = http.get(f"{RELAY}/api/rooms/{self.app['phone_room']}/offer", params={"from": "laptop"})
                    r.raise_for_status()
                    offer, self.no_relay = r.json().get("offer"), False
                except (httpx.HTTPError, ValueError):
                    self.no_relay = True
                    continue
                p = self.holder()
                # not while a phone is there: a second one would take the picture away
                if p is None or not offer or self.on() or offer["sid"] in self._done or offer["age_s"] > OFFER_S:
                    continue
                self._done.add(offer["sid"])
                p.sid, p.sid_t, p.heard, p.hidden, p.zoom, p.size, p.dark = offer["sid"], time.time(), 0.0, False, None, None, False
                self._tell(p, {"do": "answer", "sid": offer["sid"], "sdp": offer["sdp"]})

    def _tell(self, p: Page, d: dict) -> None:
        async def go():
            try:
                await p.ws.send_text(json.dumps(d))
            except Exception:  # noqa: BLE001 - the page is gone: its end of the websocket says so
                pass
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(go(), self._loop)

    async def _answer(self, sid: str, sdp: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=6.0) as http:
                (await http.post(f"{RELAY}/api/rooms/{self.app['phone_room']}/answer", json={"sid": sid, "sdp": sdp})).raise_for_status()
        except httpx.HTTPError as e:
            self.no_relay = True
            self.say(f"the phone's handshake failed: {type(e).__name__}")

    def _only_one(self) -> None:
        h = self.holder()
        for p in self.pages:
            if p is not h and p.sid:
                p.sid = ""
                self._tell(p, {"do": "leave"})

    async def _page(self, ws: WebSocket) -> None:
        origin, panel = ws.headers.get("origin"), ws.query_params.get("wait") is not None
        if (origin and origin.split("//")[-1] != ws.headers.get("host")) or not (panel or in_obs(ws)) or not on_mac(ws):
            await ws.close(1008)
            return
        await ws.accept()
        self._loop = asyncio.get_running_loop()
        p = Page(ws, not panel)
        self.pages.append(p)
        try:
            while True:
                d = json.loads(await ws.receive_text())
                if "hello" in d:
                    if d["sid"]:                        # this program was started again: the link is still there
                        p.sid, p.sid_t = d["sid"], time.time()
                        self._done.add(p.sid)
                    if p.obs and (d["sid"] or d.get("new")):    # a source just added goes before an older one: OBS can keep that a while
                        self.pages.remove(p)
                        self.pages.insert(0, p)
                    self._only_one()
                elif d.get("sid") != p.sid or not p.sid:
                    continue
                elif "sdp" in d:
                    await self._answer(d["sid"], d["sdp"])
                elif isinstance(d.get("phone"), dict):
                    self._heard(p, d["phone"])
        except (WebSocketDisconnect, ValueError, RuntimeError):
            pass
        finally:
            self.pages.remove(p)

    def _heard(self, p: Page, m: dict) -> None:
        p.heard = time.time()
        if m.get("t") == "hidden":
            p.hidden = True
        elif m.get("t") == "stats":
            p.hidden = bool(m.get("hidden"))
            p.dark = not m.get("fps") and p.heard - p.sid_t > 5.0
            if m.get("w") and m.get("h"):
                p.size = (m["w"], m["h"])
        elif m.get("t") == "zoom":
            new, p.zoom = p.zoom is None, m
            if m.get("supported") and m.get("z"):
                if new and self.level and abs(math.log(self.level / m["z"])) > 0.02:
                    self._tell(p, {"do": "zoom", "z": self.level})      # as it was before it was gone
                elif not new and not p.hidden:
                    self.level = m["z"]
        if not p.hidden:
            self.on_t = p.heard
            if not self.app.get("phone_seen"):
                self.app["phone_seen"] = True
                self.save()

    # -- its zoom --
    def report(self) -> dict:
        p = self.holder()
        if not self.on() or p is None or not p.zoom:
            raise RuntimeError("the phone is not connected")
        return p.zoom

    def set_zoom(self, level: float) -> None:
        p = self.holder()
        if p is not None:
            self._tell(p, {"do": "zoom", "z": level})

    def zoom_plugin(self) -> PluginInfo:
        phone = self

        class Zoom:
            """A phone takes levels, not speeds: the stick becomes small steps."""
            name = "The phone's zoom"
            speeds = ((2.0, 0.5), (4.0, 1.0))

            def __init__(self):
                self.target, self.t = None, 0.0

            def rate(self, v: float) -> None:
                r, now = phone.report(), time.time()
                if not r.get("supported"):
                    return
                held = self.target is not None and now - self.t < 0.5
                dt = min(0.2, now - self.t) if held else 0.1
                level = (self.target if held else r["z"]) * 2 ** (OCTAVES_PER_S * v * dt)
                self.target, self.t = min(r["max"], max(r["min"], level)), now
                phone.set_zoom(self.target)

            def stop(self) -> None:
                self.target = None

            def status(self) -> dict:
                r = phone.report()
                if not r.get("supported"):          # always 1x
                    return {"x": 1.0, "min_x": 1.0, "max_x": 1.0}
                return {"x": r["z"] / r["min"], "min_x": 1.0, "max_x": r["max"] / r["min"]}
        return PluginInfo(KEY, Zoom.name, Path(__file__), Zoom)

    def routes(self, app: FastAPI) -> None:
        @app.websocket("/phone/link")
        async def link(ws: WebSocket):
            await self._page(ws)

        @app.get("/phone")
        def page(q: Request):
            if "wait" not in q.query_params and not in_obs(q) or not on_mac(q):
                return Response("This page is for OBS: the panel adds it there.", status_code=403)
            return FileResponse(Path(__file__).parent / "web" / "phone.html", media_type="text/html", headers={"Cache-Control": "no-store"})

        @app.post("/camera/scan")
        def scan():
            self.scan_t = time.time()
            return {"ok": True, "msg": ""}

        @app.get("/phone/qr.svg")
        def qr():
            return qr_svg(self.url)

    def close(self) -> None:
        self._end.set()


def qr_svg(url: str) -> Response:
    import segno
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=3, light="white")
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


def on_mac(q) -> bool:
    """Opened on this Mac itself: a panel on another device must not take the phone's link. Both ends have the same address then."""
    return q.client is not None and q.client.host == q.scope["server"][0]


def in_obs(q) -> bool:
    """An ordinary browser that opens the source's page would take the phone from OBS."""
    return "OBS/" in (q.headers.get("user-agent") or "")
