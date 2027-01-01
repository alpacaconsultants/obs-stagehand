"""Stagehand: one camera that looks like three. Change the scene in OBS and the camera's pan and tilt head and its zoom go
to that scene's shot; a cover in OBS (a still, an animation) hides the way there, or the way is shown (README.md).

    obslink.py   the connection to OBS (its websocket), kept up by itself
    covers.py    the cover of each scene inside OBS: made, lined up with the camera, up or down
    motion.py    the head and the zoom to a shot, together
    director.py  what happens when: scene changes, saving a shot, Stop, line up; and the panel's API
    prompter.py  the teleprompter: its scripts, where it is, its camera changes
    web/         the panel (a dock in OBS) and the animation"""
