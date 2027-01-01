"""A simulated HeadONE behind the edelkrone SDK's surface: the real head driver (smart_tracker/head_plugins/edelkrone.py)
runs on it unchanged. `SimSDK(heads)` stands in for the `edelkrone` module: discover(), connect(mac=...).

How it behaves:
  speed      32.3 deg/s at full stick, linear; nothing below 0.001
  a call     move.joystick() returns when the head has answered: 0.09-0.29 s, median about 0.17
  the head   acts 0.042 s after the command reached it, then a first-order lag of 1.0 s towards the new speed; a command
             with all axes at zero brakes: it stands in 0.15-0.2 s. The command gets there about 0.05 s after the call
             went out; how much of a slow call is on the way there and how much on the way back was not measured: a
             random share here
  auto-stop  1.5 s after the last command
  readings   4-5 new angles a second, 0.1 deg steps, 0.02-0.08 s old on arrival; status frames in between repeat the
             last angle, moving or not

What is not known and assumed: a head turned by hand reports like one at rest (`hand_reports`), two heads on one radio
don't slow each other (`one_at_a_time` makes them wait for each other instead).
"""
from __future__ import annotations

import math
import random
import threading
import time
from types import SimpleNamespace

GAIN_DPS, MIN_STICK, HEAD_DEAD_S, TAU_S, AUTO_STOP_S = 32.3, 0.001, 0.042, 1.0, 1.5
CALL_S = (0.09, 0.15, 0.29)       # shortest, most common, longest (median 0.17, sd 0.042)
CALL_MED_S, REACH_S = 0.17, 0.05  # a median call; out -> at the head in it
TILT_LATE_S = 0.077               # joined: the tilt unit hears it this much later (0.119 against 0.042 s, the driver's)
BRAKE_S = 0.05                    # the lag of a command with all axes at zero
READ_AGE_S, READ_GAP_S, REST_POLL_S, STATUS_GAP_S, STEP_DEG = (0.02, 0.08), 0.2, 0.25, 0.25, 0.1


class SimError(Exception):
    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason, self.message = reason, message or reason


class Feed:
    def __init__(self):
        self.cbs: list = []

    def tap(self, cb):
        self.cbs.append(cb)

    def emit(self, v):
        for cb in list(self.cbs):
            cb(v)


class SimHead:
    """One HeadONE: its motor, a hand on it, its radio side. Angles: `pan` as the driver counts them (deg, grows to the
    camera's left, not wrapped); the SDK's sign is the opposite. sdk_sign=1: one lying on its side as the tilt unit of a
    joined head: its angle grows up, in the SDK too."""

    def __init__(self, name: str, mac: str, pan: float = 0.0, *, gain: float = GAIN_DPS, seed: int = 1,
                 radio: threading.Lock | None = None, sdk_sign: int = -1):
        self.sdk_sign = sdk_sign
        self.name, self.mac, self.gain, self.radio = name, mac, gain, radio
        self.rng = random.Random(seed)
        self.lock = threading.RLock()
        self._pan, self._v, self._t = float(pan), 0.0, time.time()
        self._cmds: list[tuple[float, float, float]] = []   # (acts at, driver-sense deg/s, lag) still to come
        self._target = 0.0
        self._last_cmd = 0.0
        self._hand, self._hand_until = 0.0, None
        self.on, self.silent = True, False           # switched on; silent: connected, but no more readings
        self.device: SimDevice | None = None
        self.head_dead_s, self.tau_s = HEAD_DEAD_S, TAU_S
        self._lag = TAU_S

    # -- motion (exact between commands) --
    def _advance(self, now: float) -> None:
        if self._target and now - self._last_cmd > AUTO_STOP_S and not self._cmds:
            self._cmds = [(max(self._t, self._last_cmd + AUTO_STOP_S), 0.0, self.tau_s)]
        while True:
            t1, new, lag = now, None, self._lag
            if self._cmds and self._cmds[0][0] <= now:
                t1, new, lag = self._cmds.pop(0)
            dt = t1 - self._t
            if dt > 0:
                k = math.exp(-dt / self._lag)
                self._pan += self._target * dt + (self._v - self._target) * self._lag * (1 - k)
                self._v = self._target + (self._v - self._target) * k
                h1 = t1 if self._hand_until is None else min(t1, self._hand_until)
                self._pan += self._hand * max(0.0, h1 - self._t)
                self._t = t1
            if new is None:
                return
            self._target, self._lag = new, lag

    def pan(self) -> float:
        with self.lock:
            self._advance(time.time())
            return self._pan

    def motor_dps(self) -> float:
        with self.lock:
            self._advance(time.time())
            return self._v

    def hand(self, dps: float, hold_s: float | None = None) -> None:
        """A hand turns it: dps > 0 = the camera to the right; until the next hand(), or for hold_s."""
        with self.lock:
            now = time.time()
            self._advance(now)
            self._hand, self._hand_until = -float(dps), None if hold_s is None else now + hold_s

    def handed(self) -> bool:
        return self._hand != 0.0 and (self._hand_until is None or time.time() < self._hand_until)

    def command(self, stick: float, reach_s: float, brake: bool = False) -> None:
        """A joystick value arrives reach_s from now; brake: all axes are at zero."""
        with self.lock:
            now = time.time()
            self._advance(now)
            at, j = now + reach_s + self.head_dead_s, max(-1.0, min(1.0, float(stick)))
            self._cmds = [c for c in self._cmds if c[0] < at] + [(at, self.sdk_sign * (j if abs(j) >= MIN_STICK else 0.0) * self.gain,
                                                                   min(BRAKE_S, self.tau_s) if brake else self.tau_s)]
            self._last_cmd = now

    # -- switched off / on --
    def power(self, on: bool) -> None:
        with self.lock:
            self.on = on
            if not on:
                self._advance(time.time())
                self._cmds, self._target, self._v = [], 0.0, 0.0
        if not on and self.device is not None:
            self.device.drop()


class SimDevice:
    """What connect() returns: info, status, the two feeds, move.joystick / move.stop, poll_position, disconnect.
    tilt: the second HeadONE of a joined pan and tilt head (its command arrives TILT_LATE_S later, over the first one)."""

    def __init__(self, head: SimHead, tilt: SimHead | None = None):
        self.head, self.tilt = head, tilt
        self._layout = SimpleNamespace(name="PAN_ONLY" if tilt is None else "PAN_TILT")
        self.info = SimpleNamespace(name="HeadONE V2", mac=head.mac, firmware="sim", radio_firmware="sim", firmware_ok=True,
                                    layout=self._layout, axes=["pan"] if tilt is None else ["pan", "tilt"])
        self.status_updates, self.connection_changes = Feed(), Feed()
        self.is_connected = True
        self.move = SimpleNamespace(joystick=self.joystick, stop=self.stop)
        self.calls: list[tuple[float, float, float]] = []   # (out, returned, stick): for tests
        self._gate = threading.Lock()
        self._poll_s: float | None = None
        self._shown = self._read()
        self._drive_t, self._next_pose, self._next_status = 0.0, 0.0, 0.0
        self._pending: list[tuple[float, tuple]] = []
        self.status = self._st()
        threading.Thread(target=self._run, daemon=True, name=f"sim-{head.name}").start()

    def _read(self) -> tuple[float, float | None]:
        def r(h):
            return round(round(((h.sdk_sign * h.pan() + 180.0) % 360.0 - 180.0) / STEP_DEG) * STEP_DEG, 1)
        return r(self.head), None if self.tilt is None else r(self.tilt)

    def _st(self):
        units = [h for h in (self.head, self.tilt) if h is not None]
        return SimpleNamespace(pose=SimpleNamespace(pan_deg=self._shown[0], tilt_deg=self._shown[1]),
                               layout=self._layout, modules_responding=None if self.tilt is None else self.tilt.on,
                               is_moving=any(abs(h.motor_dps()) > 0.01 for h in units), battery_percent=80.0,
                               activity=SimpleNamespace(name="IDLE"))

    def joystick(self, *, pan: float = 0.0, tilt: float = 0.0) -> None:
        with self._gate:
            r = self.head.rng
            took = r.triangular(CALL_S[0], CALL_S[2], CALL_S[1])
            reach = max(0.01, REACH_S + r.random() * (took - CALL_MED_S))
            if self.head.radio is not None:
                self.head.radio.acquire()
            try:
                out = time.time()
                if not self.is_connected:
                    raise SimError("not_connected", f"{self.head.name} is not connected")
                brake = not pan and not tilt
                self.head.command(pan, reach, brake)
                if self.tilt is not None:
                    self.tilt.command(tilt, reach + TILT_LATE_S, brake)
                if pan or tilt:
                    self._drive_t = out
                time.sleep(max(0.0, out + took - time.time()))
            finally:
                if self.head.radio is not None:
                    self.head.radio.release()
            if not self.is_connected:
                raise SimError("dropped", f"{self.head.name} did not answer")
            self.calls.append((out, time.time(), pan))

    def stop(self, *, settle: float = 2.0) -> None:
        if self.is_connected:
            self.head.command(0.0, REACH_S, True)
            if self.tilt is not None:
                self.tilt.command(0.0, REACH_S + TILT_LATE_S, True)

    def poll_position(self, *, every: float | None = 0.25) -> None:
        self._poll_s = every

    def disconnect(self) -> None:
        self.is_connected = False
        self.head.device = None
        if self.tilt is not None:
            self.tilt.device = None

    def drop(self) -> None:
        if self.is_connected:
            self.disconnect()
            self.connection_changes.emit(False)

    def _run(self) -> None:
        while self.is_connected:
            time.sleep(0.005)
            now, emit = time.time(), False
            if self.head.silent:
                self._pending.clear()
                continue
            gap = READ_GAP_S if now - self._drive_t < 0.4 else self._poll_s
            if gap and now >= self._next_pose:
                self._next_pose = now + self.head.rng.uniform(0.95, 1.2) * gap
                self._pending.append((now + self.head.rng.uniform(*READ_AGE_S), self._read()))
            while self._pending and self._pending[0][0] <= now:
                self._shown, emit = self._pending.pop(0)[1], True
                self._next_status = min(self._next_status, now + 0.1)
            if now >= self._next_status:
                self._next_status, emit = now + STATUS_GAP_S, True
            if emit and self.is_connected:
                self.status = self._st()
                self.status_updates.emit(self.status)


class SimSDK:
    """Stands in for the `edelkrone` module, in this program."""

    def __init__(self, heads: list[SimHead], connect_s: float = 0.2):
        self.heads, self.connect_s = heads, connect_s

    def discover(self, *, seconds: float = 8.0, transport=None):
        time.sleep(min(seconds, 0.2))
        return [SimpleNamespace(name="HeadONE V2", mac=h.mac, signal=-55, layout=SimpleNamespace(name="NONE"), modules=[],
                                recognised=True) for h in self.heads if h.on and h.device is None]

    def connect(self, name=None, mac=None, *, with_modules=None, timeout: float = 20.0, transport=None):
        time.sleep(self.connect_s)
        h = next((h for h in self.heads if h.mac == mac and h.on), None)
        if h is None:
            raise SimError("not_found", f"{mac} was not seen")
        if h.device is not None:
            raise SimError("timed_out", f"{mac} is connected to something else")
        t = None
        if with_modules:
            t = next((t for t in self.heads if t.mac == with_modules[0] and t.on and t.device is None), None)
            if t is None:
                raise SimError("not_found", "modules were not seen")
            if t.sdk_sign < 0 < h.sdk_sign:     # the upright one becomes the pan unit
                h, t = t, h
        h.device = SimDevice(h, t)
        if t is not None:
            t.device = h.device
        return h.device
