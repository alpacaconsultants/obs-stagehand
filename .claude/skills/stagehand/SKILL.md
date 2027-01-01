---
name: stagehand
description: Use Stagehand (OBS Stagehand) for someone, without its panel - set it up, choose the camera or phone, connect the edelkrone head, see which OBS scenes and shots there are, make scenes, go to a scene, stop the head, start a teleprompter script - and write or change teleprompter and video scripts with camera changes. Use when someone asks for any of these, asks what Stagehand sees, or wants a script (video, demo, reel, tutorial) to read out.
---

# Stagehand

Each scene in OBS has a saved shot. When the scene changes, an edelkrone head (and the zoom) moves the camera to it. Everything the panel does goes
through a web address on this Mac, and you can use it too.

**Asked for a script? Read [teleprompter.md](teleprompter.md), beside this file.** It needs no head, and no scenes either.

## Look first: it changes nothing

    curl -s -m 5 http://127.0.0.1:8797/state

| In the answer | What it says |
| --- | --- |
| `sim` | true: a simulated head, nothing real moves |
| `sides.A.head` | `state`: `on` = connected; `msg`: what is wrong |
| `app.obs` | `up`: connected to OBS; `why`; `needs_password` |
| `app.camera_chosen`, `app.devices` | the camera in use (null: none); cameras plugged into the Mac |
| `app.scenes` | each one's `name`, `uuid`, `on_air`, `has_camera`, and `shot` (null: none saved) |
| `app.going`; a scene's `at` | a move is under way (null: none); the camera is at this scene's shot |
| `app.warnings`, `app.note` | what the panel would tell the person |

**See what a scene shows:** save `http://127.0.0.1:8797/still/<shot.still>` to a temporary file and look at it. It is the camera's picture from when the shot was
saved, without titles. `http://127.0.0.1:8797/live.jpg` is the camera now. A help, not a must: if one doesn't load, is black or is a test
picture, say so and go by the names.

**"What does Stagehand see?"** Say what is connected and what is missing, then the scenes, and what the camera shows.

**No answer: Stagehand isn't running.** Say so, and offer to start it, in one question: "Stagehand isn't running. Shall I start it? With your real head, or simulated?" Say what
it does: with the real head it connects to it, and in OBS it puts covers over the camera in scenes that have a shot. Nothing moves until a scene changes. After a yes: OBS open, then
`./stagehand start --no-browser` in the background, with `--sim` for the simulated head; never the real one unless they said so. The first start installs for about a minute. Then read `/state` until it answers.
Leave it running when you are done, and say so.
**`obs.up` is false:** ask them to open OBS and tick Tools > WebSocket Server Settings > Enable WebSocket server. **`needs_password`:** they type it in the panel. Never ask for it in the chat.

## Rules

- **Looking needs no question. Changing does**, unless it is what they just asked for. One question, with everything in it.
- **A real head moves a camera, and may hit something.** Before the first thing in this session that moves it (`sim` false), ask once whether somebody is beside it and it has room.
  After a yes, don't ask again. It is the rows marked "moves" below, and any scene change in OBS.
- **A warning that says "Line up"** (the head was switched off, its angles may be wrong): with a real head, change no scene and start no script before that is done. The person does it in the panel:
  gear > **Line up**, aim until the live picture and the still are one, **They match**. With `sim`, only mention it.
- **"Stop" means now:** `./stagehand stop`. No question, before anything else.
- Never start or stop recording or streaming, also when asked: the person presses that, in OBS or on the teleprompter. Never delete or rename anything in OBS.
- An answer is `{"ok": ..., "msg": ...}`. Not ok: tell them `msg`. Then read `/state` again and say what is so now, not what you sent.

## Do

`POST` with JSON: `curl -s -m 60 -H 'Content-Type: application/json' -d '{"name": "Wide"}' http://127.0.0.1:8797/scene/new`. A scene is given by its `uuid`, never its name.

| Do | Call | Moves |
| --- | --- | --- |
| Go to a scene | `/scene/show` `{"scene": uuid}` | **yes**, if it has a shot. It answers at once: wait until `app.going` is null, then look at `at` |
| Make a scene with the camera in it | `/scene/new` `{"name": "Wide"}` | no |
| Put the camera into a scene | `/camera/add` `{"scene": uuid}` | no |
| Save where the camera points now as a scene's shot | `/shot/save` `{"scene": uuid}` | no |
| Look for plugged-in cameras | `/camera/look` `{}`, then `app.devices` | no |
| Use a plugged-in camera | `/camera/connect` `{"kind": "device", "device": id, "zoom": "none"}` | no |
| Use a stream (MJPEG) | `/camera/connect` `{"kind": "stream", "url": "http://...", "zoom": "none"}` | no |
| Connect the head | `/head` `{"head": "A", "mac": "join"}`, then read `/state` until it is `on` (up to half a minute) | not by itself; scene changes do from then on |
| What viewers see during a move | `/set` `{"cover": "still"}`, `"animation"` or `"live"` | no |
| Open the panel for them | `open http://127.0.0.1:8797/` | no |

- **Making scenes:** the camera must be chosen first. OBS changes to each new scene, so ask first whether they are recording or streaming, if they may be (`recording` in
  `/teleprompter/state` is only about recording). A new scene has no shot: the camera
  stays where it is. Only the camera is in it; titles are theirs to add.
- **Saving over a shot** replaces it: ask first. Save only when the person says the picture is right.
- **`/camera/connect` may answer `ask`:** nothing was changed yet. The new camera would replace the old one in those scenes. Name them, and only after a yes send the same again with
  `"agreed": [their uuids]`. Scenes without a shot keep the old camera: tell them which. `/camera/add` puts the new one in too, and the old one stays there until they remove it in OBS.
- **`zoom`:** the keys are in `GET /zooms`. `none` unless they have a plugin for their camera; with `sim` the one with `"simulated": true`.

## Start a script, when they ask for it

Never by yourself after writing one. It changes scenes, so it moves the camera: the question about the head comes first. All calls are `POST /teleprompter/do`.

1. `./stagehand check <file>`. Tell them of anything wrong before you go on.
2. `{"do": "open", "file": "<name>.json"}`, then `POST /teleprompter/browser` `{}`: the page they read from opens on this Mac. Without an open page it pauses by itself.
3. Ask whether they are ready, and whether they want to record, unless they said.
4. `{"do": "play"}`. If OBS records already, it counts 3, 2, 1 and goes. Else the answer has an `ask` with `"of": "start"`:
   - they want to record: tell them to press **Record and start** on the page. That is theirs, and starts both;
   - they don't: `{"do": "start", "q": <ask.id>}`.
5. `GET /teleprompter/state`: `playing`; `script.at` is the line it is on (-1: before the first; as many as there are `script.steps`: the end). `note` says why it paused.
6. `{"do": "pause"}` and `{"do": "play"}` on request. From the beginning again: `{"do": "again"}`, which also goes back to the first scene, then `play`. At the end it may ask whether to stop the
   recording: that button is theirs.

## Only the person can

- **Use a phone as the camera.** Open the panel for them; it must stay open until the phone is linked. The phone needs the same Wi-Fi as the Mac, and internet. In the panel: step 1, or gear > Camera >
  **Change** if there is a camera already; then **Phone**, scan the code, tap **Allow** on the phone. If it asks about the scenes with the old camera, **Change camera** is the yes. The phone's page stays open, its
  screen on. `app.camera_chosen.kind` is then `phone`.
- **Aim.** With the arrows in the panel or a controller. Then save the shot.
- **The safe zone** (how far the head may turn): set in the panel while they watch the head.
- Add the panel to OBS: Docks > Custom Browser Docks, `http://127.0.0.1:8797/`.

## "Set it up for me"

Read `/state`, say in one or two sentences what is there and what is missing, then go on with the first thing missing: OBS > camera > head > safe zone > a first
scene with a shot > a second one. Do yourself what the table has, and say plainly what they have to do. More: `README.md` and `stagehand_app/README.md`.
