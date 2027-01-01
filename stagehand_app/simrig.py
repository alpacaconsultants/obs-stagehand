"""For the tests: the rig on a simulated pan and tilt head and lens in this program, no room and no OBS."""
from __future__ import annotations

import time
from pathlib import Path

from app_base.rig import Rig
from app_base.simlens import SimLens
from app_base.simlink import SIM_ZOOM
from smart_tracker.zoom import PluginInfo

from . import simradio
from .response import Safe


class Sim(simradio.SDK):
    url = None

    def __init__(self, seed: int = 1, of: "Sim | None" = None):
        """of: the same head and lens as that one's, for a program started again."""
        self.pan, self.tilt, self.head = (of.pan, of.tilt, of.head) if of else simradio.pair(seed)
        self.lens = lens = of.lens if of else SimLens()
        super().__init__(simradio.here(self.head))

        class Zoom:
            name, speeds, shortest_move = "lens", ((2.1, 0.5), (3.0, 1.0)), 1.12
            rate, stop, status = lens.rate, lens.stop, lens.status
        self._info = PluginInfo("lens", SIM_ZOOM, Path("lens"), Zoom)
        for k in ("rate", "stop", "status"):
            setattr(Zoom, k, staticmethod(getattr(lens, k)))

    def zoom_plugin(self):
        return self._info

    def truth(self) -> tuple[float, float, float]:
        """Where the camera really looks: right +, up +, magnification."""
        return -self.pan.pan(), self.tilt.pan(), self.lens.x()


def make(folder: Path, seed: int = 1) -> tuple[Rig, Sim]:
    """A new one, its head and zoom chosen."""
    return start(folder / "app.json", seed, new=True)


def start(path: Path, seed: int = 1, new: bool = False, of: Sim | None = None) -> tuple[Rig, Sim]:
    """As the program starts with this saved file."""
    sim = Sim(seed, of)
    rig = Rig(["A"], path, sim=sim, name="test", joined=True, safe=Safe)
    if new:
        rig.use_head("A", "join")
        rig.use_zoom("lens")
    t = time.time()
    while rig.sides["A"].state != "on" or rig.zoom.x_now() is None:
        if time.time() - t > 12:
            raise RuntimeError(f"no simulated head: {rig.sides['A'].msg}")
        time.sleep(0.05)
    return rig, sim
