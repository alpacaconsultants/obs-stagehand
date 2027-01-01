"""The head and the zoom to a shot, together.

The head goes by the SDK's own stored poses: the shot is in one of its slots (slots.py), and poses.move_to(slot, chain=False,
style=MoveStyle(...)) takes it straight there, never through other scenes' poses. The head plans that move itself, and the SDK
says whether it arrived (within 0.25 degrees). What it documents besides, and what is done here:

  "within approximately 3 degrees the device may not start"     so small a way goes with move.to(), its call for coordinates
  a move starts 0.6 to 1.8 s after the command, but move_to()   a "did not move" is believed only when the head has not started
  waits 1 s for that                                            by then either
  a new move while one runs: the head stops, does not take it   the running one is stopped first, then the new one goes
  a move goes on to its end without the connection              nobody can stop it then: the panel says so

Stop goes out from a thread of its own, so it never waits for a move: move.stop() puts itself ahead of whatever is waiting. A move
command that was just on its way behind it would start the head again: so it is repeated until that call has come back and the
head stands, for as long as a move sent before could still start.

The zoom of the Panasonic has two speeds and nothing in between: it runs at the slowest one that fits, in the middle of the
head's way; when the zoom needs longer than the head, the head is asked to take that long (MoveStyle's duration). It is stopped
ahead of the target by what it runs on, which is learned from every move.

By hand (arrows, stick) the head is driven by the joystick, inside the safe zone (response.py). Not while it makes a move of its
own: that is ended first."""
from __future__ import annotations

import math
import queue
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as LateError
from dataclasses import dataclass
from typing import Callable

import edelkrone

from .drawn import Drawn
from .response import wrap
from .slots import Slots
from .zones import SHOT_OUT_DEG, past

SPEED = 0.7                 # MoveStyle.speed: of the head's fastest; the panel's "Move speed"
EASE = 0.3                  # MoveStyle.acceleration: this share of the move to speed up, and to slow down
SHORT_DEG = 3.0             # so near the head may not start a planned move (the SDK's guide)
NEAR_DEG = 0.25             # there: the SDK's own measure for a head
LATE_S = 2.0                # a move sent so long ago has started, or never will (the guide: 0.6 to 1.8 s)
SEEN_S = 0.8                # the reading of where it stands comes every 0.25 s
AGAIN_S = 0.4               # told to stop again after so long, until it stands
STEP_WAIT_S = 6.0           # a small way with move.to(): 0.4 to 1.1 s for up to 5 degrees; then what is left is said
TOP_DPS = 32.0              # to guess, before the move, whether the head or the zoom needs longer: learned from the head's own plans
ZOOM_GIVE_UP_S = 25.0
HANGS_S = 45.0              # longer than all the asking and trying again around a move: see Mover.until
OUTSIDE = "This shot is outside the safe zone. The camera stays where it is."
LOST = "The connection to the head was lost on the way. The head finishes its move by itself: Stop cannot reach it."
ZOOM_LEAD_S, ZOOM_NEAR = 0.2, 0.05       # until learned; close enough (5 %, or half a step of the reading)
ZOOM_TRIES, ZOOM_REST_S, ZOOM_SHORTEST_S = 4, 0.35, 0.06


@dataclass
class Shot:
    """pan and tilt as the app shows them (pan 0 to 360, growing to the left); pan None: the head stays, only the zoom goes.
    turn: which whole turn of the head it is on, None = the one nearest to where it stands."""
    pan: float | None
    tilt: float | None
    zoom: float | None
    turn: int | None = None


def to_sdk(shot: dict) -> tuple[float, float]:
    """A shot with its turn -> (pan, tilt) as the SDK counts them (the driver turns the pan's sign round)."""
    return round(360.0 * shot["turn"] - shot["pan"], 3), round(shot["tilt"], 3)


def from_sdk(pan: float, tilt: float) -> dict:
    p = round(-pan % 360.0, 2) % 360.0
    return {"pan": p, "tilt": round(tilt, 2), "turn": round((pan + p) / 360.0)}


class Newer(Exception):
    """A newer shot, or Stop."""


class Mover:
    def __init__(self, rig, role: str = "A", say: Callable[[str], None] = print, speed: Callable[[], float] = lambda: SPEED,
                 wanted: Callable[[], list] = list, switched_off: Callable[[], None] = lambda: None):
        """wanted() -> the places [(pan, tilt) as the SDK counts] that should be in the head's slots, the most wanted first.
        switched_off(): the head has lost its poses."""
        self.rig, self.side, self.say, self.speed, self.wanted = rig, rig.sides[role], say, speed, wanted
        self.slots = Slots(rig.app, rig.save, say)
        self.lead = {1: ZOOM_LEAD_S, -1: ZOOM_LEAD_S}
        self.moving = False
        self.goal: Shot | None = None
        self.adrift = False                 # the connection was lost while the head made a move
        self.top = TOP_DPS
        self.switched_off = switched_off
        self.times: dict = {}               # of the last move, for the log and the check: guessed, planned, took
        self.until = 0.0                    # the way is over by then, whatever happens; later: something hangs
        self.drawn = Drawn(self._seen, lambda: self.rig.zoom)       # the animation's camera
        self._gen = 0
        self._done: Callable[[bool, str], None] | None = None
        self._asked: queue.SimpleQueue = queue.SimpleQueue()
        self._cond = threading.Condition()
        self._known = None                  # the connection whose slots were looked at
        self._on_way = 0                    # the way whose SDK calls are not back yet (its number)
        self._sent_t = 0.0                  # when a move last went out, at the latest
        self._started = True                # the head was seen moving since
        self._halts, self._halting, self._free = 0, False, True
        self._closed = False
        rig.router = lambda role, pan: self.holds       # by hand: not while the head makes a move of its own
        self._threads = [threading.Thread(target=t, daemon=True, name=n) for t, n in ((self._run, "mover"), (self._stopper, "mover-stop"))]

    def begin(self) -> "Mover":
        for t in self._threads:
            t.start()
        return self

    # -- from anywhere, never waiting --
    def go(self, shot: Shot, done: Callable[[bool, str], None]) -> None:
        """Go there; done(arrived, why not) is called once, unless a newer go(), cancel() or stop() came first."""
        with self._cond:
            was = self.moving
            self._gen += 1
            self.goal, self._done, self.moving = shot, done, True
            self.until = time.time() + 2 * HANGS_S      # until it is known how far it is
            if was:
                self._halt()
            self._cond.notify_all()

    def cancel(self) -> None:
        """Forget the way. The head and zoom are stopped when they were on it."""
        with self._cond:
            if self.moving:
                self.stop()

    def stop(self) -> None:
        """The head and the zoom stand, whatever moves them."""
        with self._cond:
            self.moving, self._done = False, None
            self._gen += 1
            self._halt()

    def lost(self) -> None:
        """The connection is gone. A head on its way goes on by itself; the SDK's call may take seconds more to notice."""
        with self._cond:
            if not (self.moving and self.goal.pan is not None):
                return
            self.adrift, self.moving = True, False
            self._gen += 1
            done, self._done = self._done, None
            self.drawn.drop()
            if self.rig.zoom is not None:
                self.rig.zoom.stop()
        done(False, LOST)

    def _halt(self) -> None:
        self._halts += 1
        self._halting, self._free = True, False
        self._cond.notify_all()
        self.drawn.drop()
        if self.rig.zoom is not None:
            self.rig.zoom.stop()

    def save_here(self, wanted) -> Future:
        """-> where the head stands, as (pan, tilt) in the SDK's numbers, now one of its poses; None: it did not take it."""
        return self._ask(lambda dev: self.slots.here(dev, wanted))

    def _ask(self, what) -> Future:
        f: Future = Future()
        self._asked.put((what, f))
        with self._cond:
            self._cond.notify_all()
        return f

    @property
    def holds(self) -> bool:
        """The head makes a move of its own, or is being stopped."""
        return not self._free or (self.moving and self.goal.pan is not None)

    def here(self) -> tuple[float, float] | None:
        """Where the head last said it is, as the SDK counts."""
        dev = self._dev()
        p = dev.status.pose if dev is not None else None
        return None if p is None or p.pan_deg is None or p.tilt_deg is None else (p.pan_deg, p.tilt_deg)

    def _seen(self) -> tuple[float, tuple[float, float]] | None:
        """The head's newest reading: (when it came, where)."""
        safe, h = self.side.safe, self.here()
        w = safe.last_reported() if safe is not None else None
        return None if w is None or h is None else (w.t, (h[0] + wrap(-w.pan - h[0]), w.tilt))

    def place(self, pan: float, tilt: float) -> tuple[float, float] | None:
        """The same as the SDK counts, on the turn nearest to where the head is; with a safe zone, on the one inside it."""
        now = self.here()
        if now is None:
            return None
        mid, zone = now[0], self.side.safe.zone if self.side.safe is not None else None
        if zone:
            right, left = zone["pan"]
            half = ((left - right) % 360.0) / 2
            mid += wrap(-right - half - mid)
        return round(mid + wrap(-pan - mid), 3), round(tilt, 3)

    def close(self) -> None:
        self.stop()
        with self._cond:
            self._cond.wait_for(lambda: not self._halting, 4.0)
            self._closed = True
            self._cond.notify_all()
        for t in self._threads:
            t.join(3.0)

    def _dev(self):
        """The SDK's device, while it is connected."""
        head = self.side.head
        return head.dev if head is not None and not head.lost else None

    # -- Stop: its own thread --
    def _stopper(self) -> None:
        seen = 0
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._closed or self._halts != seen)
                if self._closed and self._halts == seen:
                    return
                seen = self._halts
            try:
                self._halt_now(lambda: self._halts != seen)
            except Exception as e:  # noqa: BLE001 - the thread goes on
                self.say(f"stopping: {type(e).__name__}: {e}")
            if self.side.safe is not None:
                self.side.safe.response.forget()        # these angles were not the joystick's doing
            with self._cond:
                if self._halts == seen:
                    self._halting, self._free = False, True
                self._cond.notify_all()

    def _halt_now(self, again: Callable[[], bool]) -> None:
        """Until the head stands and no move can come any more. move.stop() sends its abort ahead of everything, and then goes on
        for a second or more (zeros, a reading): each one in a thread, so that the next abort need not wait for that."""
        while (dev := self._dev()) is not None and not again():
            stop, t = threading.Thread(target=dev.move.stop, kwargs={"settle": 0}, daemon=True, name="mover-abort"), time.time()
            stop.start()
            while not again():
                time.sleep(0.02)
                due = time.time() - t > AGAIN_S
                if self._on_way or dev.status.is_moving and not self._free:     # it may still send the move; or it brakes
                    if due and (dev.status.is_moving or not stop.is_alive()):
                        break
                    continue
                if self._free and self.side.safe is not None and self.side.safe.air_rate() != (0.0, 0.0):
                    return                              # by hand
                if dev.status.is_moving:
                    self._free = False
                    break                               # it started all the same
                if stop.is_alive():
                    continue
                self._free = True
                if self.moving or self._started or time.time() - self._sent_t > LATE_S:
                    return
                if due:
                    break

    # -- the SDK's calls that wait: one thread, one at a time --
    def _run(self) -> None:
        seen = 0
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._closed or not self._asked.empty() or (self.moving and self._gen != seen and not self._halting), 0.3)
                if self._closed:
                    return
                way = self.moving and self._gen != seen and not self._halting
                if way:
                    seen, shot = self._gen, self.goal
                    self._on_way = seen if shot.pan is not None else 0
            try:
                if way:
                    self._one(shot, seen)
                elif not self.holds:
                    self._between()
            except Exception as e:  # noqa: BLE001 - the thread goes on
                self.say(f"head: {type(e).__name__}: {e}")
                time.sleep(0.5)

    def _one(self, shot: Shot, gen: int) -> None:
        def newer() -> bool:
            return self._gen != gen
        try:
            ok, why = self._way(shot, newer)
        except Newer:
            ok, why = False, "newer"
        except edelkrone.Error as e:
            self.say(f"head: {e.reason}: {e}")
            gone = (dev := self._dev()) is None or not dev.is_connected
            if gone and self._sent_t and not newer():
                self.adrift = True
            ok, why = False, LOST if self.adrift else "The head did not answer. The camera stays where it is."
        except Exception as e:  # noqa: BLE001
            self.say(f"moving: {type(e).__name__}: {e}")
            ok, why = False, "The move failed."
        finally:
            with self._cond:
                self._on_way = 0
                self._cond.notify_all()
        if self.side.safe is not None:
            self.side.safe.response.forget()
        with self._cond:
            if newer():
                return
            self.moving, done, self._done = False, self._done, None
            if not ok and self._sent_t:
                self._halt()
            elif not ok and self.rig.zoom is not None:
                self.rig.zoom.stop()
            if ok:
                self.drawn.arrived()
        if done is not None:
            done(ok, why)

    def _between(self) -> None:
        """Nothing to go to: what was asked, else the next shot into its slot."""
        dev = self._ready()
        if not self._asked.empty():
            what, f = self._asked.get()
            try:
                f.set_result(what(dev) if dev is not None else None)
            except Exception as e:  # noqa: BLE001
                self.say(f"head: {e}")
                f.set_result(None)
        elif dev is not None and self.side.head.air_rate() == (0.0, 0.0):       # by hand: the radio is the joystick's
            wanted = self.wanted()
            todo = self.slots.missing(wanted)
            if todo:
                self.slots.put(dev, todo[0], wanted)

    def _ready(self):
        """The device, its slots looked at once after each connection."""
        dev = self._dev()
        if dev is not None and dev is not self._known:
            self.adrift = False
            pair = self.side.pair or {}
            if self.slots.check(dev, f"{pair.get('pan')}+{pair.get('tilt')}"):
                self.say("The head has lost its stored poses: it was switched off.")
                self.switched_off()
            self._known = dev
        return dev

    # -- one way --
    def _way(self, shot: Shot, newer: Callable[[], bool]) -> tuple[bool, str]:
        zoom, self._sent_t, self._started, self.times = self.rig.zoom, 0.0, True, {}
        dev = at = None
        far = 0.0
        if shot.pan is not None:
            dev = self._ready()
            now = self.here()
            if now is None:
                return False, "The head is not connected."
            if past(self.side.safe.zone, shot.pan, shot.tilt) > SHOT_OUT_DEG:
                return False, OUTSIDE
            at = self.place(shot.pan, shot.tilt) if shot.turn is None else to_sdk(vars(shot))
            far = max(abs(a - b) for a, b in zip(at, now))
        style, guess = edelkrone.MoveStyle(speed=self.speed(), acceleration=EASE), 0.0
        if far > SHORT_DEG:
            guess = far / (self.top * style.speed * (1 - EASE))
        x = zoom.x_now() if zoom is not None else None
        lens = _Lens(self, zoom, shot.zoom) if x is not None and shot.zoom else None
        if lens is not None and far > SHORT_DEG:
            need = lens.needs()
            if need > guess:
                guess, style = need, edelkrone.MoveStyle(duration=need, acceleration=EASE)
        self.times = {"far": far, "guess": guess, "timed": style.duration is not None}
        self._longest(guess, lens)
        with self._cond:
            if lens is not None and not newer():
                self.drawn.zoom_to(shot.zoom)
        t0, under_way, end, zoomed = time.time(), threading.Event(), threading.Event(), []
        if lens is not None:
            th = threading.Thread(target=lambda: zoomed.append(self._zoom(lens, dev, guess, under_way, end, newer)), daemon=True, name="mover-zoom")
            th.start()
        ok, why = True, ""
        try:
            if at is not None:
                ok, why = self._head(dev, at, far, style, guess, lens is None, under_way, newer)
        finally:
            if not ok:
                end.set()
            under_way.set()                 # there already, or it does not move: the zoom goes all the same
            if lens is not None:
                th.join()
        self.times["took"] = time.time() - t0
        if self.times.get("plan") and far > 4 * SHORT_DEG and style.duration is None:
            self.top = far / (self.times["plan"] * style.speed * (1 - EASE))
        if newer():
            raise Newer
        if ok and zoomed and not zoomed[0]:
            return False, "The zoom did not get there."
        return ok, why

    def _longest(self, T: float, lens: "_Lens | None") -> None:
        """How long the way can take at the very most: the head may be sent twice, the zoom may give up at the end."""
        self.until = time.time() + 2 * T + HANGS_S + (lens.give_up if lens is not None else 0.0)

    def _planned(self, dev) -> float | None:
        """How long the head plans to take, from the SDK."""
        try:
            T = dev.poses.estimated_duration()
        except edelkrone.Error:
            return None
        if T:
            self.times["plan"] = T
            self.drawn.plan(T)
        return T

    def _head(self, dev, at, far: float, style, guess: float, alone: bool, under_way: threading.Event, newer) -> tuple[bool, str]:
        miss = far
        for _ in range(2):              # a move the head did not take, or a slot that was empty: once more
            if far > SHORT_DEG:
                slot = self.slots.put(dev, at, self.wanted())
                if slot is None:
                    return False, "The head did not store the shot."
                if newer():
                    raise Newer
                self.slots.used[at] = self._sent_t = time.time()
                self._started = False
                watch = threading.Thread(target=self._watch, args=(dev, at, guess, alone, under_way, newer), daemon=True, name="mover-watch")
                watch.start()
                try:
                    out = self._wait_for(dev, lambda: dev.poses.move_to(slot, chain=False, style=style, timeout=max(60.0, 3 * guess)))
                finally:
                    self._sent_t = back = time.time()
                if newer():
                    raise Newer
                # checked: it says "arrived" too when it could not ask any more where the head is
                if out.is_success and self._there(dev, at, SEEN_S, newer):
                    return True, ""
                if not out.accepted and slot not in dev.poses.stored:
                    self.say(f"head: {out.reason}")
                    self.slots.lose(slot)               # empty: stored again, once
                    continue
                # move_to() gives a move 1 s to start; the head may take 1.8
                while out.accepted and not self._started and time.time() - back < LATE_S - 1.0:
                    if newer():
                        raise Newer
                    time.sleep(0.02)
                if dev.status.is_moving:
                    self._wait_for(dev, dev.move.wait_until_idle)
                if newer():
                    raise Newer
                if self._there(dev, at, SEEN_S, newer):
                    return True, ""
                if out.reason:
                    self.say(f"head: {out.reason}")
            miss = self._miss(dev, at)
            if NEAR_DEG < miss <= SHORT_DEG:
                self._sent_t, self._started = time.time(), True
                dev.move.to(pan_deg=at[0], tilt_deg=at[1])
                self._leaves(at, 0.35 + 0.15 * miss, newer)
                under_way.set()
                self._there(dev, at, STEP_WAIT_S, newer)
                miss = self._miss(dev, at)
            if miss <= NEAR_DEG:
                return True, ""
            far = miss
            if dev.status.is_moving:
                break
        return False, f"The head did not get there: {miss:.1f}\u00b0 beside the shot."

    @staticmethod
    def _wait_for(dev, call):
        """The SDK's answer to a call that waits for the end of a move. Without the connection it may go on waiting for a minute, and
        the next shot with it, though the head is back long since: then it is left alone."""
        f: Future = Future()

        def run():
            try:
                f.set_result(call())
            except BaseException as e:  # noqa: BLE001 - it is raised where it is waited for
                f.set_exception(e)
        threading.Thread(target=run, daemon=True, name="mover-call").start()
        while True:
            try:
                return f.result(0.1)
            except LateError:
                if f.done():
                    return f.result()
                if not dev.is_connected:
                    dev.refresh()           # raises, with the SDK's reason

    @staticmethod
    def _miss(dev, at) -> float:
        """By the head's latest reading (the driver has the SDK ask for it all the time)."""
        p = dev.status.pose
        return max(abs(p.pan_deg - at[0]), abs(p.tilt_deg - at[1]))

    def _there(self, dev, at, longest: float, newer) -> bool:
        """Does it stand there? Waits so long for that."""
        t = time.time()
        while dev.status.is_moving or self._miss(dev, at) > NEAR_DEG:
            if newer():
                raise Newer
            if not dev.is_connected:
                dev.refresh()               # raises, with the SDK's reason
            if time.time() - t > longest:
                return False
            time.sleep(0.02)
        if newer():
            raise Newer
        return True

    def _leaves(self, at, T: float, newer) -> None:
        with self._cond:                    # not after a Stop
            if not newer():
                self.drawn.leave(at, T, EASE)

    def _watch(self, dev, at, guess: float, alone: bool, under_way: threading.Event, newer) -> None:
        """Says when the head has started. alone: no zoom goes along, which would ask for the head's plan."""
        while not under_way.is_set() and not newer():
            if dev.status.is_moving:
                self._started = True
                self._leaves(at, guess, newer)
                under_way.set()
                if alone:
                    self._planned(dev)
                return
            time.sleep(0.02)

    def _zoom(self, lens: "_Lens", dev, guess: float, under_way: threading.Event, end: threading.Event, newer) -> bool:
        """The zoom's part, from when the head starts."""
        under_way.wait()
        if newer() or end.is_set():
            return False
        t0, T = time.time(), guess
        if dev is not None and guess > 0.0 and dev.status.is_moving:
            T = self._planned(dev) or guess
            self._longest(T, lens)
        lens.plan(T)
        while not newer() and not end.is_set() and time.time() - t0 < lens.give_up:
            with self._cond:                # Stop stops the zoom after this, never in between
                if newer():
                    break
                if lens.step(time.time() - t0):
                    return True
            time.sleep(0.02)
        return False


class _Lens:
    """The zoom's part of one way."""

    def __init__(self, mover: Mover, zoom, x: float):
        self.m, self.z, self.goal = mover, zoom, math.log(x)
        self.speeds = sorted((math.log(s), r) for s, r in mover.rig.zoom_speeds) or [(math.log(2.0), 0.5)]
        self.begin, self.dir, self.speed, self.tries = 0.0, 0, self.speeds[0], 0
        self.off_t = 0.0        # when it was told to stop
        self.until = 0.0        # a correction runs until then
        self.done = False
        self.give_up = max(ZOOM_GIVE_UP_S, 3 * abs(self._off() or 0.0) / self.speeds[0][0])

    def _off(self) -> float | None:
        x = self.z.x_now()
        return None if x is None else self.goal - math.log(x)

    def near(self) -> float:
        return max(ZOOM_NEAR, 0.055 / math.exp(self.goal))

    def needs(self) -> float:
        """How long it takes at the fastest."""
        off = self._off() or 0.0
        return 0.0 if abs(off) <= self.near() else abs(off) / self.speeds[-1][0] + 0.3

    def plan(self, T: float) -> None:
        """T: how long the head takes."""
        off = self._off() or 0.0
        if self.z.moving:                   # still on an earlier way: it stands first, then goes from where it is
            self.z.stop()
            self.off_t, self.tries = time.time(), -1
        elif abs(off) <= self.near():
            self.done = True
            return
        self.speed = next((s for s in self.speeds if abs(off) / s[0] + 0.3 <= T), self.speeds[0] if T < 0.1 else self.speeds[-1])
        need = abs(off) / self.speed[0] + 0.3
        self.begin = 0.0 if self.off_t else max(0.0, (T - need) / 2)
        self.dir = 1 if off > 0 else -1

    def step(self, t: float) -> bool:
        """-> is it there, and still?"""
        if self.done or self.z.fault:       # a zoom that says nothing is not waited for
            return True
        if t < self.begin:
            return False
        now, off = time.time(), self._off()
        if off is None:
            return True
        if self.off_t:                      # stopping: where did it come to rest?
            if now - self.off_t < ZOOM_REST_S + self.m.lead[self.dir]:
                return False
            past = -off * self.dir          # + = ran too far: stop earlier next time
            if self.tries == 0:
                self.m.lead[self.dir] = max(0.05, min(0.6, self.m.lead[self.dir] + 0.6 * past / self.speed[0]))
            self.tries += 1
            if abs(off) <= self.near() or self.tries >= ZOOM_TRIES:
                self.done = True
                return True
            self.off_t, self.dir = 0.0, 1 if off > 0 else -1
            if self.tries:                  # a small rest: for as long as it takes at the slow speed
                self.speed = self.speeds[0]
                self.until = now + max(ZOOM_SHORTEST_S, abs(off) / self.speed[0])
        seen_t = self.z.hist[-1][0]
        if self.z.moving:
            off -= self.dir * self.speed[0] * min(0.3, now - seen_t)
        if now >= self.until if self.tries else off * self.dir <= self.speed[0] * self.m.lead[self.dir]:
            self.z.stop()
            self.off_t = now
        else:
            self.z.rate(self.dir * self.speed[1])
        return False
