"""The teleprompter: a script is one JSON file in the folder teleprompter/ (the format: README.md, "Teleprompter scripts"),
read out from web/teleprompter.html while the camera changes by itself.

The script that is open, where it is and whether it plays are kept here, not in the page: every device shows the same, and
a camera change happens once however many are open. A change is Director.show, as if the scene were pressed in the panel.

Next enters the part after this one, and its camera change with it. Back only shows the part before: it pauses, and the camera
stays (the page then offers to change it). Auto-play goes on by itself; it pauses when no page has asked for a while, at Stop
and at Back.

Back to start ("again") ends the take: the start page, and OBS goes to the scene the script starts from; while OBS records, only
once the question about that is answered (`_way` waits for it). Stop only stops the camera and pauses; it asks nothing.

Beginning a script while OBS doesn't record asks first, and so do the end and Back to start while it records (`ask`). What OBS records is
only ever what OBS says (`rec`): an answer to StartRecord or StopRecord is no proof. Nothing else here starts or stops a recording.

    ./stagehand check [FILE ...]      says in one line per file what is wrong with it"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response

from .obslink import ObsError
from .phone import on_mac, qr_svg

FOLDER = "teleprompter"
TUTORIAL = "https://youtu.be/PS-hAOnVvqY"       # the panel's link too (web/index.html)
KEYS = ("say", "do", "camera", "seconds")
SPEED, SLOWEST, FASTEST = 140, 60, 260      # words a minute
DO_S, PAUSE_S, SAY_S = 3.0, 3.0, 1.0        # a direction takes at least this long, a part with nothing in it this long, a word or two this long
LEAD_S = 3.0                # 3, 2, 1 before auto-play begins
LINE = 12                   # words on the screen at once
UNSEEN_S = 4.0              # no page has asked for this long: nobody is reading
CHANGING_S = 6.0            # a change asked for that is not on air yet: OBS's transition runs
CONFIRM_S = 5.0             # OBS has this long to really start or stop recording
RECORD = {"STARTED": "on", "RESUMED": "on", "PAUSED": "paused", "STOPPING": "stopping", "STOPPED": "off"}     # RecordStateChanged; STARTING is not yet recording
MOST_BYTES = 1_000_000


class Bad(Exception):
    """What is wrong with a file, in words for its author."""


def _once(pairs: list) -> dict:
    """The same key twice in one part: JSON would keep only the last, and words would be missing."""
    d = {}
    for k, v in pairs:
        if k in d:
            raise Bad(f'"{k}" is there twice in one {{ }}: make it two parts')
        d[k] = v
    return d


def _halves(words: list[str]) -> list[str]:
    """A sentence too long for one line: in two near its middle, at a comma if there is one there."""
    n = len(words)
    if n <= LINE:
        return [" ".join(words)]
    middle = sorted(range(n // 3, n - n // 3 + 1), key=lambda i: abs(i - n / 2))
    i = next((i for i in middle if words[i - 1][-1] in ",;:–—"), middle[0])
    return _halves(words[:i]) + _halves(words[i:])


def lines(say: str) -> list[str]:
    """What is said, one line at a time: a sentence, or short ones together."""
    out: list[str] = []
    for sentence in re.split(r"(?<=[.!?…])\s+|(?<=[.!?…][\"”’)])\s+|\n+", say):
        if not sentence.strip():
            continue
        if out and len(f"{out[-1]} {sentence}".split()) <= LINE:
            out[-1] += " " + sentence.strip()
        else:
            out += _halves(sentence.split())
    return out


def _by_line(s: dict) -> list[dict]:
    """A part as the lines that are shown one after the other. What there is to do and the camera change come with the first; the
    seconds of the part are shared by the number of words."""
    said = lines(s["say"]) if s["say"] else []
    if len(said) < 2:
        return [s]
    out = [{**s, "say": t, **({"do": None, "camera": None} if n else {})} for n, t in enumerate(said)]
    if s["seconds"]:
        words = [len(f"{x['say']} {x['do'] or ''}".split()) for x in out]
        for x, w in zip(out, words):
            x["seconds"] = s["seconds"] * w / sum(words)
    return out


def parse(text: str) -> dict:
    """-> {"title", "steps": [{"say", "do", "camera", "seconds"}]}: what is on the screen one after the other. A part that is
    only a camera change belongs to the part after it; a long one is several steps."""
    try:
        d = json.loads(text, object_pairs_hook=_once)
    except json.JSONDecodeError as e:
        raise Bad(f"line {e.lineno} is not valid JSON ({e.msg})") from None
    except (ValueError, RecursionError):
        raise Bad("it is not valid JSON") from None
    if not isinstance(d, dict) or set(d) - {"title", "parts"}:
        raise Bad('it must be { "title": ..., "parts": [ ... ] } and nothing else')
    title, parts = d.get("title"), d.get("parts")
    if not isinstance(title, str) or not title.strip():
        raise Bad('"title" is missing')
    if not isinstance(parts, list) or not parts:
        raise Bad('"parts" is missing or empty')
    steps, camera = [], None
    for n, p in enumerate(parts, 1):
        if not isinstance(p, dict) or not p:
            raise Bad(f'part {n} must be like {{ "say": "..." }}')
        for k, v in p.items():
            if k not in KEYS:
                raise Bad(f'part {n}: "{k}" is not known, only {", ".join(KEYS)}')
            if k == "seconds":
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 600:
                    raise Bad(f'part {n}: "seconds" must be a number above 0, up to 600')
            elif not isinstance(v, str) or not v.strip():
                raise Bad(f'part {n}: "{k}" must be text')
        s = {k: p[k].strip() if isinstance(p.get(k), str) else p.get(k) for k in KEYS}
        if camera and s["camera"]:
            raise Bad(f'part {n} changes the camera again, with nothing between it and "{camera}"')
        s["camera"] = s["camera"] or camera
        camera = None
        if s["say"] or s["do"] or s["seconds"]:
            steps += _by_line(s)
        else:
            camera = s["camera"]
    if camera:                      # the last thing is a camera change
        steps.append({"say": None, "do": None, "camera": camera, "seconds": PAUSE_S})
    return {"title": " ".join(title.split()), "steps": steps}


def read(f: Path) -> dict:
    try:
        if f.stat().st_size > MOST_BYTES:
            raise Bad("it is too big for a script")
        return parse(f.read_text("utf-8-sig"))
    except UnicodeDecodeError:
        raise Bad("it is not saved as UTF-8 text") from None
    except OSError as e:
        raise Bad(f"it can't be opened ({e.strerror})") from None


def files(folder: Path) -> list[Path]:
    """The newest first: the one an agent has just written."""
    def age(f: Path) -> float:
        try:
            return -f.stat().st_mtime
        except OSError:             # deleted just now
            return 0.0
    return sorted((f for f in folder.glob("*.json") if not f.name.startswith(".")), key=age)


def secs(step: dict, speed: float) -> float:
    """How long this part takes in auto-play."""
    if step["seconds"]:
        return step["seconds"]
    words = len(f"{step['say'] or ''} {step['do'] or ''}".split())
    return max(words * 60 / speed, SAY_S if step["say"] else DO_S)


def find(name: str, scenes: list[dict]) -> dict | None:
    """The scene of this name; capitals don't matter unless two differ only in them."""
    return next((s for s in scenes if s["name"] == name), None) or next((s for s in scenes if s["name"].casefold() == name.casefold()), None)


def trouble(name: str, scenes: list[dict]) -> str:
    """Why this camera change can not be done ("": it can). scenes: as in /state."""
    return "" if find(name, scenes) else f"There is no scene “{name}” in OBS."


def problems(script: dict, scenes: list[dict]) -> list[str]:
    out = []
    for name in dict.fromkeys(s["camera"] for s in script["steps"] if s["camera"]):
        why, s = trouble(name, scenes), find(name, scenes)
        if why:
            out.append(f"{why} This camera change will be skipped.")
        elif not s["shot"]:
            out.append(f"“{s['name']}” has no saved shot. The scene will change, but the camera will not move.")
        elif s["outside"]:
            out.append(f"The shot of “{s['name']}” is outside the safe zone. The camera will stay where it is.")
    return out


class Prompter:
    def __init__(self, d, folder: Path, address):
        """d: the director. address(): this program's address for other devices, "" without a network."""
        self.d, self.folder, self.address = d, folder, address
        folder.mkdir(exist_ok=True)
        d.app.setdefault("reading_speed", SPEED)
        self.script: dict | None = None     # the open one, as it was when it was opened, with its "file"
        self.run = 0                        # which opening of a script this is
        self.at = -1                        # the step on the screen; -1: not begun, len(steps): the end
        self.done = 0.0                     # how much of it is over, 0..1 (auto-play); before the first: of the 3, 2, 1
        self.playing = False
        self.page = int(time.time())        # another number: this program was started again, the page loads itself again
        self.note = ""
        self.rec: str | None = None         # what OBS records: "on", "paused", "stopping", "off"; None: not known
        self.ask: dict | None = None        # the open question: {"id", "of": "start" or "stop", "how", "busy", "why"}
        self.was = False                    # it recorded when the end was reached
        self.kept = False                   # "Keep recording" was the answer there
        self.began: str | None = None       # the scene on air when the script was begun
        self._way = ""                      # Back to start: the scene to go to once the question is answered
        self._asks = 0
        self._t = self._seen = 0.0
        self._asked = 0                     # camera changes asked for; only the newest is carried out
        self._sent: tuple[str, float] = ("", 0.0)
        self._out: str | None = None        # the scene OBS was really told to show, until it is on air
        self._held = False                  # Stop came before it was: the camera does not go there
        self._turn = asyncio.Lock()
        self._lock = threading.RLock()
        self._end = threading.Event()
        threading.Thread(target=self._play, daemon=True, name="prompter").start()

    # -- moving on --
    def _play(self) -> None:
        while not self._end.wait(0.05):
            with self._lock:
                now = time.monotonic()
                dt, self._t = now - self._t, now
                if not self.playing:
                    continue
                if now - self._seen > UNSEEN_S:
                    self.pause("Auto-play paused: the teleprompter was not open.")
                    continue
                self.done += dt / (LEAD_S if self.at < 0 else secs(self.script["steps"][self.at], self.d.app["reading_speed"]))
                if self.done >= 1:
                    self._enter(self.at + 1)

    def _enter(self, n: int) -> None:
        steps = self.script["steps"]
        if self.at < 0 and self.began is None:
            self.began = self._out or self.d.program
        self.at, self.done, self.note, self.kept = min(n, len(steps)), 0.0, "", False
        if self.at == len(steps):
            self.playing = False
            self.was = self.recording != "off"
            if self.recording not in ("off", "stopping"):
                self._question("stop")
        elif steps[self.at]["camera"]:
            self._change(steps[self.at]["camera"])

    def pause(self, note: str = "") -> None:
        with self._lock:
            if self.playing or note:
                self.playing, self.note = False, note

    def stopped(self) -> None:
        """Stop was pressed: a change not sent yet is not sent any more, and one that OBS is still busy with moves nothing."""
        with self._lock:
            self._drop()
            self._held = self._out is not None
            self.pause("Stopped." if self.playing else "")
            if self.ask and self.ask["of"] == "start":
                self.ask = None             # and a recording that was asked for begins nothing any more

    def _drop(self) -> None:
        """No change that waits is carried out any more."""
        self._way = ""
        self._asked += 1
        self._sent = ("", 0.0)

    def _restart(self) -> None:
        """Back to start. On the start page there is nothing to end."""
        if self.at < 0 and not self.playing:
            return
        self._drop()
        self._way, self.began = self.script["steps"][0]["camera"] or self.d.name(self.began), None
        rec, kept = self.recording, self.kept
        self.playing, self.at, self.done, self.note, self.kept = False, -1, 0.0, "", False
        if self.ask is None and (rec == "stopping" or rec in ("on", "paused") and not kept):
            self._question("stop")
        self._go_back()

    def _go_back(self) -> None:
        """To the scene the script starts from, unless a question is open or something else came first."""
        if self._way and self.ask is None:
            name, self._way = self._way, ""
            self._change(name)

    def aired(self, uuid: str) -> bool:
        """This scene is on air now. True: Stop was pressed while OBS changed to it, so the camera stays."""
        with self._lock:
            held = self._held and uuid == self._out
            if uuid != self._out and self.at < 0:       # changed by hand on the start page: that counts
                self._drop()
                self.began = None
            self._out, self._held = None, False
            return held

    # -- recording in OBS --
    @property
    def recording(self) -> str | None:
        return self.rec if self.d.obs.up else None

    def recorded(self, rec: str | None) -> None:
        """What OBS says about its recording (None: OBS is gone)."""
        with self._lock:
            if rec != self.rec and self.ask:
                self.ask["why"] = ""        # it was about how it was before
            self.rec = rec
            if rec == "off":
                self.kept = False
                if self.ask and self.ask["of"] == "stop":
                    self.ask = None
                    self._go_back()
            elif rec is None:
                self._out, self._held = None, False
                if self.at < 0:
                    self._drop()
                    if self.ask and self.ask["of"] == "stop":
                        self.ask, self.note = None, "OBS is not connected. Look there whether it is still recording."

    async def look(self) -> None:
        try:
            r = await self.d.obs.call("GetRecordStatus")
        except ObsError:
            return
        if not r["outputActive"]:
            self.recorded("off")
        elif self.rec != "stopping":        # active until the file is finished
            self.recorded("paused" if r["outputPaused"] else "on")

    def _question(self, of: str, how: str = "") -> None:
        self._asks += 1
        self.ask = {"id": self._asks, "of": of, "how": how, "busy": False, "why": ""}

    def _begin(self, how: str, sure: bool = False) -> None:
        """From the start page, by itself ("play") or by hand ("next"). sure: without a recording too."""
        if not sure and self.recording != "on":
            if self.ask is None:
                self._question("start", how)
            return
        self._drop()
        self.ask, self.done, self.note = None, 0.0, ""
        if how == "play":
            self.playing = True
        else:
            self._enter(0)

    def _answer(self, do: str) -> None:
        q = self.ask
        if do == "keep" and q["of"] == "stop":
            self.ask, self.kept = None, True
            self._go_back()
        elif do == "start" and q["of"] == "start":
            self._begin(q["how"], sure=True)
        elif do == ("record" if q["of"] == "start" else "end"):
            q["busy"], q["why"] = True, ""
            asyncio.run_coroutine_threadsafe(self._ask_obs(q), self.d.obs.loop)

    async def _ask_obs(self, q: dict) -> None:
        """Have OBS record, or stop, and wait until it really does."""
        try:
            why = await asyncio.wait_for(self._until(q), CONFIRM_S)
        except ObsError as e:
            await self.look()               # started or stopped by somebody else at the same moment: that is as good
            why = "" if self.recording == ("on" if q["of"] == "start" else "off") else "OBS refused. Look at OBS."
            if why:
                self.d.rig.say(f"recording: {e}")
        except asyncio.TimeoutError:
            why = f"OBS did not confirm it within {CONFIRM_S:.0f} seconds. Look at OBS."
        except Exception as e:  # noqa: BLE001 - whatever it is, the question must not hang
            why = str(e) or type(e).__name__
        with self._lock:
            if q is not self.ask:           # Stop, another script, or it is answered
                return
            q["busy"], q["why"] = False, why
            if not why and q["of"] == "start":
                self._begin(q["how"])

    async def _until(self, q: dict) -> str:
        want, sent = "on" if q["of"] == "start" else "off", False
        while q is self.ask:
            if not self.d.obs.up:
                return "OBS is not connected."
            await self.look()
            if self.rec == want:
                break
            if not sent and self.rec in ("on", "off", "paused") and q is self.ask:       # not while it is stopping: a second StopRecord cuts the file off
                sent = True
                await self.d.obs.call("StopRecord" if want == "off" else "ResumeRecord" if self.rec == "paused" else "StartRecord")
            await asyncio.sleep(0.1)
        return ""

    # -- the camera --
    def scenes(self) -> list[dict]:
        shots = self.d.app["shots"]
        return [{**s, "shot": shots.get(s["uuid"]), "outside": self.d.zones.outside(shots.get(s["uuid"]))} for s in list(self.d.scenes)]

    def _change(self, name: str) -> None:
        self._asked += 1
        self._sent = ("", 0.0)
        scenes = self.scenes()
        if trouble(name, scenes):           # skipped; state() says why
            return
        uuid = find(name, scenes)["uuid"]
        self._sent = (uuid, time.monotonic())
        asyncio.run_coroutine_threadsafe(self._show(uuid, self._asked), self.d.obs.loop)

    async def _show(self, uuid: str, mine: int) -> None:
        async with self._turn:
            with self._lock:
                if mine != self._asked:
                    return
                self._out, self._held = None if uuid == self.d.program else uuid, False
            try:
                on_air = uuid == self.d.program and uuid == self.d.current()
                r = await (self.d.go() if on_air and uuid in self.d.app["shots"] and self.d.going is None and self.d.side.safe is not None and not self.d.at(uuid) else self.d.show(uuid))
                why = "" if r["ok"] else r["msg"]
            except Exception as e:  # noqa: BLE001 - whatever it is, the reading goes on
                why = str(e) or type(e).__name__
        if why:
            with self._lock:
                self._out = None
                if mine == self._asked:
                    self._sent, self.note = ("", 0.0), f"The camera was not changed: {why}"

    def _camera(self, scenes: list[dict]) -> dict:
        """For the page: what the camera does now, and the change that comes."""
        d, steps, at = self.d, self.script["steps"], self.at
        here = steps[at]["camera"] if 0 <= at < len(steps) else None
        wanted = next((s["camera"] for s in reversed(steps[:max(at, 0) + 1]) if s["camera"]), None) if at >= 0 else None
        want = None if wanted is None or trouble(wanted, scenes) else find(wanted, scenes)
        on_air = d.name(d.program)
        if not d.obs.up:
            now, text = "bad", "OBS is not connected"
        elif d.going is not None:
            now, text = "moving", f"Moving to {d.name(d.going)}…"
        elif want and self._sent[0] == want["uuid"] != d.program and time.monotonic() - self._sent[1] < CHANGING_S:
            now, text = "moving", f"Changing to {want['name']}…"
        elif d.program and d.at(d.program):
            now, text = "there", f"Camera is at {on_air}"
        else:
            now, text = "", f"On air: {on_air}" if on_air else ""
        offer = want["name"] if want and d.obs.up and at < len(steps) and now != "moving" and not (want["uuid"] == d.program and (now == "there" or not want["shot"] or want["outside"] or d.side.safe is None)) else None
        speed, n = d.app["reading_speed"], next((i for i in range(at + 1, len(steps)) if steps[i]["camera"]), None)
        coming = None
        if n is not None:
            left = sum(secs(s, speed) for s in steps[max(at, 0):n]) + (LEAD_S * (1 - self.done) if at < 0 else -self.done * secs(steps[at], speed))
            coming = {"name": steps[n]["camera"], "parts": n - at, "seconds": round(max(left, 0.0), 2), "skipped": bool(trouble(steps[n]["camera"], scenes))}
        return {"now": now, "text": text, "offer": offer, "coming": coming,
                "skipped": f"Camera not changed. {trouble(here, scenes)}" if here and d.obs.up and trouble(here, scenes) else ""}

    # -- the page --
    def state(self) -> dict:
        with self._lock:
            out = {"page": self.page, "playing": self.playing, "note": self.note, "speed": self.d.app["reading_speed"], "script": None,
                   "recording": self.recording, "ask": self.ask and {k: self.ask[k] for k in ("id", "of", "busy", "why")}, "was": self.was}
            if self.script is None:
                return out
            speed, scenes, up = out["speed"], self.scenes(), self.d.obs.up
            steps = self.script["steps"]
            warn = problems(self.script, scenes) if up else ["OBS is not connected, so the camera will not change."] * any(s["camera"] for s in steps)
            if up and self.d.side.safe is None and any(s["camera"] for s in steps):
                warn.append("The head is not connected. Scenes will change, but the camera will not move.")
            return {**out, "script": {"title": self.script["title"], "file": self.script["file"], "run": self.run, "at": self.at, "done": round(self.done, 3),
                                      "lead": round(LEAD_S * (1 - self.done), 2) if self.playing and self.at < 0 else None,
                                      "steps": [{**s, "secs": round(secs(s, speed), 3)} for s in steps], "total": round(sum(secs(s, speed) for s in steps)), "problems": warn}, "camera": self._camera(scenes)}

    def list(self) -> list[dict]:
        out, scenes, up = [], self.scenes(), self.d.obs.up
        for f in files(self.folder):
            try:
                s = read(f)
                out.append({"file": f.name, "title": s["title"], "total": round(sum(secs(x, self.d.app["reading_speed"]) for x in s["steps"])),
                            "problems": problems(s, scenes) if up else []})
            except Bad as e:
                out.append({"file": f.name, "bad": str(e)})
        return out

    def do(self, d: dict) -> dict:
        """One press. "run" and "at" say what the page showed: one that is late (another page or auto-play was first) does nothing."""
        do, msg = d.get("do"), ""
        with self._lock:
            self._seen = time.monotonic()
            if do == "open":
                f = next((f for f in files(self.folder) if f.name == d.get("file")), None)     # only what is in the folder, never a path
                try:
                    if f is None:
                        raise Bad("it is not in the folder any more")
                    script = {**read(f), "file": f.name}
                except Bad as e:
                    return {"ok": False, "msg": f"This script can't be opened: {e}.", **self.state()}
                self.pause()
                self._drop()
                self.script, self.run, self.at, self.done, self.note = script, self.run + 1, -1, 0.0, ""
                self.ask = self.began = None
            elif do == "speed":
                try:
                    self.d.app["reading_speed"] = max(SLOWEST, min(FASTEST, int(d.get("value"))))
                except (TypeError, ValueError, OverflowError):
                    msg = "The speed must be a number."
            elif self.script is None:
                msg = "No script is open."
            elif d.get("run", self.run) != self.run or d.get("at", self.at) != self.at:
                pass
            elif do in ("record", "start", "end", "keep"):      # an answer; "q" is the question that was on the page
                if self.ask and d.get("q") == self.ask["id"] and not self.ask["busy"]:
                    self._answer(do)
            elif do in ("next", "play") and self.at < 0 and not self.playing:
                if not (self.ask and (self.ask["busy"] or self.ask["of"] == "stop")):
                    self._begin(self.ask["how"] if self.ask else do)
            elif do == "next":
                if self.at < len(self.script["steps"]):
                    self._enter(self.at + 1)
            elif do == "back":
                if not (self.at < 0 and self.ask and self.ask["of"] == "stop"):     # only its buttons answer that one
                    self.pause()
                    self.ask, self.at, self.done, self.note, self.kept = None, max(self.at - 1, -1), 0.0, "", False
            elif do == "play":
                if self.at < len(self.script["steps"]):
                    self.note, self.playing = "", True
            elif do == "pause":
                self.pause()
            elif do == "again":
                self._restart()
            elif do == "camera":            # the change of this part, after Back or Stop
                name = self._camera(self.scenes())["offer"]
                if name:
                    self.note = ""
                    self._change(name)
            elif do == "close":
                self.pause()
                self._drop()
                self.script, self.ask, self.note = None, None, ""
            else:
                msg = f"There is no {do}."
            return {"ok": not msg, "msg": msg, **self.state()}

    def routes(self, app: FastAPI) -> None:
        @app.get("/teleprompter")
        def page():
            return FileResponse(Path(__file__).parent / "web" / "teleprompter.html", media_type="text/html", headers={"Cache-Control": "no-store"})

        @app.get("/teleprompter/state")
        def state(reading: int = 0):
            """reading: a page on somebody's screen asks."""
            if reading:
                self._seen = time.monotonic()
            return self.state()

        @app.get("/teleprompter/scripts")
        def scripts():
            return {"scripts": self.list(), "folder": str(self.folder), "address": self._url()}

        @app.post("/teleprompter/do")
        def do(d: dict):
            r = self.do(d)
            if d.get("do") == "speed":
                self.d.rig.save()
            return r

        @app.get("/teleprompter/qr.svg")
        def qr():
            return qr_svg(self._url()) if self._url() else Response(status_code=404)

        @app.post("/teleprompter/browser")
        def browser(q: Request):
            """A link in an OBS dock opens a bare window of OBS's own (it allows all popups there). So the Mac opens this one
            address, for somebody at this Mac only."""
            if not on_mac(q):
                return Response("only on the Mac itself", status_code=403)
            open_url(f"http://127.0.0.1:{q.scope['server'][1]}/teleprompter")
            return {"ok": True, "msg": "Opened in your browser."}

        @app.post("/tutorial")
        def tutorial(q: Request):
            """The panel's link to the video, pressed in an OBS dock: as above."""
            if not on_mac(q):
                return Response("only on the Mac itself", status_code=403)
            open_url(TUTORIAL)
            return {"ok": True, "msg": "Opened in your browser."}

    def _url(self) -> str:
        a = self.address()
        return a and a + "teleprompter"

    def close(self) -> None:
        self._end.set()


def open_url(url: str) -> None:
    subprocess.run(["/usr/bin/open", url], check=False, timeout=10)


def check(args: list[str], root: Path) -> int:
    """./stagehand check [--port N] [FILE ...]: every script in the folder without a FILE. The scenes are looked up when the
    program runs. Exit code 0: all fine, 1: something is wrong."""
    from app_base.cli import _get
    port = 8797
    if "--port" in args[:-1]:
        i = args.index("--port")
        port, args = int(args[i + 1]), args[:i] + args[i + 2:]
    s = _get(port, "/state")
    app = s["app"] if s and s.get("name") == "stagehand" else {}
    up = bool(app) and app["obs"]["up"]
    all_ = [Path(a) for a in args] or files(root / FOLDER)
    if not all_:
        print(f"No scripts in {root / FOLDER}")
    wrong = 0
    for f in all_:
        try:
            script = read(f)
            why = problems(script, app["scenes"]) if up else []     # wrong is only what is skipped; the rest is good to know
            skipped = up and any(trouble(s["camera"], app["scenes"]) for s in script["steps"] if s["camera"])
            total = round(sum(secs(x, SPEED) for x in script["steps"]))
            line = "WRONG  " + " ".join(why) if skipped else f"OK  {len(script['steps'])} lines, about {total // 60}:{total % 60:02d}" + (
                "" if up else "  (scene names not checked: Stagehand is not running with OBS)") + "".join(f"  Note: {w}" for w in why)
        except Bad as e:
            skipped, line = True, f"WRONG  {e}"
        wrong += bool(skipped)
        print(f"{f.name}: {line}", file=sys.stderr if skipped else sys.stdout)
    return int(wrong > 0)
