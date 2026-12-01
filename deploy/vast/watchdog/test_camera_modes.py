"""The camera loop measures what a webcam really sends and keeps the fastest way of opening it:
python deploy/vast/watchdog/test_camera_modes.py   (no camera, no GPU: a simulated webcam)"""
import os
import sys
import threading
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
import cv2  # noqa: E402
import numpy as np  # noqa: E402

import app.pipeline as P  # noqa: E402

opened = []


class FakeWebcam:
    """Sends 2 fps when opened through DirectShow with MJPG asked (the slow case seen on a user's
    PC: 467 ms between frames), 30 fps through Media Foundation."""

    def __init__(self, index, api):
        self.api, self.mjpg, self.t = api, False, time.perf_counter()
        opened.append(self)

    def isOpened(self):
        return True

    def set(self, prop, value):
        if prop == cv2.CAP_PROP_FOURCC:
            self.mjpg = True
        return True

    def get(self, prop):
        return {cv2.CAP_PROP_FRAME_WIDTH: 1280, cv2.CAP_PROP_FRAME_HEIGHT: 720, cv2.CAP_PROP_FPS: 30}.get(prop, 0)

    def fps(self):
        return 2.0 if (self.api == cv2.CAP_DSHOW and self.mjpg) else 30.0

    def read(self):
        self.t += 1.0 / self.fps()
        d = self.t - time.perf_counter()
        if d > 0:
            time.sleep(d)
        return True, np.zeros((720, 1280, 3), np.uint8)

    def release(self):
        pass


P.cv2.VideoCapture = FakeWebcam
eng = types.SimpleNamespace(
    s=P.Settings(camera_backend="dshow", resolution="720p", fps=30), stats={}, _stop=threading.Event(),
    _restart_cam=threading.Event(), _in_cond=threading.Condition(), _in_frame=None, _in_time=0.0, _in_seq=0,
    _cam_label="")
for name in ("_camera_modes", "_open_camera", "_capture_loop", "_read_camera"):
    setattr(eng, name, types.MethodType(getattr(P.Engine, name), eng))

modes = eng._camera_modes()
assert modes[0] == ("dshow", True) and ("msmf", True) in modes, modes
th = threading.Thread(target=eng._capture_loop, daemon=True)
th.start()
time.sleep(10)
seq0 = eng._in_seq
time.sleep(2)
rate = (eng._in_seq - seq0) / 2
print("opened:", [("dshow" if c.api == cv2.CAP_DSHOW else "msmf" if c.api == cv2.CAP_MSMF else "any", c.mjpg) for c in opened])
print("camera stat:", eng.stats.get("camera"), "| frames/s now:", rate)
assert opened[0].api == cv2.CAP_DSHOW and opened[1].api == cv2.CAP_MSMF, "tried DirectShow, then Media Foundation"
assert rate > 25, rate
assert eng.stats.get("camera_fps", 0) > 25 and "sending" in eng.stats["camera"], eng.stats

# a settings change (camera restart) reuses the choice without measuring again
n = len(opened)
eng._restart_cam.set()
time.sleep(1.5)
assert len(opened) == n + 1 and opened[-1].api == cv2.CAP_MSMF, "reopened straight in the kept mode"
eng._stop.set()
th.join(timeout=3)
assert not th.is_alive()
print("camera modes: all ok")
