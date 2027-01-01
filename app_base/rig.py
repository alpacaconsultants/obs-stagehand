"""The heads and cameras of an app, by role ("A", "B", ...): connecting, driving, the range, STOP, and what is saved.

Each role has one HeadONE on its own (pan only) and one camera. The way of every motion:
    controller / keys / page -> Stick (smart_tracker/stick.py: dead zone, top speed, stops when messages stop)
    -> `router` if the app has one and it takes it (an app that moves several heads together)
    -> SafeHead (smart_tracker/safezone.py: the range) -> the head driver.
A head that is lost is looked for again by itself; the radio is used for one search or connection at a time.

joined=True: the one role's head is two HeadONEs joined as one pan and tilt head, and its camera has a zoom (a zoom
plugin, smart_tracker/zoom.py: `zoom`). Its camera is the app's business: none is opened here. So are its limits: `zone_of` says which are
in force, and none are made or saved here."""
from __future__ import annotations

import json
import math
import os
import queue
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

from smart_tracker.head import HeadNotFound, Room
from smart_tracker.heads import find
from smart_tracker.safezone import SafeHead
from smart_tracker.stick import KEY_SPEED_DPS, Stick

RANGE_DEG = 90.0       # a new head may turn this far each way from where it stood
RETRY_S = 5.0          # a head that is gone is looked for again this often
NUDGE_DEG = 4.0        # "Move it a little"
STICK_DPS = 20.0       # full stick
LET_GO_S = 0.4         # no stick message for this long: it was let go
JOINED_DPS = 20.0      # joined: full stick at the widest zoom; slower in proportion when zoomed in (the picture moves alike)
JOINED_KEY_DPS = 10.0  # the same for held keys and arrows
ZOOM_EXAMPLE = "panasonic_fz_esp32_bridge"      # offered though it is not installed
ZOOM_HIDDEN = {"virtualvenue", "phone"}         # plugins of another app: they need its own camera input


def tail(mac: str | None) -> str:
    return "".join(c for c in (mac or "") if c.isalnum())[-4:].upper()


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


class Side:
    """One role: its head and its camera."""

    def __init__(self, role: str):
        self.role = role
        self.unit: str | None = None        # the HeadONE's address (joined: the pan unit's, "join" before the first time)
        self.pair: dict | None = None       # joined: {"pan": address, "tilt": address}
        self.range: list | None = None      # [right end, left end] in the head's own angles, None = no limit
        self.tilt_range: list | None = None  # joined: [lowest, highest]
        self.head = None                    # the open driver
        self.safe: SafeHead | None = None   # the same behind its range: what gets commands
        self.stick: Stick | None = None
        self.state = "none"                 # none | connecting | on | lost
        self.msg = ""
        self.nudging = False
        self.camera: dict | None = None     # {"kind": "phone"} | {"kind": "stream", "url"} | {"kind": "device", "name"}
        self.cam = None

    def pan(self) -> float | None:
        w = self.head.last_reported() if self.head is not None else None
        return None if w is None else w.pan

    def room(self, pan: float) -> tuple[float, float]:
        """(degrees left to the right, to the left) in the range."""
        return Room(tuple(self.range), None).pan_room(pan) if self.range else (math.inf, math.inf)


class _Out:
    """What a Stick drives: the app's router when it takes the command, else the head."""

    def __init__(self, rig: "Rig", side: Side):
        self._rig, self._side = rig, side

    def __getattr__(self, k):
        return getattr(self._side.safe, k)

    def joystick(self, pan: float, tilt: float) -> None:
        r = self._rig.router
        if r is None or not r(self._side.role, pan):
            self._side.safe.joystick(pan, tilt if self._rig.joined else 0.0)

    def drive(self, pan_dps: float, tilt_dps: float, **_) -> None:
        m = self._side.head.limits.max_dps
        self.joystick(pan_dps / m[0], tilt_dps / m[1])

    def stop(self) -> None:
        r = self._rig.router
        if r is None or not r(self._side.role, 0.0):
            self._side.safe.stop()


class Rig:
    def __init__(self, roles: list[str], path: Path, *, sim=None, log_dir: Path | None = None, name: str = "app",
                 head_settings: dict | None = None, joined: bool = False,
                 safe: type[SafeHead] = SafeHead):
        """sim: a simulated room (simlink.Room), else the real radio. head_settings: attributes set on each driver
        before it opens (refresh_s, poll_s). safe: what keeps the range."""
        self._safe = safe
        self.roles, self.path, self.sim, self.name, self.joined = roles, Path(path), sim, name, joined
        self.zoom = None                    # joined: smart_tracker.zoom.ZoomControl
        self.zoom_key: str | None = None
        self.zoom_speeds: tuple = ()        # what the plugin says of its lens: ((x per second, rate), ...)
        self.own_zooms: list = []           # zoom plugins (PluginInfo) the app brings; also offered in the simulated room
        self.on_drive: Callable[[], None] = lambda: None     # somebody turns the head or zooms by hand
        self.log_dir = log_dir or self.path.parent / "logs"
        self.head_settings = head_settings or {}
        self.sides = {r: Side(r) for r in roles}
        self.selected = roles[0]
        self.found: list[dict] = []
        self.scanning = False
        self.scan_msg = ""
        self.lines: deque[str] = deque(maxlen=200)
        self.router: Callable[[str, float], bool] | None = None      # (role, stick -1..1) -> taken?
        self.on_head: Callable[[str, object], None] = lambda role, head: None   # a head opened, or gone (None)
        self.on_unit: Callable[[str], None] = lambda role: None      # another unit was chosen for this role
        self.on_stop: Callable[[str], None] = lambda why: None
        # joined: the limits in force for this head, {"tilt": [low, high], "pan": [right, left]}, None = none (apply_zone after a change)
        self.zone_of: Callable[[Side], dict | None] = lambda side: None
        self.app: dict = {}                 # what the app saves (rig.save() after a change)
        self._stick_t: dict[str, float] = {}    # who sent a stick message, and when the last one came
        self._let_go: set[str] = set()          # those who must let go first
        self._lock = threading.RLock()
        self._jobs: queue.Queue = queue.Queue()
        self._closed = threading.Event()
        self._radio = None
        self._cls = None
        self._devices: tuple[float, list[str]] = (0.0, [])
        self._load()
        for t, n in ((self._work, "radio"), (self._watch, "watch")):
            threading.Thread(target=t, daemon=True, name=f"rig-{n}").start()

    def say(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + msg
        self.lines.append(line)
        print(line, flush=True)

    # -- saved --
    def _load(self) -> None:
        try:
            d = json.loads(self.path.read_text())
        except FileNotFoundError:
            d = {}
        except (OSError, ValueError) as e:
            keep = self.path.with_suffix(".unreadable.json")
            try:
                os.replace(self.path, keep)
            except OSError:
                pass
            self.say(f"the saved file could not be read ({e}); starting fresh, the old one is {keep.name}")
            d = {}
        self.app = d.get("app") if isinstance(d.get("app"), dict) else {}
        for r, s in self.sides.items():
            h, c = (d.get("heads") or {}).get(r) or {}, (d.get("cameras") or {}).get(r)
            s.unit, s.pair = h.get("unit"), h.get("pair")
            s.range = None if self.joined else h.get("range")
            if s.unit:
                self._jobs.put(("connect", r, s.unit))
            if c is None and s.unit and not self.joined:
                c = self._own_camera(s.unit)
            if c:
                self._open_camera(s, c)
        if d.get("zoom"):
            self._open_zoom(d["zoom"])

    def _own_camera(self, mac: str) -> dict | None:
        """The simulated room has a camera on each of its heads."""
        return {"kind": "stream", "url": self.sim.camera(mac)} if self.sim is not None else None

    def save(self) -> None:
        with self._lock:
            d = {"heads": {r: {"unit": s.unit, **({"pair": s.pair} if self.joined else {"range": s.range})}
                           for r, s in self.sides.items() if s.unit},
                 **({"zoom": self.zoom_key} if self.joined else {}),
                 "cameras": {r: s.camera for r, s in self.sides.items()
                             if s.camera and not (s.unit and s.camera == self._own_camera(s.unit))},
                 "app": self.app}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, indent=1) + "\n")
            os.replace(tmp, self.path)

    # -- the radio: one job at a time --
    def _sdk(self):
        if self.sim is not None:
            return self.sim
        import edelkrone
        if self._radio is None:
            self._radio = edelkrone.open_radio()
        return edelkrone

    def _work(self) -> None:
        while not self._closed.is_set():
            try:
                job = self._jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                getattr(self, "_do_" + job[0])(*job[1:])
            except Exception as e:  # noqa: BLE001 - the radio thread goes on
                self.say(f"{job[0]}: {type(e).__name__}: {e}")

    def scan(self) -> dict:
        if not self.scanning:
            self.scanning, self.scan_msg = True, ""
            self._jobs.put(("scan",))
        return {"ok": True, "msg": "looking for heads"}

    def _do_scan(self) -> None:
        try:
            sdk = self._sdk()
            kw = {} if self._radio is None else {"transport": self._radio}
            seen = [u for u in sdk.discover(seconds=5.0, **kw) if "headone" in "".join(u.name.lower().split())]
            out = []
            for u in seen:
                lay = str(getattr(u.layout, "name", u.layout) or "none").lower()
                note = "" if lay in ("none", "pan_only", "tilt_only") else \
                    "joined to another unit: switch both off and on, one at a time" if lay == "pan_tilt" else \
                    "in use by something else (the edelkrone app?)"
                out.append({"mac": u.mac, "name": u.name, "tail": tail(u.mac), "signal": u.signal, "note": note})
            self.found = sorted(out, key=lambda u: u["mac"])
            if not out and not any(s.state == "on" for s in self.sides.values()):
                self.scan_msg = "No HeadONE found. Check they are on, near this Mac, and not open in the edelkrone app."
        except Exception as e:  # noqa: BLE001
            self.scan_msg = self._radio_why(e)
        finally:
            self.scanning = False

    @staticmethod
    def _radio_why(e: Exception) -> str:
        r = str(getattr(e, "reason", ""))
        if isinstance(e, ImportError):
            return "The edelkrone SDK is not installed."
        return {"no_permission": "This terminal may not use Bluetooth: System Settings > Privacy & Security > Bluetooth.",
                "no_radio": "Bluetooth is off, or this Mac has none."}.get(r, f"The search did not work: {e}")

    def use_head(self, role: str, mac: str) -> dict:
        s = self.sides[role]
        other = next((o for o in self.sides.values() if o is not s and o.unit == mac), None)
        if other is not None:
            return {"ok": False, "msg": f"This head is already {other.role}. Use Swap to change them over."}
        if s.unit == mac and s.state in ("on", "connecting"):
            return {"ok": True, "msg": "already chosen"}
        self._drop(s, "none")
        if s.unit != mac:
            s.unit, s.range = mac, None
            self.on_unit(role)
            if self.sim is not None and not self.joined:
                self._open_camera(s, self._own_camera(mac))
        s.state, s.msg = "connecting", ""
        self._jobs.put(("connect", role, mac))
        self.save()
        return {"ok": True, "msg": f"connecting {role}"}

    def forget_head(self, role: str) -> dict:
        s = self.sides[role]
        self._drop(s, "none")
        s.unit, s.range, s.msg, s.pair, s.tilt_range = None, None, "", None, None
        self.on_unit(role)
        self.save()
        return {"ok": True, "msg": f"head {role} let go"}

    def swap(self) -> dict:
        """A becomes B and the other way round: the heads, and the cameras on them."""
        a, b = (self.sides[r] for r in self.roles[:2])
        for s in (a, b):
            self._drop(s, "none")
        a.unit, b.unit, a.range, b.range = b.unit, a.unit, b.range, a.range
        a.camera, b.camera, a.cam, b.cam = b.camera, a.camera, b.cam, a.cam
        for s in (a, b):
            self.on_unit(s.role)
            if s.unit:
                s.state = "connecting"
                self._jobs.put(("connect", s.role, s.unit))
        self.save()
        return {"ok": True, "msg": "swapped"}

    def _do_connect(self, role: str, mac: str) -> None:
        s = self.sides[role]
        if s.unit != mac or s.head is not None or self._closed.is_set():
            return      # changed meanwhile
        s.state = "connecting"
        if self._cls is None:
            info = find("edelkrone")
            if info.cls is None:
                s.state, s.msg = "lost", f"The head driver does not load: {info.error}"
                return
            self._cls = info.cls
        head = self._cls((s.pair or {}) if self.joined else {"unit": mac}, log=lambda m: self.say(f"{role}: {m}"))
        try:
            head.sdk = self._sdk()
            head.transport = self._radio
            for k, v in self.head_settings.items():
                setattr(head, k, v)
            head.open()
        except HeadNotFound as e:
            s.state, s.msg = "lost", e.why[0].upper() + e.why[1:]
            return
        except Exception as e:  # noqa: BLE001
            s.state, s.msg = "lost", self._radio_why(e)
            return
        if s.unit != mac or self._closed.is_set():
            head.close()
            return
        w = head.wait_rest(3.0)
        if self.joined:
            if not head.paired:
                head.close()
                s.state, s.msg = "lost", "Only one HeadONE was found. The head needs both: check the other one is on."
                return
            s.pair = head.remember()
            s.unit = mac = s.pair.get("pan") or mac
        with self._lock:
            s.head = head
            s.safe = self._safe(head, log=lambda m: self.say(f"{role}: {m}"))
            if s.range is None and w is not None and not self.joined:
                s.range = self._around(w.pan)
            self._apply_range(s)
            s.stick = Stick(_Out(self, s), on_take=lambda: None, on_end=lambda: None, refuse=lambda: self._refuse(s),
                            log=lambda m: None)
            s.stick.settings["stickMaxPanDps"] = STICK_DPS
            s.stick.settings["invertY"] = False
            s.state, s.msg = "on", ""
        self.say(f"head {role} connected ({tail(mac)})")
        self.save()
        self.on_head(role, head)

    def _drop(self, s: Side, state: str, msg: str = "") -> None:
        with self._lock:
            head, safe, stick = s.head, s.safe, s.stick
            s.state, s.msg = state, msg
            if head is None:
                return
            self.on_head(s.role, None)
            s.head = s.safe = s.stick = None
        stick.close()
        safe.close()

    def _watch(self) -> None:
        """A head that is gone: said, let go, and looked for again."""
        again: dict[str, float] = {}
        while not self._closed.wait(0.1):
            for r, s in self.sides.items():
                try:
                    if s.head is not None and s.head.lost:
                        self.say(f"head {r}: {s.head.lost}")
                        self._drop(s, "lost", s.head.lost)
                        again[r] = time.time() + RETRY_S
                    elif s.state == "lost" and s.unit and time.time() > again.get(r, 0.0):
                        again[r] = time.time() + RETRY_S + 15.0
                        self._jobs.put(("connect", r, s.unit))
                except Exception as e:  # noqa: BLE001
                    self.say(f"watching head {r}: {type(e).__name__}: {e}")

    # -- driving --
    def _refuse(self, s: Side) -> str | None:
        f = s.head.fault if s.head is not None else None
        return _cap(f.plain) if f is not None else "it is moving a little by itself" if s.nudging else None

    def select(self, role: str) -> dict:
        if role != self.selected:
            for s in self.sides.values():
                if s.stick is not None and s.stick.active:
                    s.stick.update(0.0, 0.0)
            self.selected = role
        return {"ok": True}

    def drive(self, role: str, x: float = 0.0, key: float = 0.0, y: float = 0.0, key_y: float = 0.0, zoom: float = 0.0, who: str = "") -> dict:
        """The controller's stick (x, -1..1 as the browser gives it) or a held key / arrow (key -1, 0, 1).
        joined: y / key_y the same for tilt (y as the browser gives it: up is negative; key_y: up is 1), and
        zoom as in zoom_rate. who: which device sends it, when the page is open on several."""
        s = self.sides[role]
        now, last = time.time(), self._stick_t.get(who, 0.0)
        self._stick_t[who] = now
        if who in self._let_go:     # it was stopped with the stick or key still held: that one no longer counts
            if (x or key or y or key_y or zoom) and now - last < LET_GO_S:
                return {"ok": False, "msg": "Stopped. Let go, then turn it again.", "stopped": True}
            self._let_go.discard(who)
        if self.joined:
            self.zoom_rate(zoom)
        with self._lock:
            for o in self.sides.values():       # one head at a time gets the stick
                if o is not s and o.stick is not None and o.stick.active:
                    o.stick.update(0.0, 0.0)
            if s.stick is None:
                return {"ok": False, "msg": f"head {role} is not connected"}
            if self.joined:
                if x or key or y or key_y:
                    self.on_drive()
                k = 1.0 / max(1.0, (self.zoom.x_now() if self.zoom is not None else None) or 1.0)
                if key or key_y:
                    s.stick.drive_at(JOINED_KEY_DPS * k * key, JOINED_KEY_DPS * k * key_y)
                else:
                    s.stick.settings["stickMaxPanDps"] = s.stick.settings["stickMaxTiltDps"] = JOINED_DPS * k
                    s.stick.update(x, y)
            elif key:
                s.stick.drive_at(math.copysign(KEY_SPEED_DPS / 2, key), 0.0)
            else:
                s.stick.update(x, 0.0)
            why = s.stick._refused if x or key or y or key_y else None
        return {"ok": why is None, "msg": why or ""}

    def nudge(self, role: str) -> dict:
        """The head turns a few degrees and back, to see which one it is."""
        s = self.sides[role]
        if s.head is None or s.nudging:
            return {"ok": False, "msg": f"head {role} is not connected" if s.head is None else "it is moving already"}
        s.nudging = True
        self.on_stop("a head was moved to see which it is")

        def run():
            try:
                safe, stopped = s.safe, self._stops
                there = -NUDGE_DEG if s.room(s.pan() or 0.0)[1] < 2 * NUDGE_DEG else NUDGE_DEG
                for d in (there, -there):
                    if safe.move_by(d, 0.0, cancel=lambda: self._stops != stopped).done is not True:
                        break
            finally:
                s.nudging = False
        threading.Thread(target=run, daemon=True, name="nudge").start()
        return {"ok": True, "msg": f"head {role} moves a little"}

    _stops = 0

    def let_go(self) -> None:
        """Whoever holds the stick must let go before it turns a head again."""
        self._let_go = set(self._stick_t)

    def stop(self, why: str = "STOP") -> dict:
        """Every head stops, whatever moves it."""
        self._stops += 1
        self.let_go()
        try:
            self.on_stop(why)
        finally:
            for s in self.sides.values():
                if s.stick is not None:
                    s.stick.halt()
                if s.safe is not None:
                    s.safe.stop()
            if self.zoom is not None:
                self.zoom.stop()
        self.say(why)
        return {"ok": True, "msg": "Stopped."}

    # -- the range --
    @staticmethod
    def _around(pan: float) -> list:
        return [round((pan - RANGE_DEG) % 360.0, 1), round((pan + RANGE_DEG) % 360.0, 1)]

    def _apply_range(self, s: Side) -> None:
        if self.joined:
            z = self.zone_of(s)
            s.range, s.tilt_range = (list(z["pan"]), list(z["tilt"])) if z else (None, None)
        if s.safe is not None:
            s.safe.zone = {"tilt": list(s.tilt_range or [-90.0, 90.0]), "pan": list(s.range)} if s.range else None

    def apply_zone(self, role: str) -> None:
        """joined: the limits `zone_of` gives now are in force from here on."""
        with self._lock:
            self._apply_range(self.sides[role])

    def set_range(self, role: str, what: str) -> dict:
        """what: "right" / "left" = that end is where the head points now, "around" = 90 degrees each way from here."""
        s = self.sides[role]
        w = s.head.wait_rest(1.0) if s.head is not None else None
        if w is None:
            return {"ok": False, "msg": f"head {role} must be connected and standing still"}
        if what == "around":
            new = self._around(w.pan)
        else:
            old = s.range or self._around(w.pan)
            new = [round(w.pan, 1), old[1]] if what == "right" else [old[0], round(w.pan, 1)]
            if not 5.0 <= (new[1] - new[0]) % 360.0 <= 355.0:
                return {"ok": False, "msg": "The two ends are too close together."}
        s.range = new
        self._apply_range(s)
        self.save()
        return {"ok": True, "msg": f"range of head {role} set"}

    # -- the zoom (joined) --
    def _zoom_infos(self) -> list:
        from smart_tracker import zoom
        if self.sim is not None:        # never a real lens from the simulated room
            return [self.sim.zoom_plugin(), *self.own_zooms]
        own = {p.key for p in self.own_zooms}
        out = [p for p in zoom.installed() if p.key not in ZOOM_HIDDEN | own] + self.own_zooms
        if not any(p.key == ZOOM_EXAMPLE for p in out):
            p = zoom.load(Path(__file__).resolve().parent.parent / "examples" / "zoom_plugins" / f"{ZOOM_EXAMPLE}.py")
            out += [p] if p.cls is not None else []
        return out

    def zooms(self) -> list[dict]:
        return [{"key": p.key, "name": p.name, "simulated": self.sim is not None and p not in self.own_zooms} for p in self._zoom_infos()]

    def use_zoom(self, key: str | None) -> dict:
        """key None: a camera without a zoom that can be driven."""
        if key and not any(z["key"] == key for z in self.zooms()):
            return {"ok": False, "msg": "This zoom is not installed."}
        self._open_zoom(key)
        self.save()
        return {"ok": True, "msg": "Zoom chosen." if key else "No zoom."}

    def _open_zoom(self, key: str | None) -> None:
        from smart_tracker import zoom
        old, self.zoom, self.zoom_key, self.zoom_speeds = self.zoom, None, key, ()
        if old is not None:
            old.close()
        info = next((p for p in self._zoom_infos() if p.key == key), None) if key else None
        if info is not None:
            self.zoom_speeds = tuple(getattr(info.cls, "speeds", None) or ())
            self.zoom = zoom.open_plugin(info, log=lambda m: self.say(m))

    _zooming = False

    def zoom_rate(self, v: float) -> None:
        """Zoom by hand (-1..1, repeated while held; 0 stops it)."""
        if self.zoom is None or not (v or self._zooming):
            return
        self._zooming = bool(v)
        if v:
            self.on_drive()
            self.zoom.rate(v)
        else:
            self.zoom.stop()

    # -- cameras --
    def devices(self) -> list[str]:
        """The capture devices (HDMI adapters, webcams) of this Mac; none in the simulated room."""
        if self.sim is not None:
            return []
        if time.time() - self._devices[0] > 3.0:
            from smart_tracker.capturecam import list_devices
            self._devices = (time.time(), list_devices())
        return self._devices[1]

    def can_capture(self) -> bool:
        """Cameras plugged into the Mac are read with ffmpeg."""
        from smart_tracker.capturecam import FFMPEG
        return Path(FFMPEG).is_file()

    def use_camera(self, role: str, camera: dict | None) -> dict:
        s = self.sides[role]
        if camera is not None:
            kind = camera.get("kind")
            if kind == "stream" and not str(camera.get("url") or "").startswith(("http://", "https://")):
                return {"ok": False, "msg": "A stream's address starts with http:// or https://"}
            if kind == "device" and not camera.get("name"):
                return {"ok": False, "msg": "Choose the device."}
            if kind not in ("phone", "stream", "device"):
                return {"ok": False, "msg": "Choose a phone, a device or a stream."}
            if self.sim is not None and kind != "stream":
                return {"ok": False, "msg": "The simulated room has its own cameras."}
            if kind == "device" and any(o is not s and o.camera == camera for o in self.sides.values()):
                return {"ok": False, "msg": "The other head already uses this device."}
            camera = {k: camera[k] for k in ("kind", "url", "name") if camera.get(k)}
            if kind == "phone":     # each phone has its own code, and keeps it when A and B are swapped
                used = {(o.camera or {}).get("slot") for o in self.sides.values() if o is not s}
                camera["slot"] = next(i for i in range(1, 9) if i not in used)
        self._open_camera(s, camera)
        self.save()
        return {"ok": True, "msg": f"camera of {role} chosen" if camera else f"no camera for {role}"}

    def _open_camera(self, s: Side, camera: dict | None) -> None:
        old, s.cam, s.camera = s.cam, None, camera
        if old is not None:
            old.close()
        if camera is None:
            return
        log = lambda m: self.say(f"camera {s.role}: {m}")  # noqa: E731
        if camera["kind"] == "phone":
            from smart_tracker.browsercam import WebCamera
            s.cam = WebCamera(None, room_file=self.log_dir / f"{self.name}-phone-{camera.get('slot', 1)}.txt")
            s.cam.say = log
        elif camera["kind"] == "device":
            from smart_tracker.capturecam import CaptureCamera
            s.cam = CaptureCamera(camera["name"], log=log)
        else:
            from smart_tracker.streamcam import StreamCamera
            s.cam = StreamCamera(camera["url"], log=log)
        s.cam.start()

    # -- what the page shows --
    def state(self) -> dict:
        sides = {}
        for r, s in self.sides.items():
            w = s.head.last_reported() if s.head is not None else None
            pan = None if w is None else w.pan
            moving = s.head is not None and s.head.air_rate() != (0.0, 0.0)
            room = s.room(pan) if pan is not None else (math.inf, math.inf)
            sides[r] = {
                "head": {"state": s.state, "unit": tail(s.unit) or None, "mac": s.unit, "msg": s.msg, "moving": moving,
                         "nudging": s.nudging, "pan": None if pan is None else round(pan, 1),
                         **({"tilt": None if w is None else round(w.tilt, 1)} if self.joined else {}),
                         "fault": _cap(s.head.fault.plain) if s.head is not None and s.head.fault else "",
                         "edge": "" if min(room) > 1.0 else "right" if room[0] < room[1] else "left"},
                "range": None if not s.range else {
                    "right": s.range[0], "left": s.range[1], "deg": round((s.range[1] - s.range[0]) % 360.0),
                    "at": None if pan is None else round(room[1] / max(1.0, sum(room)), 3)},     # 0 = left end, 1 = right
                "camera": self._camera_state(s)}
        used = {s.unit for s in self.sides.values() if s.unit}
        return {"name": self.name, "sim": self.sim is not None, "room": getattr(self.sim, "url", None),
                "roles": self.roles, "selected": self.selected, "sides": sides, "scanning": self.scanning,
                **({"zoom": None if self.zoom is None else self.zoom.view()} if self.joined else {}),
                "scan_msg": self.scan_msg, "found": [u for u in self.found if u["mac"] not in used],
                "log": list(self.lines)[-12:]}

    @staticmethod
    def _camera_state(s: Side) -> dict | None:
        if s.camera is None:
            return None
        frame, t, _ = s.cam.latest() if s.cam is not None else (None, 0.0, 0)
        v = s.cam.view() if s.cam is not None else {}
        live = frame is not None and time.time() - t < (3.0 if s.camera["kind"] != "stream" else 1e9) \
            and (s.camera["kind"] != "stream" or bool(v.get("connected")))
        why = "" if live else v.get("relay_error") or v.get("error") or (
            "scan the code with the phone" if s.camera["kind"] == "phone" else "waiting for the picture")
        return {**s.camera, "live": live, "why": why, "phone_url": v.get("phone_url")}

    def close(self) -> None:
        self.stop("closing")
        self._closed.set()
        if self.zoom is not None:
            self.zoom.close()
        for s in self.sides.values():
            self._drop(s, "none")
            if s.cam is not None:
                s.cam.close()
        if self._radio is not None:
            try:
                self._radio.dispose()
            except Exception:  # noqa: BLE001
                pass
