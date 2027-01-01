# With a real head

Read this before the first `./stagehand start` without `--sim`. Keep a hand near the camera.

**Used with a real head:** Stagehand has run on one pair of HeadONE V2, moving between saved shots and running teleprompter scripts that change
the scenes. A move took about 4 to 6 seconds. Your head may behave differently, so go step by step, and try **Stop** first of all.

## What will move

- Nothing by itself at the start. **Once the head is connected, every change to a scene with a shot moves the head and the zoom**, as fast as **Move speed** says.
- The head plans its way itself. The safe zone is not checked on the way, only at the shot.
- **If the connection is lost during a move, the head finishes it by itself.** Only its own switch or a hand stops it then.
- The camera turns and tilts, with its lens out if it zooms: keep the cables loose, and nothing within its reach.
- Esc, B (○) on a controller, the red **Stop**, or `./stagehand stop` in a second Terminal window (in this folder) stop it.
- **After the head was switched off, don't change scenes before "Line up"** (below). Its angles may count from
  somewhere else, and then the shots and the safe zone are wrong too: it could turn further than you allowed.
- **Stagehand stores its shots in the head's 12 slots and overwrites what is there.** It doesn't look for poses you stored with another
  app. Note down the ones you need.

## Before

1. Two HeadONE V2, one for pan and one for tilt, the camera balanced and tightened. Both on, batteries charged.
2. Close the edelkrone app and any other program that uses the head: it talks to one at a time.
3. The camera roughly forward and level.
4. In OBS, use a test scene collection first, not the one you stream with.

The camera can be a phone, a capture device or a stream address ("The camera" in [README.md](README.md)).

**The zoom:** a phone brings its own. For any other camera choose **None**, unless you have a plugin for it: then the zoom stays where you
set it, and a shot is only where the camera points. To write a plugin, copy `examples/zoom_plugins/template.py`; what to do is written in it. The list
also shows **Panasonic FZ2500 plugin**: an example, which needs an ESP32 board and a relay program that are not part of this download.

## First time

1. `./stagehand start`. If macOS asks whether Terminal may use Bluetooth, allow it.
2. In the panel: choose the camera, then press **Connect the head**.
3. Go on to the step where you aim. Tap an arrow: right must turn the camera right, up must tilt it up, and + must zoom in. If one is the wrong way round, end the
   program and don't use it with this head.
4. Hold an arrow and press **Stop**: the head must stand.
5. **The safe zone**, in its step or under the gear: **Set it up**, then drive the head up, down, left and right as far as it may go, and press **This is the edge** at each.
   **Until you do, and after "No, skip", there are no limits**: it turns as far as you drive it, or as far as a shot is.
6. Save two shots close together (about 10° apart, the same zoom), with **Real move** as what viewers see. Change between them, watch, and press **Stop** during a move.
7. Then your real shots, further apart and with zoom. Then **Still** or **Animation**.

Two things to look at: the panel says "Camera is at this shot" within about half a degree. And if your camera's picture reaches OBS late (an HDMI adapter, for
example), the cover may come off while the end of the move is still to be seen.

## Line up, after the head was switched off or the camera was moved on it

1. Don't change scenes first. In OBS, be on a scene that has a shot: a close one is the most exact.
2. **Line up** (in the notice, or under the gear). The zoom goes to that shot by itself; the head stays.
3. Aim until the live picture and the still are one. **They match**. All shots and the safe zone move along by the same amount.

There is no safe zone while you line up: drive with care. **Cancel**, or a scene change, ends it and leaves everything as it was.

## A check: does it reach its shots?

A small program that goes to your shots and writes down how exactly it got there. Pan and tilt only; the zoom stays as it is. It uses the head,
the safe zone and the shots you saved, and changes none of them. It stores places in the head's slots, as the app does.

1. In Stagehand, connect the head, answer the safe zone question and save two shots. The head was not switched off since (else **Line up** first). Nothing within its reach.
2. End Stagehand (Ctrl-C in its window): the head talks to one program at a time.
3. In the same Terminal window, with the names of your two scenes:
   `.stagehand-env/bin/python -m stagehand_app.headcheck --shots "Wide" "Close-up"` (`--sim` tries it without a head)
4. It says where the head stands and the safe zone. If they look wrong, answer no.
5. It asks before each part; type `yes`:
   1. one small move, 5° to the side, by a stored pose;
   2. a tiny one, 2°, by `move.to()`;
   3. it starts to turn 15°, and Stop is pressed on the way;
   4. it starts to turn 15°, and is sent back on the way, as by a scene change;
   5. ten moves between the two shots.
6. **Ctrl-C stops the head at any time**, as long as it is connected.

Every move's target, rest, miss and time are in `logs/headcheck-<time>.csv`.
