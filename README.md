# OBS Stagehand

**Your automatic camera crew for OBS and edelkrone.** You present, Stagehand moves the camera.

- **Every scene has its own shot.** Save a shot for each scene in OBS. When the scene changes, your edelkrone head turns and tilts the camera to that shot.
- **The teleprompter runs the scenes.** Read your script from the built-in teleprompter, and it changes the scene at the lines you chose. An AI agent can write the script for you.
- **Viewers don't see the move.** A still picture or an animation covers it, so one camera looks like several.

The app is called **Stagehand**. It runs on a Mac, beside OBS.

Watch the video: [Stagehand | my automatic camera crew for OBS and edelkrone](https://youtu.be/PS-hAOnVvqY)

## What you need

- A **Mac** with Bluetooth. It doesn't run on Windows.
- Your own **OBS**, version **30.1 or newer** ([obsproject.com](https://obsproject.com)). Stagehand doesn't install it.
- **Python 3.11, 3.12 or 3.13**. Python 3.14 and newer don't work yet. If you have none of these, install 3.13 from
  [python.org](https://www.python.org/downloads/macos/) or with `brew install python@3.13`.
- **Two edelkrone HeadONE V2**, mounted together: one turns, one tilts.
- A **phone** on the head as the camera. Or a camera whose picture gets to the Mac by USB, an HDMI capture card, or an MJPEG stream.

## Before you start

- **The head moves the camera by itself.** Keep cables loose and nothing within its reach. **Stop** in the panel, or **Esc** with the panel in front, stops it.
- **Anyone on the same network can open the panel, without a login**, and move the head or change scenes. Use a network you trust.
- **Poses stored in the head get overwritten.** Stagehand uses the head's 12 slots for its own shots.

## Start

1. Before the first run with a real head, read [With a real head](stagehand_app/REAL-HEAD.md). Then switch on both HeadONEs, and close the
   edelkrone app: the head talks to one program at a time.
2. Open OBS and begin in a new, empty scene collection: **Scene Collection > New**.
3. Download [Stagehand as a zip](https://github.com/alpacaconsultants/obs-stagehand/archive/refs/heads/main.zip) and open it: you get the
   folder `obs-stagehand-main`. (Or `git clone https://github.com/alpacaconsultants/obs-stagehand.git`: then it is `obs-stagehand`.)
   Open Terminal in that folder and run:

       ./stagehand start

   The first start takes about a minute: it installs what it needs into this folder. If macOS asks whether Terminal may use Bluetooth, or
   whether Python may accept incoming connections, allow it. The panel opens in your browser.
4. In OBS, under **Tools > WebSocket Server Settings**, tick **Enable WebSocket server**. If the panel asks for a password, it is
   behind **Show Connect Info** in that same window.
5. Add the panel to OBS: **Docks > Custom Browser Docks**, name `Stagehand`, address `http://127.0.0.1:8797/`, **Apply**.
   You can close the browser page now.

Ctrl-C in Terminal ends Stagehand.

## The steps in the panel

The panel shows one step at a time.

1. **Add a camera.** Choose **Phone**, scan the code with the phone and tap **Allow**. The phone must be on the same Wi-Fi as the Mac, and both
   need internet for a moment to find each other. Keep the phone unlocked, with its page open and its screen on.
   For another camera choose **Capture device** or **Stream address**, then the **Zoom control**. Choose None unless you have a plugin for your camera. Then **Connect**.
   The panel goes on to the head only when the camera is connected.
2. **Put the phone on the head**, and press **Connect the head**. If it isn't found, check that both HeadONEs are on, near the Mac, and not connected to
   the edelkrone app on any phone.
3. **Can the head hit anything?** **Set it up** if a wall or a cable is near: you drive the head to the four edges it may go to. **No, skip** means no limits.
4. **Your first scene.** Press the **Add** button: it names your camera and the scene you are on in OBS, for example **Add phone to "Scene"**.
   Then aim with the arrows and press **Save shot for** that scene.
5. **Now a second scene.** Give it a name, press **Make scene**, aim somewhere else and save that shot too.

Now change scenes, in OBS or with **Show**. The camera goes to the shot by itself.

## More

- [The full manual](stagehand_app/README.md): the safe zone, the teleprompter, a controller, changing the camera.
- [With a real head](stagehand_app/REAL-HEAD.md): a careful first run.
- [A zoom plugin for your own camera](examples/zoom_plugins/template.py).
- **With an AI agent, once you're set up:** Stagehand comes with a [skill for Claude Code](.claude/skills/stagehand/SKILL.md). Open Claude Code in this
  folder and ask it to write a teleprompter script, make a scene or change to one. Other agents should read [AGENTS.md](AGENTS.md) first.

No hardware? Run `./stagehand start --sim`.

MIT licence, see [LICENSE](LICENSE). The font Inter and three.js come with their own licences. `shared/` and `app_base/` are shared
code from earlier projects.
