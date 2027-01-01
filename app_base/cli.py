"""The commands every app has: start [--sim] [--no-browser] [--port N], status, stop.

    cli.run(App(name="My App", command="./my-app", file="my-app", roles=["A"], port=8797, room_port=8798,
                web=Path(...), make=my_app))

make(rig) -> (state() for the page, extra(fastapi app) for its routes, close()); None = the plain example."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from smart_tracker.safezone import SafeHead

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class App:
    name: str
    command: str
    file: str                   # its saved file: <file>.json in the main folder (<file>-sim.json with the simulated room)
    roles: list[str]
    port: int
    room_port: int
    web: Path | None = None
    make: Callable | None = None
    head_settings: dict = field(default_factory=dict)
    joined: bool = False        # one role, whose head is two HeadONEs joined as pan and tilt, with a zoom (rig.py)
    safe: type = SafeHead       # what keeps the range (rig.py)
    room: str = "app_base.simroom"      # --sim: the module that is the simulated room ...
    host: str = "127.0.0.1"     # "0.0.0.0": the page opens on other devices on the network too
    link: Callable | None = None        # ... and the app's end of it, link(url); None = simlink.Room


def _get(port: int, path: str, post: bool = False) -> dict | None:
    import httpx
    try:
        r = httpx.request("POST" if post else "GET", f"http://127.0.0.1:{port}{path}", timeout=5.0)
        return r.json()
    except (httpx.HTTPError, ValueError):
        return None


def _status(app: App, port: int, as_json: bool) -> int:
    s = _get(port, "/state")
    if s is None or s.get("name") != app.file:
        print(f"{app.name} is not running: start it with {app.command} start", file=sys.stderr)
        return 3
    if as_json:
        print(json.dumps(s))
        return 0
    print(f"{app.name}: http://127.0.0.1:{port}" + (f"  (simulated room: {s['room']})" if s["sim"] else ""))
    for r, d in s["sides"].items():
        h, c = d["head"], d["camera"]
        print(f"  {r}: head {h['unit'] or 'not chosen'}" + (f", {'connected' if h['state'] == 'on' else h['state']}" if h["unit"] else "")
              + (f", at {h['pan']}" if h["pan"] is not None else "") + (f" / {h['tilt']}" if h.get("tilt") is not None else "") + (f" ({h['msg']})" if h["msg"] else "")
              + f"; camera {'none' if c is None else c['kind'] + (', picture live' if c['live'] else ', no picture: ' + c['why'])}")
    for k in ("line",):
        if s["app"].get(k):
            print("  " + s["app"][k])
    return 0


def _stop(app: App, port: int) -> int:
    s = _get(port, "/state")
    if s is None or s.get("name") != app.file or _get(port, "/stop", post=True) is None:
        print(f"{app.name} is not running: start it with {app.command} start", file=sys.stderr)
        return 3
    print("stopped")
    return 0


def _start(app: App, a) -> int:
    from .rig import Rig
    from .server import build, port_free, serve
    url = f"http://127.0.0.1:{a.port}"
    s = _get(a.port, "/state")
    if s is not None and s.get("name") == app.file:
        if bool(s["sim"]) != a.sim:
            print(f"{app.name} is already running {'with the simulated room' if s['sim'] else 'with real heads'} at {url}: "
                  "end it first (Ctrl-C in its window)", file=sys.stderr)
            return 1
        print(f"{app.name} is already running: {url}")
        return 0
    if not port_free(a.port, app.host):
        print(f"Port {a.port} is in use by another program: use --port N", file=sys.stderr)
        return 1
    room = sim = None
    if a.sim:
        from .simlink import Room
        if not port_free(a.room_port):
            print(f"Port {a.room_port} (the simulated room) is in use: use --room-port N", file=sys.stderr)
            return 1
        room = subprocess.Popen([sys.executable, "-m", a.room, *(["--joined"] if app.joined else ["--heads", str(len(app.roles))]),
                                 "--port", str(a.room_port)], cwd=ROOT, start_new_session=True,
                                env={**os.environ, "ROOM_OF": str(os.getpid())})   # Ctrl-C ends it after us
        sim = (app.link or Room)(f"http://127.0.0.1:{a.room_port}")
        t = time.time()
        while _get(a.room_port, "/state") is None:
            if room.poll() is not None or time.time() - t > 20:
                room.kill()
                print("The simulated room did not start.", file=sys.stderr)
                return 1
            time.sleep(0.1)
    import cv2
    cv2.setNumThreads(1)
    end = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: end.set())
    rig = server = None
    close = None
    try:
        rig = Rig(app.roles, ROOT / f"{app.file}{'-sim' if a.sim else ''}.json", sim=sim, name=app.file,
                  log_dir=ROOT / "logs", head_settings=app.head_settings, joined=app.joined, safe=app.safe)
        rig.port = a.port       # the app's own pages are at this address
        state, extra, close = app.make(rig) if app.make else (dict, None, None)
        server = serve(build(rig, app.web, extra, state), a.port, app.host)
        rig.scan()
        print(f"{app.name}: {url}" + (f"\nThe simulated room from above: {sim.url}" if sim else "") + "\nCtrl-C ends it.", flush=True)
        if not a.no_browser:
            webbrowser.open(url)
        while not end.wait(0.5):
            if room is not None and room.poll() is not None:
                print("The simulated room ended.", file=sys.stderr)
                break
    finally:
        if rig is not None:
            rig.stop("the program ends")
        if close is not None:
            close()
        if rig is not None:
            rig.close()
        if server is not None:
            server.should_exit = True
            time.sleep(0.3)
        if room is not None and room.poll() is None:
            room.terminate()
            try:
                room.wait(5)
            except subprocess.TimeoutExpired:
                room.kill()
    return 0


def run(app: App, argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog=app.command, description=f"{app.name}.")
    sub = ap.add_subparsers(dest="do")
    st = sub.add_parser("start", help="start it and open its page")
    st.add_argument("--sim", action="store_true", help="with a simulated room instead of real heads and cameras")
    st.add_argument("--no-browser", action="store_true", help="do not open the page")
    st.add_argument("--room", default=app.room, metavar="MODULE", help="--sim: another simulated room (a Python module)")
    st.add_argument("--room-port", type=int, default=app.room_port, help="--sim: the simulated room's page")
    s2 = sub.add_parser("status", help="what is connected and what it is doing")
    s2.add_argument("--json", action="store_true")
    s3 = sub.add_parser("stop", help="stop the heads (the program goes on; Ctrl-C ends it)")
    for p in (st, s2, s3):
        p.add_argument("--port", type=int, default=app.port)
    argv = sys.argv[1:] if argv is None else argv
    a = ap.parse_args(argv or ["start"])
    return _start(app, a) if a.do == "start" else _status(app, a.port, a.json) if a.do == "status" else _stop(app, a.port)
