"""./stagehand start [--sim], status, stop; check [FILE ...] (teleprompter scripts); uncover (takes every cover
off when the program could not do it itself)."""
import sys
from pathlib import Path

from app_base.cli import ROOT, App, run

from .response import Safe
from .zones import keep_old


def link(url):
    from .simroom import Room
    return Room(url)


def make(rig):
    from .director import Director
    d = Director(rig, getattr(rig, "port", 8797))
    return d.state, d.routes, d.close


if sys.argv[1:2] == ["uncover"]:
    from .covers import uncover_all
    sys.exit(uncover_all())
if sys.argv[1:2] == ["check"]:
    from .prompter import check
    sys.exit(check(sys.argv[2:], ROOT))
for f in ("stagehand.json", "stagehand-sim.json"):
    keep_old(ROOT / f)
sys.exit(run(App(name="Stagehand", command="./stagehand", file="stagehand", roles=["A"], port=8797, room_port=8798,
                 web=Path(__file__).resolve().parent / "web", make=make, joined=True, safe=Safe, room="stagehand_app.simroom", link=link, host="0.0.0.0")))
