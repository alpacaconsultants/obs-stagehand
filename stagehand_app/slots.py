"""Which of the head's own stored poses is which place.

A head keeps 12 poses (the SDK's slots 0 to 11), until it is switched off. The shots themselves are kept on the Mac; here they
are put into the head. A slot goes by the place it holds, not by a scene: two scenes with the same shot share one, and after Line
up, Remove or a change of collection the places wanted are simply others. A pose that nobody wants any more stays where it is
until its slot is needed: the head deletes a slot only with all after it, and a move goes straight to its pose, never through
others (chain=False).

What was put in is remembered (rig.app["poses"], saved with the rig), and read back after each connection. None of it there any
more: the head was switched off since, and its angles may count from somewhere else.

Angles here are the SDK's: (pan, tilt), pan not wrapped. Only the mover's thread calls these (motion.py)."""
from __future__ import annotations

import time

SLOTS = 12
SAME_DEG = 0.02             # the SDK keeps thousandths, and calls a pose stored within 0.01


def same(a, b) -> bool:
    return all(abs(x - y) <= SAME_DEG for x, y in zip(a, b))


class Slots:
    def __init__(self, app: dict, save, say):
        self.app, self.save, self.say = app, save, say
        app.setdefault("poses", {"head": "", "held": {}})
        self.used: dict[tuple, float] = {}      # when a place was last gone to

    @property
    def held(self) -> dict[int, tuple[float, float]]:
        return {int(k): tuple(v) for k, v in self.app["poses"]["held"].items()}

    def _keep(self, held: dict) -> None:
        self.app["poses"] = {**self.app["poses"], "held": {str(k): list(v) for k, v in sorted(held.items())}}
        self.save()

    def check(self, dev, head: str) -> bool:
        """Just connected: what is there? -> has the head lost its poses since (was it switched off)?"""
        if self.app["poses"]["head"] != head:           # another head: nothing is known of its slots
            self.app["poses"] = {"head": head, "held": {}}
        was, held = self.held, {}
        for slot in dev.poses.stored:
            if slot in was:
                p = dev.poses.read(slot)
                if p is not None and p.pan_deg is not None and p.tilt_deg is not None and same((p.pan_deg, p.tilt_deg), was[slot]):
                    held[slot] = was[slot]
        self._keep(held)
        return bool(was) and not held

    def find(self, at) -> int | None:
        return next((s for s, p in self.held.items() if same(p, at)), None)

    def chosen(self, wanted) -> list:
        """The places that should be in the head: with more than it has slots, those last gone to, then the first ones."""
        return sorted(dict.fromkeys(wanted), key=lambda w: -self.used.get(w, 0.0))[:SLOTS]

    def _free(self, wanted) -> int:
        """A slot for a new pose: an empty one, one that nobody wants, else the one not gone to for longest."""
        held, keep = self.held, self.chosen(wanted)
        empty = [s for s in range(SLOTS) if s not in held]
        old = sorted(held, key=lambda s: self.used.get(held[s], 0.0))
        return (empty or [s for s in old if not any(same(held[s], w) for w in keep)] or old)[0]

    def put(self, dev, at, wanted) -> int | None:
        """The slot that holds this place, stored now if there is none. Moves nothing."""
        slot = self.find(at)
        if slot is None:
            slot = self._free(wanted)
            self.lose(slot)
            if not dev.poses.store_at(slot, pan_deg=at[0], tilt_deg=at[1]):
                return None
            self._keep({**self.held, slot: at})
        return slot

    def here(self, dev, wanted) -> tuple[float, float] | None:
        """Stores where the head stands. -> the place, as the head has it."""
        slot = self._free(wanted)
        self.lose(slot)
        if not dev.poses.store(slot):
            return None
        p = dev.poses.read(slot)
        if p is None or p.pan_deg is None or p.tilt_deg is None:
            return None
        at = (round(p.pan_deg, 2), round(p.tilt_deg, 2))
        self._keep({**self.held, slot: at})
        self.used[at] = time.time()
        return at

    def lose(self, slot: int) -> None:
        """It does not hold what we thought."""
        self._keep({s: p for s, p in self.held.items() if s != slot})

    def missing(self, wanted) -> list:
        return [w for w in self.chosen(wanted) if self.find(w) is None]
