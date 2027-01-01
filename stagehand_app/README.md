# OBS Stagehand

The app is called Stagehand: your automatic camera crew for OBS and edelkrone. Change the scene in OBS and the camera turns, tilts and zooms to that scene's shot. A
cover hides the move: a still of the shot, an animation, or nothing (viewers see the real move).

The head goes there by the **edelkrone SDK's own stored poses**: each shot is kept in one of the head's 12 slots and it moves
with `poses.move_to`, a smooth move the head plans itself.

It runs on a Mac beside OBS 30.1 or newer, which has the websocket built in. Nothing is installed into OBS.

## Start it

    ./stagehand start --sim      try it with a simulated head, zoom and camera
    ./stagehand start            with your own (read REAL-HEAD.md first)

The first start takes about a minute (its own environment in `.stagehand-env`; Python 3.11 to 3.13, not 3.14 or newer yet). Start it before OBS;
if OBS was first, click "Click here to retry" in the panel. Ctrl-C ends it and takes the covers off.
If port 8797 is taken: `./stagehand start --port 8799`, with that number in the panel's address too.

- **Anyone on the same network can open the panel, without a login**, from the moment it runs: they can move the head, change scenes and
  start or stop a recording. Use it on a network you trust.
- **Poses stored in the head get overwritten**: the app puts its own shots into the head's 12 slots and doesn't look for poses you stored there.

## Add the panel to OBS, once

1. **Tools > WebSocket Server Settings**: switch on **Enable WebSocket server**. If it has a password, the panel asks for it.
2. **Docks > Custom Browser Docks**: name `Stagehand`, address `http://127.0.0.1:8797/`, Apply. Drag it where you like.

With `--sim`, the camera is **Stream address** in step 1: the simulated camera's address is in the box and **Simulated zoom** is chosen already, press **Connect**.

## The same panel on your phone

The gear, **Use on my phone**: scan the code or type the address. Everything works from there too, changing scenes included.

- The phone must be on the same Wi-Fi as this Mac. If macOS asks whether Python may accept incoming connections, press **Allow**.
- This is a remote. The phone that is your camera is another one: it can't do both at once.
- There is no login: anybody on your network who has the address can use the panel.
- **Stop** on either works at once, also when an arrow is held on the other.
- Until your camera phone is in a scene, keep the panel open on the Mac too: that one holds the link to it.

## Set up, once

The panel shows one step at a time, with one main button. It goes on by itself when the phone or the head connects.

1. **Camera**: **Phone**, **Stream address** or **Capture device** (below), with its zoom.
2. **Head**: both parts on, the edelkrone app closed, **Connect the head**.
3. **Safe zone**: how far the head may turn and tilt, so it never pulls a cable or meets a wall. **No, skip** (no limits), or **Set it up**.
4. **First scene**: **Add phone to "Scene"** (or your camera's name), aim, **Save shot for Scene**.
5. **Second scene**: give it a name and **Make scene** (it is made in OBS with the camera in it), or click one you have. Aim, save.

Then it asks you to change to the other scene, in OBS or with **Show**, and the camera goes there. After that the panel opens in its everyday view: aim and save
for the scene you are on, the list of scenes, **Add another scene**, and what viewers see meanwhile. The rest is under the **gear**:
camera, zoom, head, safe zone, Line up, Move speed. A duplicated scene starts without a shot.

| | On the panel | Keys (click the panel first) | Controller |
| --- | --- | --- | --- |
| Turn, tilt | arrows | arrow keys | right stick |
| Zoom | + and − | W in, S out (+ and − too) | left stick up, down |
| Save the shot | Save shot for (scene) | | A (✕) |
| **Stop** | **Stop** | **Esc** | **B (○)** |

The controller works while the panel has the focus.

## The camera

Stagehand has one camera at a time. Where does the picture come from?

- **Phone.** Scan the QR code with it and tap **Allow**. No app, no account. The phone and this Mac must be on the same Wi-Fi. Its zoom comes with it.
- **Stream address.** A camera that sends its picture over the network as MJPEG: an `http://` or `https://` address, no RTSP. Stagehand
  reads it and shows it in OBS as a Browser source; after a break it connects again by itself. Until then, and while Stagehand isn't running, the last picture stays; the panel doesn't say that it stands still.
- **Capture device.** A USB camera or an HDMI capture card, plugged into this Mac.

For the last two you also choose the **Zoom control**: choose **None** unless you have a plugin for your
camera (to write one: `examples/zoom_plugins/template.py`). Then **Connect**. A device or an address that is already a source
in OBS is used as it is, not made twice.

**To change it**: the gear, **Camera**, **Change**. If scenes with a saved shot hold the old camera, the panel asks first and names them. **Change
camera** puts the new one in the old one's place there (same order, place, size and crop) and takes the old one out; OBS drops a source that is in no scene any
more. Your shots stay, but check them afterwards. **Cancel** changes nothing. Scenes without a shot are left alone. Where the camera is inside a
group or another scene it can't be replaced: that scene stays as it is, and the panel names it. (If the scene inside has a shot of its own, the camera
is replaced in that one, so the outer scene shows the new camera too, though the panel names it as not changed.)

**Add** puts the camera in the scene you are on, filling the picture, below your titles and logos. It is the same source in every
scene, not a copy. Nothing is added to OBS until you press it. To take it out of a scene, delete it in OBS like any source.

With a phone:

- Keep its page open and its screen on. Hold it sideways; if the picture does not turn, press **Full screen** on the phone.
- Locked, or its page closed: viewers keep the last picture and the panel says the phone is gone. Open the page again and it comes back by itself.
- The app started again: no new scan.
- The picture goes straight to this Mac over the Wi-Fi. The phone's page, and the first contact between the two, go through a small
  server of ours (headcam.alpacaconsultants.com), so both need internet too. Some guest networks keep devices apart: then use another Wi-Fi.
  The code for that page and server is public too, in [Smart Tracker's `headcam` folder](https://github.com/alpacaconsultants/ptz-smart-tracker/tree/main/headcam).
- A phone that can't zoom from a web page: the zoom buttons are not there, and a shot is only where the camera points.
- "The phone is connected but sends no picture": another page or app on it has the camera. Close that.

## The safe zone

- **Set it**: drive the head up, down, left and right as far as it may go, and press **This is the edge** at each. A small map shows the
  edges and where the head points. **Cancel** keeps the old one. While you do this, scene changes do not move the camera.
- **See it, change it, remove it**: the gear, **Safe zone**. Without one there are no limits; the app never makes any itself.
- Each camera has its own on each head. A new camera is asked once.
- **A shot outside it** is marked in the list. The camera does not go there: it stays where it is, and viewers see the live picture.
- A head turned by hand to outside it can only be driven back in.
- It limits driving by hand and which shots the camera goes to. **The way to a shot is not checked**: the head plans that itself.

## Use it

Change scenes in OBS as always: click, hotkey, Stream Deck, studio mode, any transition. Or press one in the panel's list: it goes on
air at once, in studio mode too.

- **While it moves**: Still, Animation or Real move; for all scenes, and any scene can have its own.
- **Move speed** (under the gear): how fast the head goes to a shot, for all scenes. It always starts and stops gently. Moves under 3° and the zoom don't follow it: they
  have their own speed.
- The cover stays up until the camera is there, however long that takes. If the move ends before, the live picture shows and the panel says why.
- **Animation**: the drawn camera turns, tilts and zooms as the real one does, and is on the shot when that is.
- Another scene while it moves: it goes to the newest one, still covered.
- **Stop**: head and zoom stand and the live picture shows. It moves again at the next scene change.
- A scene without the camera, or without a shot, moves nothing.

A new shot of a scene: aim and press **Save new shot**.

## The teleprompter

Read your text from the screen, and the camera changes by itself. **An AI agent writes the script**: ask it, for example, "Make me a
teleprompter script about my new lamp, for Stagehand". It turns up in the list by itself.

**Teleprompter** in the panel opens it. It works in the panel in OBS, in a browser on this Mac (from the OBS panel: **Teleprompter in my
browser**) and on a phone or tablet (**On my phone** below the list, on the same Wi-Fi). Open on several, they all show the same script at
the same place, and each camera change happens once. Opening or closing a script does so on all of them.

- **Start**: 3, 2, 1, then it goes on by itself, one line at a time, and **each word fills with orange as you should say it**, at the **Speed** you
  set (words a minute; before you start, or while it plays). It follows the speed, not your voice. Space pauses and goes on; a tap or → goes to the next line sooner.
- **I'll tap through it**: you go on yourself, and no word fills up. Tap or click the text, or press Space, → or Page Down (most clickers send that).
  Back: ← or Page Up, in both.
- **Recording in OBS**: if OBS isn't recording when you start a script, the teleprompter asks, every time: **Record and start** or **Start without
  recording**. 3, 2, 1 comes only when OBS really records; if it doesn't, the page says so and you can try again. If the recording is paused: **Resume and
  start**. Space, Enter, → or Page Down press the orange button; Esc or ← goes back.
- **At the end, if OBS is recording**: **Stop recording** or **Keep recording**, also when you started it in OBS yourself. Press the button: the keys of a
  clicker do nothing here, so a press too many can't end the recording.
- **Back to start** (or R, or the arrow at the top left) ends the take: the script is at its start page again and waits for **Start**. If OBS is recording, it asks **Stop recording?**
  first. Then OBS goes to the scene the script starts from, and the camera to its shot; if you stop the recording, only once it has really stopped. If the
  first line has no scene, that is the one that was on before you started the script.
- Nothing else touches the recording: not Stop camera, a pause, or closing the script. At the bottom left you see whether OBS records: **REC**, **REC paused** or
  **Not recording**.
- **Blue, with "Do this", is what to do**: don't read it out.
- **Above the line: the camera change that comes**, in how many seconds, or taps. In the last 5 seconds it turns white and two bars close in on it. At
  the top left: what the camera does now (moving, or at its shot).
- With a mouse, the controls go away while it plays; move the mouse to have them back. **Stop camera** is always there.
- **Back never moves the camera**, and it pauses auto-play. If the part you went back to belongs to another scene, **Go to (scene)** is at the top.
  Going on again, each camera change happens as before.
- **Stop camera** (or Esc) stops the camera at once and pauses the script where it is. Nothing moves again until you press something. If no teleprompter is open for about 4 seconds (closed, another tab in front), auto-play
  pauses too.
- **A scene without a saved shot**: OBS changes to it all the same, and the camera stays where it is. The start page says so before you start.
- A camera change to a scene that isn't in OBS is listed before you start. It is skipped, and the top line says so.
- **The screen**: in a browser on this Mac it stays on by itself. On a phone the browser doesn't allow that for this page, so set the phone's screen
  not to turn off while you film.
- **A− A+** is the size of the text, kept on each device. The letters get smaller by themselves if a line doesn't fit.

## Teleprompter scripts (for agents)

One script is one JSON file in the folder `teleprompter/`, beside `./stagehand`. The name ends in `.json`; no restart is needed. Write UTF-8.

    {
      "title": "Coffee in one minute",
      "parts": [
        { "camera": "Wide" },
        { "say": "Good morning! This is the fastest coffee I know, and you can make it half asleep." },
        { "do": "Press the coffee button", "seconds": 4 },
        { "camera": "Close-up" },
        { "say": "Look at that. No pods, no waste, and the whole kitchen smells of it." },
        { "do": "Hold up the cup", "say": "And it takes less than a minute." },
        { "seconds": 2 },
        { "camera": "Wide", "say": "See you tomorrow!" }
      ]
    }

`title` and `parts` are both needed, and nothing else is allowed beside them. The parts are shown in order. What is said is
shown one line at a time: a sentence, or up to 12 words. Each part has one or more of these:

| Key | What it is |
| --- | --- |
| `say` | The words to read out, exactly as spoken. Nothing else: no stage directions, no "[pause]", no emoji. |
| `do` | What to do. Shown in blue, never read out. With `say` in the same part: while saying it. |
| `camera` | The scene to change to, by its name in OBS. It changes at the moment this part begins. |
| `seconds` | How long the part takes in auto-play (above 0, up to 600). Without it: by the number of words. A part with only `seconds` is a pause. |

- `do` and `camera` come with the first line of their part. To have them at a later sentence, start a new part there.
- Short sentences read best: a long one is cut at a comma, or in the middle.
- A part with only `camera` is no screen of its own: it happens as the next part begins. As the last part it ends the script on that scene.
- Two camera changes need something between them. The head takes about 5 to 7 seconds to a shot, so leave about 8 seconds
  or more (20 words).
- Start with a `camera`.
- 140 words are about a minute. No key twice in one part, no other keys, no comments in the file.
- Don't change the folder's `example.json`: write a new file.

**The scene names**: `curl -s http://127.0.0.1:8797/state` while the app runs, then `app.scenes`. Use the `name` of scenes whose `shot` is not `null`:
at the others the scene changes too, but the camera does not move. This only reads. If the app doesn't run, ask the user for the names.

**Check it**, always, after writing:

    ./stagehand check teleprompter/coffee.json

It says in one line `OK` or what is wrong (exit code 0 or 1); a `Note` after `OK` is a scene to which the camera does not move; without a file name it checks them all. While the app runs with OBS it checks the scene names
too. It moves nothing. Don't start the script yourself: that moves the camera.

## Good to know

- Each scene gets one source of ours, "Cover: (scene)", straight above the camera. Titles and logos above it stay on top.
  It is locked and up in every scene that is not on air; leave it there.
- If the app is not running, a cover can be up on a scene: start the app, or `./stagehand uncover` takes them all off.
- Between two shots the move takes about 5 to 7 seconds with the simulated head; on the one real pair tried it was about 4 to 6. About 2 to 3 of those go
  by before the head turns: the SDK asks and checks, and the head takes a moment to start.
- The shots are saved on the Mac and put into the head's slots after it connects, without moving it. With more than 12 shots, the one
  not used for longest gives up its slot; that shot takes a second longer next time.
- A way under 3° goes by `move.to()`: so near, the head may not start a move to a stored pose.
- **If the connection is lost during a move, the head finishes the move by itself**, and Stop cannot reach it. The panel says so.
- If the head does not reach a shot, the panel says how far beside it stands.
- Head switched off since? It has lost its poses and its angles may count from somewhere else. The panel says so:
  press **Line up** (also under the gear) before you change scenes. The app does not hold the head back until then.

Tests: `.stagehand-env/bin/python -m stagehand_app.tests` (about five minutes, no hardware, no OBS).
Three.js (MIT, `web/three/`) draws the animation; the font is Inter (SIL Open Font License).
