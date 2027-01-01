"""The check with the real head, for a person who stands beside it: does it reach its shots by its stored poses?

    .stagehand-env/bin/python -m stagehand_app.headcheck            the head and safe zone saved by ./stagehand (end that first)
    .stagehand-env/bin/python -m stagehand_app.headcheck --sim      try it on a simulated head

It asks before each part, and nothing moves without a "yes". Ctrl-C stops the head at any time and ends it. Pan and tilt only:
the zoom is left alone. Its places are stored in the head's slots, as Stagehand does. Nothing else is saved but the log,
logs/headcheck-<time>.csv."""
from __future__ import annotations

import argparse
import csv
import json
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from app_base.cli import ROOT
from app_base.rig import Rig
from app_base.server import port_free

from .motion import SPEED, Mover, Shot
from .response import Safe, wrap
from .zones import Zones

PORT = 8797             # ./stagehand: it holds the head while it runs
SMALL_DEG, TINY_DEG, STOP_DEG = 5.0, 2.0, 15.0
START_S = 6.0           # so long it may take until it turns


class Check:
    def __init__(self, rig: Rig, log):
        self.rig, self.side, self.out, self.n = rig, rig.sides["A"], csv.writer(log), 0
        self.was_off = False
        self.mover = Mover(rig, say=print, speed=lambda: rig.app.get("move_speed") or SPEED, switched_off=self._off).begin()
        rig.on_stop = lambda why: self.mover.stop()
        rig.on_head = lambda role, head: head or self.mover.lost()
        self.log = log
        self.out.writerow(["move", "what", "target_pan", "target_tilt", "rest_pan", "rest_tilt", "miss_pan", "miss_tilt", "seconds",
                           "arrived", "why"])

    def _off(self) -> None:
        self.was_off = True

    def rest(self):
        w = self.side.safe.wait_rest(5.0) if self.side.safe is not None else None
        if w is None:
            raise RuntimeError("the head does not say where it stands")
        return w

    def row(self, what: str, shot: Shot, t: float, ok, why: str) -> None:
        time.sleep(0.6)
        w, self.n = self.rest(), self.n + 1
        dp, dt = wrap(w.pan - shot.pan), w.tilt - shot.tilt
        self.out.writerow([self.n, what, f"{shot.pan:.1f}", f"{shot.tilt:.1f}", f"{w.pan:.1f}", f"{w.tilt:.1f}", f"{dp:+.1f}", f"{dt:+.1f}",
                           f"{t:.1f}", ok, why])
        self.log.flush()
        print(f"  {what}: target {shot.pan:.1f} / {shot.tilt:.1f}, stands at {w.pan:.1f} / {w.tilt:.1f}, miss {dp:+.1f} / {dt:+.1f}, "
              f"{t:.1f} s{'' if ok else '  ' + why}", flush=True)

    def go(self, what: str, shot: Shot) -> bool:
        end, got = threading.Event(), []
        t = time.time()
        self.mover.go(shot, lambda ok, why: (got.append((ok, why)), end.set()))
        end.wait(60.0)
        t = time.time() - t
        ok, why = got[0] if got else (False, "no answer in 60 s")
        if not got:
            self.rig.stop("no answer")
        self.row(what, shot, t, ok, why)
        return ok

    def aside(self, deg: float) -> Shot:
        """So far to the side with more room, the tilt as it is."""
        w = self.rest()
        right, left = self.side.room(w.pan)
        if max(right, left) < deg + 1.0:
            raise RuntimeError(f"there is no room to turn {deg:g} degrees inside the safe zone")
        return Shot((w.pan + (deg if left > right else -deg)) % 360.0, w.tilt, None)

    def on_way(self, shot: Shot) -> bool:
        """Sends it there. -> does it turn?"""
        self.mover.go(shot, lambda ok, why: None)
        t, dev = time.time(), self.side.head.dev
        while time.time() - t < START_S:
            if dev.status.is_moving and (self.mover.times.get("far") or 0) > 0:
                time.sleep(0.4)
                return True
            time.sleep(0.02)
        print("  It did not start to turn.")
        return False

    def stopped(self) -> None:
        """Stop on the way, as the red button does it."""
        shot, t = self.aside(STOP_DEG), time.time()
        self.on_way(shot)
        t1, at = time.time(), self.mover.here()[0]
        self.rig.stop("Stop on the way")
        still, last = t1, at
        while time.time() - still < 1.0 and time.time() - t1 < 6.0:
            now = (self.mover.here() or (last,))[0]
            if abs(now - last) > 0.05:
                still, last = time.time(), now
            time.sleep(0.02)
        print(f"  The last angle that changed came {still - t1:.1f} s after Stop, {abs(last - at):.1f} deg on (the reading before it may be 0.3 s old)")
        self.row("stopped on the way (not at the target: right)", shot, time.time() - t, False, "Stop")

    def newer(self) -> bool:
        """Sent aside, and on the way there back to where it was: as a scene change during a move."""
        w = self.rest()
        home = Shot(w.pan, w.tilt, None)
        self.on_way(self.aside(STOP_DEG))
        return self.go("changed on the way", home)


def ask(what: str) -> bool:
    print(f"\n{what}\nA hand near the camera. Ctrl-C stops it. Type yes to start: ", end="", flush=True)
    line = sys.stdin.readline()
    if line.strip().lower() == "yes":
        return True
    print("Not done.")
    return False


def shots_of(saved: dict, names: list[str]) -> list[tuple[str, Shot]]:
    have = {s["name"]: Shot(s["pan"], s["tilt"], None) for s in ((saved.get("app") or {}).get("shots") or {}).values()}
    missing = [n for n in names if n not in have]
    if missing:
        raise RuntimeError(f"no saved shot named {', '.join(missing)}. There are: {', '.join(have) or 'none'} (--shots A B)")
    return [(n, have[n]) for n in names]


def open_rig(folder: Path, names: list[str], sim: bool) -> tuple[Rig, list[tuple[str, Shot]]]:
    if sim:
        from .simrig import make
        rig = make(folder)[0]
        rig.use_zoom(None)
        return rig, [(names[0], Shot(355.5, 9.5, None)), (names[1], Shot(0.0, 0.0, None))]
    if not port_free(PORT):
        raise RuntimeError("Stagehand is running and holds the head: end it first (Ctrl-C in its window)")
    saved = json.loads((ROOT / "stagehand.json").read_text())
    if not (saved.get("heads") or {}).get("A", {}).get("pair"):
        raise RuntimeError("no head is saved: connect it in Stagehand first")
    shots = shots_of(saved, names)
    (folder / "check.json").write_text(json.dumps({"heads": saved["heads"], "app": {k: saved["app"].get(k) or {} for k in ("camera", "zones", "poses", "move_speed") if saved["app"].get(k)}}))       # a copy: the saved file stays as it is
    rig = Rig(["A"], folder / "check.json", name="headcheck", joined=True, safe=Safe)
    zones = Zones(rig)
    if not zones.answered:
        rig.close()
        raise RuntimeError("the safe zone question is not answered: do that in Stagehand first")
    t = time.time()
    while rig.sides["A"].state != "on":
        if time.time() - t > 60:
            rig.close()
            raise RuntimeError(f"the head did not connect. {rig.sides['A'].msg}")
        time.sleep(0.1)
    return rig, shots


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m stagehand_app.headcheck", description=__doc__.split("\n")[0])
    ap.add_argument("--shots", nargs=2, default=["Wide", "Product"], metavar="NAME", help="the two saved shots to go between")
    ap.add_argument("--times", type=int, default=10, help="how many moves between them")
    ap.add_argument("--sim", action="store_true", help="a simulated head")
    a = ap.parse_args()

    def end(*_):
        raise KeyboardInterrupt
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)        # closing the window ends it as Ctrl-C does: the head stops
    for s in signals:
        signal.signal(s, end)
    rig = check = None
    log = ROOT / "logs" / f"headcheck-{time.strftime('%Y%m%d-%H%M%S')}{'-sim' if a.sim else ''}.csv"
    log.parent.mkdir(exist_ok=True)
    try:
        rig, shots = open_rig(Path(tempfile.mkdtemp()), a.shots, a.sim)
        with log.open("w", newline="") as f:
            check = Check(rig, f)
            w, s = check.rest(), check.side
            print(f"\nThe head stands at pan {w.pan:.1f}, tilt {w.tilt:.1f}. " + (
                f"Safe zone: pan {s.range[0]} (right) to {s.range[1]} (left), tilt {s.tilt_range[0]} to {s.tilt_range[1]}."
                if s.range else "No safe zone: no limits."))
            for n, q in shots:
                print(f"  {n}: pan {q.pan:.1f}, tilt {q.tilt:.1f}")
            time.sleep(1.0)
            if check.was_off:
                print("THE HEAD HAS LOST ITS STORED POSES: it seems to have been switched off.")
            print("Was the head switched off since these were saved? Then its angles may count from somewhere else: "
                  "Line up in Stagehand first.")
            if not ask(f"1. One small move: {SMALL_DEG:g} degrees to the side."):
                return 0
            if not check.go("small move", check.aside(SMALL_DEG)):
                print("It did not arrive: the check ends here.")
                return 1
            if not ask(f"2. A tiny one: {TINY_DEG:g} degrees. A stored pose this near may not start, so it goes with move.to()."):
                return 0
            check.go("tiny move", check.aside(TINY_DEG))
            if not ask(f"3. It starts to turn {STOP_DEG:g} degrees, and Stop is pressed on the way."):
                return 0
            check.stopped()
            if not ask(f"4. It starts to turn {STOP_DEG:g} degrees, and on the way it is sent back. Did it stand at once after Stop?"):
                return 0
            check.newer()
            if not ask(f"5. {a.times} moves between {shots[0][0]} and {shots[1][0]}."):
                return 0
            good = 0
            for i in range(max(0, a.times)):
                good += check.go(*shots[i % 2])
            print(f"\n{good} of {a.times} arrived.")
            return int(good != a.times)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (RuntimeError, OSError, ValueError) as e:
        print(f"Not possible: {e}", file=sys.stderr)
        return 1
    finally:
        for s in signals:       # a second Ctrl-C does not cut the stop short
            signal.signal(s, signal.SIG_IGN)
        if rig is not None:
            rig.stop("the check ends")
            if check is not None:
                check.mover.close()
                print(f"Log: {log}")
            rig.close()


if __name__ == "__main__":
    raise SystemExit(main())
