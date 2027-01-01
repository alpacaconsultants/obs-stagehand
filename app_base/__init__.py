"""The base of a small app for edelkrone HeadONEs: heads, cameras, controller, keys, page, STOP, range, saved state and
a simulated room. An app gives it its roles (one head: ["A"]), its page parts and, if it wants, its own routes.

    rig.py      the heads and cameras of the app; everything that moves a head goes through it
    server.py   the page and its API
    cli.py      start / status / stop
    simroom.py  a simulated room as its own program (room.py the room, simhead.py the heads, simlink.py the connection)

From smart_tracker/, imported: the head driver, the stick, the safe zone, the camera inputs, the look and the
controller code of its page. No model, no torch."""
