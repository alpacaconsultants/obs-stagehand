"""Phone camera -> Mac, low latency.

Runs the scrcpy-server jar (shipped by `brew install scrcpy`) directly on the
phone over adb in *camera* mode with `raw_stream=true`, so the socket carries a
bare H.264 Annex-B stream. We read the adb-forwarded socket and decode with
PyAV in-process (ffmpeg's CLI demuxer sat ~20 s probing the raw stream); a
reader thread keeps only the newest frame.
"""

from __future__ import annotations

import glob
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from .camstats import FrameStats

PORT = 27183
REMOTE_JAR = "/data/local/tmp/spike-scrcpy.jar"


def _server_jar() -> tuple[str, str]:
    jars = sorted(glob.glob("/opt/homebrew/Cellar/scrcpy/*/share/scrcpy/scrcpy-server"))
    if not jars:
        raise RuntimeError("scrcpy not installed (brew install scrcpy)")
    jar = jars[-1]
    version = jar.split("/Cellar/scrcpy/")[1].split("/")[0]
    return jar, version


def _env_deg(name: str, default: float) -> float:
    v = os.environ.get(name)
    if not v:
        return default
    f = float(v)
    if not 5.0 <= f <= 170.0:
        raise ValueError(f"{name}={v}: expected a field of view in degrees (5..170)")
    return f


class FrameSource:
    """Newest-frame buffer + direction correction + stats, shared by
    PhoneCamera (adb/scrcpy) and WebCamera (phone browser, smart_tracker/browsercam.py).
    The interface the controller / calibration use: start, close, latest,
    wait_next, fps_measured, flip (+ stats, view), w / h.

    `w, h` = the size of the pictures being delivered: `_publish` sets them from every picture it
    is handed, so a new input gets this for free and must not set them itself (before the first
    picture they are the size given to __init__). An input that needs a target size of its own
    (scale to N px wide) keeps it in an attribute of its own, not in w / h."""

    source = "?"
    # Field of view of the picture this source delivers (deg across the full
    # frame width / height). The controller turns image error (fraction of the
    # frame) into degrees with these. Defaults = the Fold 5 main camera through
    # Camera2 (adb/scrcpy), tuned by hand (rough; measured ~9 px/deg tilt).
    # Subclasses scale them for their own crop; SPIKE_HFOV / SPIKE_VFOV (deg)
    # override for another phone or lens. A fixed table is only right for one
    # phone at zoom 1: the proper fix for arbitrary phones/zoom is a
    # self-calibrating gain (learn image motion per degree of head motion on
    # the fly) - not built yet.
    hfov_deg = 70.0
    vfov_deg = 40.0
    # The zoom plugin file this input brings for its own zoom, None for an input whose zoom is the camera's business.
    ZOOM_PLUGIN: Path | None = None

    def __init__(self, width: int = 640, height: int = 360, fps: int = 30):
        self.w, self.h, self.fps = width, height, fps
        self.hfov_deg = _env_deg("SPIKE_HFOV", self.hfov_deg)
        self.vfov_deg = _env_deg("SPIKE_VFOV", self.vfov_deg)
        self._frame: np.ndarray | None = None
        self._frame_t = 0.0
        self._seq = 0
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.fps_measured = 0.0
        self._n, self._t0 = 0, time.time()
        self.stats = FrameStats(self.source, fps)
        # (mirror left-right, flip top-bottom) applied to every frame: the
        # camera's direction
        self.flip: tuple[bool, bool] = (False, False)

    def _publish(self, img: np.ndarray, capture_t: float | None = None, src_t: float | None = None) -> None:
        """A decoded frame (already at working size). `capture_t` = when the
        phone captured it, on the laptop clock, if known (web only); `src_t` =
        the frame's media time (RTP timestamp, s), if any, to count missing frames."""
        img = self._flip(img)
        now = time.time()
        with self._cond:
            self.w, self.h = img.shape[1], img.shape[0]  # the reported size is always the pictures' own
            self._frame, self._frame_t = img, now
            self._seq += 1
            seq = self._seq
            self._cond.notify_all()
        self.stats.on_frame(seq, now, capture_t, src_t)
        self._n += 1
        if now - self._t0 >= 2:
            self.fps_measured, self._n, self._t0 = self._n / (now - self._t0), 0, now

    def _flip(self, img: np.ndarray) -> np.ndarray:
        mx, my = self.flip
        if mx or my:
            import cv2
            img = cv2.flip(img, -1 if (mx and my) else (1 if mx else 0))
        return img

    def own_zoom_plugin(self) -> Path | None:
        """The plugin to zoom this input with, when the input has its own zoom and the device
        connected now can use it. None: the camera's
        saved / chosen installed plugin, or the zoom stays fixed."""
        return None

    def view(self) -> dict:
        """For GET /state: frame stats (+ source-specific connection info)."""
        return {**self.stats.view(), "fov_deg": [round(self.hfov_deg, 1), round(self.vfov_deg, 1)]}

    # -- access ------------------------------------------------------------
    def latest(self) -> tuple[np.ndarray | None, float, int]:
        with self._cond:
            return self._frame, self._frame_t, self._seq

    def wait_next(self, after_seq: int, timeout: float = 2.0) -> tuple[np.ndarray | None, float, int]:
        with self._cond:
            self._cond.wait_for(lambda: self._seq > after_seq, timeout)
            return self._frame, self._frame_t, self._seq


class PhoneCamera(FrameSource):
    source = "adb"

    def __init__(self, width: int = 640, height: int = 360, capture_size: str = "1280x720",
                 camera_id: int = 0, fps: int = 30, serial: str | None = None,
                 bitrate: int = 4_000_000, extra: tuple[str, ...] = ()):
        super().__init__(width, height, fps)
        self.capture_size, self.camera_id = capture_size, camera_id
        self.bitrate, self.extra = bitrate, extra  # extra scrcpy-server options (bench: camera_high_speed=true)
        self.bytes_rx = 0  # H.264 bytes read off the adb socket (bitrate)
        self.adb = ["adb"] + (["-s", serial] if serial else [])
        self._server: subprocess.Popen | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._kill()

    def _kill(self) -> None:
        for p in (self._server,):
            if p and p.poll() is None:
                p.kill()
        subprocess.run(self.adb + ["shell", "pkill", "-f", "spike-scrcpy"], capture_output=True)

    def _launch(self) -> None:
        jar, version = _server_jar()
        subprocess.run(self.adb + ["shell", "pkill", "-f", "spike-scrcpy"], capture_output=True)
        subprocess.run(self.adb + ["push", jar, REMOTE_JAR], check=True, capture_output=True)
        subprocess.run(self.adb + ["forward", f"tcp:{PORT}", "localabstract:scrcpy"], check=True,
                       capture_output=True)
        self._server = subprocess.Popen(
            self.adb + ["shell", f"CLASSPATH={REMOTE_JAR}", "app_process", "/",
                        "com.genymobile.scrcpy.Server", version,
                        "tunnel_forward=true", "audio=false", "control=false", "raw_stream=true",
                        "video_source=camera", f"camera_id={self.camera_id}",
                        f"camera_size={self.capture_size}", f"camera_fps={self.fps}",
                        f"video_bit_rate={self.bitrate}", "cleanup=false", *self.extra,
                        # one IDR per second so a reconnecting decoder recovers fast
                        "video_codec_options=i-frame-interval:int=1"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)  # server must be listening before we connect

    def _run(self) -> None:
        import av  # PyAV: decode H.264 in-process, no probing, no buffering
        while not self._stop.is_set():
            try:
                self._launch()
                sock = socket.create_connection(("127.0.0.1", PORT), timeout=5)
                codec = av.CodecContext.create("h264", "r")
                codec.flags |= av.codec.context.Flags.low_delay
                self.stats.reset_gap()
                while not self._stop.is_set():
                    data = sock.recv(1 << 16)
                    if not data:
                        raise EOFError("stream closed")
                    self.bytes_rx += len(data)
                    for pkt in codec.parse(data):
                        for fr in codec.decode(pkt):
                            # raw stream = no timestamps: capture time unknown
                            self._publish(fr.to_ndarray(format="bgr24", width=self.w, height=self.h))
            except Exception as e:  # noqa: BLE001 - restart on anything
                print(f"[camera] stream error: {e!r}; restarting", flush=True)
            self._kill()
            if not self._stop.is_set():
                time.sleep(1)
