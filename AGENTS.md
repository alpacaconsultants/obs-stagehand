# Stagehand (OBS Stagehand): notes for coding agents

An automatic camera crew for OBS and edelkrone: change the scene in OBS, and a pan and tilt head (two edelkrone HeadONEs) and the zoom go to that scene's
shot. A cover in OBS hides the way. `./stagehand` is the command, `README.md` the start, `stagehand_app/README.md` the manual,
`stagehand_app/REAL-HEAD.md` the first run with a real head. macOS only.

## The rule

**The head moves, with a camera on it. Never move a real head without its owner beside it.** `./stagehand start` without `--sim` connects to the
real head, and from then on every scene change in OBS moves it. So does starting a teleprompter script. For your own work use `--sim`. It still talks to the
OBS that runs on this Mac: ask before you change anything there.

## Commands

Run them in this folder. The first one makes `.stagehand-env` (Python 3.11 to 3.13).

| Command | Does | Moves the head |
| --- | --- | --- |
| `./stagehand start [--sim] [--no-browser] [--port N]` | Starts the program and its panel (`http://127.0.0.1:8797`); it stays in the foreground, Ctrl-C ends it. `--sim`: a simulated head, zoom and camera (the simulated room is on port 8798) | not by itself; scene changes do |
| `./stagehand status [--json]` | What is connected and what it is doing | no |
| `./stagehand stop` | Stops head and zoom; the program goes on | stops it |
| `./stagehand check [FILE ...]` | Are the teleprompter scripts right? Works without the program | no |
| `./stagehand uncover` | Takes every cover off in OBS, after a crash | no |

`status`, `stop` and `check` take `--port N` too. Exit codes: 0 ok, 1 refused or wrong, 2 usage, 3 not running. `GET /state` is what the panel shows; reading it changes nothing.

## Using it for someone, and teleprompter scripts

The skill `.claude/skills/stagehand/SKILL.md`: what to read, the calls that change something, what to ask first and what only a person can do. Asked for a script? `teleprompter.md` beside it:
write one JSON file into `teleprompter/` and check it with `./stagehand check FILE`. The format is also in `stagehand_app/README.md`, "Teleprompter scripts". Start a script only when asked: that moves the camera.

## Map

| Where | What |
| --- | --- |
| `stagehand_app/__main__.py` | the command |
| `stagehand_app/director.py` | what happens on a scene change, saving a shot, Stop, Line up; the panel's API |
| `stagehand_app/obslink.py`, `covers.py` | the connection to OBS; the cover sources, up in every scene that is off air |
| `stagehand_app/motion.py`, `slots.py` | head and zoom to a shot by the SDK's stored poses (`poses.move_to`); which of the head's 12 slots holds which shot |
| `stagehand_app/response.py`, `zones.py` | driving by hand inside the safe zone; the safe zone per camera and head |
| `stagehand_app/cameras.py`, `stream.py`, `phone.py` | the camera: plugged in, an MJPEG address (it may hold a password: never in `/state`, a message or a log), a phone |
| `stagehand_app/drawn.py`, `web/cover.html` | where the drawn camera of the animation points; the animation |
| `stagehand_app/prompter.py`, `web/teleprompter.*` | the teleprompter: the server holds the open script and its place |
| `stagehand_app/web/index.html`, `web/panel.*` | the panel, a dock in OBS and a remote on a phone; no build step; which step it shows follows from `/state` |
| `stagehand_app/headcheck.py` | the check with a real head, for a person beside it |
| `stagehand_app/simroom.py`, `simradio.py`, `simrig.py` | the simulated room; the simulated radio under the real SDK; the rig for the tests |
| `app_base/` | the base: heads and driving (`rig.py`), the page's server (`server.py`), start / status / stop (`cli.py`), the simulated room |
| `shared/` | shared code of an earlier project: the head driver (`head_plugins/edelkrone.py`), safe zone, stick, zoom plugins, camera inputs, the page's style |
| `examples/zoom_plugins/` | `template.py`: copy it to add a camera's zoom; its docstring is the contract. `panasonic_fz_esp32_bridge.py`: an example, and what `--sim` zooms with |

Saved here, never committed: `stagehand.json` (OBS's password, the head's addresses), `stagehand-stills/`; with `--sim` their own `-sim` ones.

## Tests

`.stagehand-env/bin/python -m stagehand_app.tests` (about five minutes; no hardware, no OBS). With the name of a part (`motion`, `director`, `safezone`, `covered`,
`camera`, `change`, `prompter`, `older`) only that one. The simulated heads run in real time, so a busy Mac can make a test fail.
