"""A simulated pair of HeadONEs that the real edelkrone SDK talks to: a radio (the SDK's Transport) whose units answer the
SDK's own packets. So every call the app makes, poses.move_to() included, is the SDK's own code.

Turning by joystick is app_base/simhead.py (measured on the real head). What is added here follows the SDK's guide, 0.1.7:

  12 poses, lost when the unit is switched off, and its angles then count from where it stands
  a move starts 0.6 to 1.8 s after the command; one shorter than about 3 degrees does not start
  a new move while one runs: the unit stops and does not take the new one
  a move goes on to its end when the connection is lost; only the joystick stops by itself
  it counts itself on a pose within 1 degree of it, on the lower slot of two
  a move with a duration takes that long, or the shortest it can; a short one takes longer than the unit's own estimate
  move.to(): 0.5 to 5 degrees in 0.4 to 1.1 s, each axis for itself, a new angle taken only after arrival

NOT KNOWN for a HeadONE, and only assumed: how fast a planned move is (TOP_DPS, MOST_DPS2), how it speeds up, how long it takes to
stop (STOP_S), when its status first says that it moves (here: when it does), that its pan counts on past 180 degrees, and
whether a stop that arrives before the move has started holds it back (`deaf`: it does not)."""
from __future__ import annotations

import itertools
import math
import random
import threading
import time
from types import SimpleNamespace

import edelkrone
from edelkrone._events import EventStream
from edelkrone.devices.models import HEAD_ONE_FM
from edelkrone.transport import Channel, TransportError, TransportFailure
from edelkrone.transport._ble_core import DeviceBook

from app_base.simhead import REACH_S, STEP_DEG, TILT_LATE_S, SimHead

# One packet and its answer. A joystick call of the SDK often waits behind its own question for the position; with these it takes
# about what was measured on the real head (simhead.py): 0.07 to 0.29 s (there 0.09 to 0.29), median 0.21 (there 0.17).
CALL_S, CALL_MED_S = (0.05, 0.10, 0.17), 0.11
# Any other packet: so quick that the place comes as seldom as on the real head during a planned move. Two moves of it, watched
# through GET /state on 2026-12-30: a new place every 0.21 to 0.72 s, mostly 0.3, and in both once none for 1.3 s, around the end.
# That is taken here as one question the head does not answer (the SDK waits 0.8 s for it), after SILENT of the way.
ASK, SILENT = 0.55, 0.85
START_S, SHORT_DEG, ON_DEG, SLOTS = (0.6, 1.8), 3.0, 1.0, 12        # the guide's
PLAN_S, OVER_S, OVER_DEG = 0.5, 1.5, 15.0       # the plan is there; a move shorter than this runs so much over it
TOP_DPS, MOST_DPS2, STOP_S = 32.0, 40.0, 0.4    # assumed
NONE, PAN_TILT, MEMBER, NO_GROUP = 0, 3, 12, 0xFFFF
IDLE, POSE_MOVE, ANGLE_MOVE = 0, 5, 12          # the head's states


def _i32(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=True)


class Way:
    """From a to b in T seconds; the first and last `ramp` of the time it speeds up and slows down."""

    def __init__(self, a: float, b: float, T: float, ramp: float, t0: float):
        self.a, self.d, self.T, self.r, self.t0 = a, b - a, T, max(0.02, min(0.5, ramp)), t0

    def at(self, now: float) -> tuple[float, float]:
        s, r = max(0.0, min(1.0, (now - self.t0) / self.T)), self.r
        top = 1 / (1 - r)
        if s < r:
            p, v = top * s * s / (2 * r), top * s / r
        elif s > 1 - r:
            p, v = 1 - top * (1 - s) ** 2 / (2 * r), top * (1 - s) / r
        else:
            p, v = top * (s - r / 2), top
        return self.a + self.d * p, self.d * v / self.T


class Brake:
    def __init__(self, p: float, v: float, t0: float):
        self.p, self.v, self.t0, self.T = p, v, t0, STOP_S

    def at(self, now: float) -> tuple[float, float]:
        t = max(0.0, min(self.T, now - self.t0))
        return self.p + self.v * (t - t * t / (2 * self.T)), self.v * (1 - t / self.T)


class SimUnit(SimHead):
    """A HeadONE that also makes planned moves. Its angle in the SDK counts on (not wrapped)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.way: Way | Brake | None = None
        self.zero = 0.0                 # what the motor's angle was where it was switched on
        self.was_reset = lambda: None

    def _advance(self, now: float) -> None:
        w = self.way
        if w is None:
            return super()._advance(now)
        (p, v), end = w.at(now), now >= w.t0 + w.T
        self._pan, self._v, self._t = self.sdk_sign * p + self.zero, 0.0 if end else self.sdk_sign * v, now
        self._cmds, self._target = [], 0.0
        if end:
            self.way = None

    def angle(self) -> float:
        """In the SDK's numbers."""
        return self.sdk_sign * (self.pan() - self.zero)

    def go(self, to: float, T: float, ramp: float, t0: float) -> None:
        with self.lock:
            if self.gain:               # else it is blocked
                self.way = Way(self.angle(), to, T, ramp, t0)

    def halt(self) -> None:
        with self.lock:
            now = time.time()
            self._advance(now)
            if isinstance(self.way, Way):
                self.way = Brake(*self.way.at(now), now)

    def power(self, on: bool) -> None:
        with self.lock:
            if not on:
                self._advance(time.time())
                self.way = None
            else:
                self.zero = self._pan
        super().power(on)
        self.was_reset()


class Firmware:
    """What the pan unit does with the packets, its tilt unit joined to it."""

    def __init__(self, pan: SimUnit, tilt: SimUnit, seed: int = 1):
        self.pan, self.tilt, self.rng = pan, tilt, random.Random(seed)
        self.units = {pan.mac: pan, tilt.mac: tilt}
        self.group = {pan.mac: 0x1001, tilt.mac: 0x1002}
        self.deaf = False               # a stop that comes before the move has started does not hold it back
        self.sent: list[tuple[float, str, tuple]] = []      # what arrived, for the tests: (when, what, values)
        self.lock = threading.RLock()
        self.link: Link | None = None
        self.reset()
        pan.was_reset = tilt.was_reset = self.reset

    def reset(self) -> None:
        """One of them was switched off or on: the pair falls apart, the poses are gone."""
        with self.lock:
            self.layout, self.slots, self.waits = NONE, {}, None
            self.plan_s, self.plan_t, self.state, self.next = 0.0, 0.0, IDLE, {}
            self.silent = False             # one question more stays without an answer

    # -- what it does by itself --
    def tick(self) -> None:
        with self.lock:
            now = time.time()
            if self.waits and now >= self.waits[0]:
                self._start(*self.waits[1:])
                self.waits = None
            if self.state != IDLE and self.pan.way is None and self.tilt.way is None:
                if self.next:
                    self._angles(self.next)
                    self.next = {}
                else:
                    self.state = IDLE

    def at(self) -> tuple[float, float]:
        return self.pan.angle(), self.tilt.angle()

    def on_pose(self) -> int:
        self.pan.pan(), self.tilt.pan()         # takes the time that went by into account
        if self.state != IDLE or self.waits:
            return 255
        return next((s for s in sorted(self.slots) if all(abs(a - b) <= ON_DEG for a, b in zip(self.at(), self.slots[s]))), 255)

    def _start(self, aim: int, speed: float, ramp: float, asked: float) -> None:
        now, to = time.time(), self.slots.get(aim)
        far = max(abs(a - b) for a, b in zip(self.at(), to)) if to else 0.0
        if far < SHORT_DEG:
            return                              # off its pose, but it does not start
        self.state, self.silent = POSE_MOVE, True
        T = self.plan_s + (OVER_S if asked <= 0 and far < OVER_DEG else 0.0)
        for u, p in zip((self.pan, self.tilt), to):
            u.go(p, T, ramp, now)

    def _angles(self, want: dict[int, float]) -> None:
        for k, to in want.items():
            u = (self.pan, self.tilt)[k]
            d = abs(to - u.angle())
            if u.way is not None:
                self.next[k] = to
            elif d > 0.01:
                self.state = ANGLE_MOVE
                u.go(to, 0.35 + 0.15 * d if d < 5 else 1.1 + (d - 5) / 20, 0.3, time.time() + 0.1)

    def _busy(self) -> bool:
        self.pan.pan(), self.tilt.pan()
        return self.pan.way is not None or self.tilt.way is not None

    # -- the packets --
    def data(self, p: bytes) -> bytes | None:
        """-> the answer, or None."""
        with self.lock:
            what, now = p[1], time.time()
            way = self.pan.way
            if self.silent and what in (1, 83) and isinstance(way, Way) and now - way.t0 > SILENT * way.T:
                self.silent = False
                return None
            if what == 201:
                self.layout = p[2]
            elif what == 5:
                self.slots[p[2]] = self.read()
                self._say("store", p[2], *self.slots[p[2]])
            elif what == 6:
                self.slots = {s: v for s, v in self.slots.items() if s < p[2]}
            elif what == 7:
                self._pose_move(p, now)
            elif what in (9, 86):
                self._say("stop")
                if self.waits and not self.deaf:
                    self.waits = None
                for u in (self.pan, self.tilt):
                    u.halt()
                self.next = {}
            elif what == 10:
                x, y = (int.from_bytes(p[i:i + 2], "big", signed=True) / 32000 for i in (2, 4))
                if x or y:
                    self._say("joystick", x, y)
                if not self._busy():
                    self.pan.command(x, 0.0, not x and not y)
                    self.tilt.command(y, TILT_LATE_S, not x and not y)
            elif what == 85:
                self._say("angle", p[2], _i32(p[3:7]) / 1000)
                self._angles({p[2]: _i32(p[3:7]) / 1000})
            elif what == 140:
                self.slots[p[2]] = (_i32(p[3:7]) / 1000, _i32(p[7:11]) / 1000)
                self._say("store_at", p[2], *self.slots[p[2]])
            if what == 15:
                ms = round(self.plan_s * 1000) if now - self.plan_t > PLAN_S and self.on_pose() == 255 else 0
                return bytes([4]) + ms.to_bytes(4, "big")
            if what == 83:
                at = self.read() if p[2] == 255 else self.slots.get(p[2], (0.0, 0.0))
                return bytes([18, p[2]]) + b"".join((round(a * 1000) & 0xFFFFFFFF).to_bytes(4, "big") for a in at) + bytes(20)
            if what in (1, 9, 10, 86):
                return self.status()
            return {13: bytes([1]) + bytes(20), 54: bytes([13]) + bytes(40), 128: bytes([21]) + bytes(90)}.get(what)     # who it is

    def _pose_move(self, p: bytes, now: float) -> None:
        aim, ramp, speed, asked = p[3], int.from_bytes(p[5:7], "big") / 32000, _i32(p[9:13]) / 32e6, _i32(p[13:17]) / 1000
        self._say("move", aim, round(speed, 3), round(ramp, 3), asked)
        if self._busy():                        # it stops, and does not take it
            for u in (self.pan, self.tilt):
                u.halt()
            return
        to = self.slots.get(aim)
        far = max(abs(a - b) for a, b in zip(self.at(), to)) if to else 0.0
        r = max(0.02, min(0.5, ramp))
        least = lambda v: max(far / (v * (1 - r)), math.sqrt(far / (MOST_DPS2 * r * (1 - r))))      # noqa: E731
        self.plan_s, self.plan_t = max(asked, least(TOP_DPS)) if asked > 0 else least(TOP_DPS * max(0.01, speed)), now
        self.waits = (now + self.rng.uniform(*START_S), aim, speed, r, asked)

    def read(self) -> tuple[float, float]:
        return tuple(round(round(a / STEP_DEG) * STEP_DEG, 1) for a in self.at())

    def _say(self, what: str, *v) -> None:
        self.sent.append((time.time(), what, v))

    def status(self) -> bytes:
        on, b = self.on_pose(), bytearray(126)
        way = next((u.way for u in (self.pan, self.tilt) if isinstance(u.way, Way)), None)
        b[0], b[1], b[3], b[5], b[108], b[109] = 2, self.state, 1, 255, on, on
        for s in self.slots:
            b[2 if s < 8 else 106] |= 1 << s % 8
        b[4] = round(100 * min(1.0, max(0.0, (time.time() - way.t0) / way.T))) if way else 0
        b[6], b[17], b[36] = self.layout, 0xCC, 0x02
        return bytes(b)

    def io(self, p: bytes) -> bytes | None:
        if p[1] == 2:
            return bytes([0]) + self.group[self.pan.mac].to_bytes(2, "big") + bytes([255, 255, 255, 255, 0, 0, 0, 0, 40])
        if p[1] == 9:
            self.group[self.pan.mac] = int.from_bytes(p[2:4], "big")
        elif p[1] == 1:
            self.group[self.tilt.mac] = int.from_bytes(p[10:12], "big")
        return None

    def ads(self) -> list[dict]:
        """What the units say of themselves while nothing is connected to them."""
        out = []
        for u, tilted in ((self.pan, 0), (self.tilt, 1)):
            if u.on and not (u is self.pan and self.link is not None):
                lay = self.layout if u is self.pan else MEMBER if self.layout == PAN_TILT else NONE
                mac = bytes.fromhex(u.mac.replace(":", ""))
                out.append({"mac": u.mac, "data": (bytes([lay, tilted | 10 << 1, 40, 0]) + mac + self.group[u.mac].to_bytes(2, "big") + bytes([0x10])).hex()})
        return out


class Link:
    """One connection (the SDK's DeviceLink)."""

    def __init__(self, fw: Firmware, device):
        self.fw, self._device, self.is_connected = fw, device, True
        self._changes, self._notes = EventStream("sim.link"), {c: EventStream(f"sim.{c.value}") for c in Channel}
        self._todo: list[tuple[float, float, Channel, bytes]] = []
        self._wake = threading.Condition()
        fw.link = fw.pan.device = self
        threading.Thread(target=self._run, daemon=True, name="sim-radio").start()

    device = property(lambda s: s._device)
    connection_changes = property(lambda s: s._changes)

    def notifications(self, channel: Channel) -> EventStream:
        return self._notes[channel]

    def request_low_latency(self) -> None:
        pass

    def write(self, channel: Channel, packet: bytes) -> None:
        if not self.is_connected:
            raise TransportError(TransportFailure.NOT_CONNECTED, "not connected")
        r, now = self.fw.rng, time.time()
        took = r.triangular(CALL_S[0], CALL_S[2], CALL_S[1]) * (1.0 if packet[1] == 10 else ASK)
        reach = max(0.01, REACH_S + r.random() * (took - CALL_MED_S))
        with self._wake:
            self._todo.append((now + reach, now + took, channel, bytes(packet)))
            self._wake.notify()
        time.sleep(reach)               # a write returns when the unit has it

    def _run(self) -> None:
        while self.is_connected:
            with self._wake:
                self._wake.wait_for(lambda: self._todo, 0.01)
                job = self._todo.pop(0) if self._todo and self._todo[0][0] <= time.time() + 0.002 else None
            self.fw.tick()
            if job is None:
                time.sleep(0.002)
                continue
            _, back, channel, packet = job
            answer = self.fw.data(packet) if channel is Channel.DATA else self.fw.io(packet)
            if answer is None or self.fw.pan.silent:
                continue
            time.sleep(max(0.0, back - time.time()))
            if self.is_connected:
                self._notes[channel].add(answer + (sum(answer) & 0xFFFF).to_bytes(2, "big"))

    def drop(self) -> None:
        """The connection is lost; the head goes on with what it was doing."""
        if self.is_connected:
            self.disconnect()
            self._changes.add(False)

    def disconnect(self) -> None:
        self.is_connected = False
        fw = self.fw
        if fw.link is self:
            fw.link = fw.pan.device = None
            threading.Thread(target=self._alone, daemon=True, name="sim-alone").start()

    def _alone(self) -> None:
        while self.fw.link is None and (self.fw.waits or self.fw.state != IDLE):
            self.fw.pan.pan(), self.fw.tilt.pan()
            self.fw.tick()
            time.sleep(0.01)


class Radio:
    """The SDK's Transport. `ads()` and `link(device)` say where the units are: here, or in the room's program (simroom.py)."""

    def __init__(self, ads, link):
        self._ads, self._link, self._book, self.is_scanning = ads, link, DeviceBook(stream_prefix="sim"), False
        self._disposed = False

    devices = property(lambda s: s._book.devices)
    device_updates = property(lambda s: s._book.device_updates)

    def start_scan(self) -> None:
        if not self.is_scanning:
            self.is_scanning = True
            threading.Thread(target=self._scan, daemon=True, name="sim-scan").start()

    def _scan(self) -> None:
        while self.is_scanning:
            for a in self._ads():
                self._book.ingest(handle=SimpleNamespace(id=a["mac"], name=HEAD_ONE_FM.ble_adv_name), advertised_name=HEAD_ONE_FM.ble_adv_name,
                                  service_data={HEAD_ONE_FM.service_uuid: bytes.fromhex(a["data"])}, rssi=-55)
            time.sleep(0.1)

    def stop_scan(self) -> None:
        self.is_scanning = False
        self._book.forget_all()

    def clear_devices(self) -> None:
        self._book.clear()

    def connect(self, device):
        return self._link(device)

    def dispose(self) -> None:
        self.stop_scan()

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        self.dispose()


class SDK:
    """Stands in for the `edelkrone` module: the real one, over this radio."""

    def __init__(self, radio: Radio):
        self.radio = radio

    def discover(self, *, seconds: float = 8.0, transport=None):
        return edelkrone.discover(seconds=min(seconds, 0.6), transport=self.radio)

    def connect(self, name=None, mac=None, *, with_modules=None, timeout: float = 20.0, transport=None):
        return edelkrone.connect(name, mac, with_modules=with_modules, timeout=min(timeout, 3.0), transport=self.radio)


_n = itertools.count(1)


def pair(seed: int = 1, macs: tuple[str, str] | None = None, pan: float = 0.0) -> tuple[SimUnit, SimUnit, Firmware]:
    """Two units; each pair has its own addresses, for the SDK opens an address once in a program."""
    n = next(_n)
    a, b = macs or (f"51:3D:00:00:{n:02X}:01", f"51:3D:00:00:{n:02X}:0A")
    pan, tilt = SimUnit("A", a, pan=pan, seed=seed), SimUnit("tilt", b, seed=seed + 1, sdk_sign=1)
    return pan, tilt, Firmware(pan, tilt, seed)


def here(fw: Firmware) -> Radio:
    def link(device):
        mac = ":".join(f"{b:02X}" for b in device.adv_data.mac)
        if fw.link is not None or mac != fw.pan.mac or not fw.pan.on:
            raise TransportError(TransportFailure.CONNECTION_FAILED, "it does not answer")
        return Link(fw, device)
    return Radio(fw.ads, link)
