"""The swap mask stops short of the ears (app/landmarks.face_outline): python deploy/vast/watchdog/test_ears.py"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from app.landmarks import CONTOUR, face_outline, outline_mask  # noqa: E402

# a U-shaped jaw contour: ends (0 and 32) beside the ears at y=200, chin (16) at y=400
pts = np.zeros((106, 2), np.float32)
for i in CONTOUR:
    a = np.pi * i / 32                      # 0 .. pi
    pts[i] = (300 - 120 * np.cos(a), 200 + 200 * np.sin(a))
pts[33:] = (300, 180)                       # the rest near the face centre (eyes, nose)


def extent(poly, y, side):
    row = poly[np.abs(poly[:, 1] - y) < 25]
    return row[:, 0].min() if side == "left" else row[:, 0].max()


old = face_outline(pts, expand=0.08, ears=False)
new = face_outline(pts, expand=0.08, ears=True)
# beside the ears: the old mask went outside the contour, the new one stays inside it
assert extent(old, 205, "left") < 180 - 2 and extent(new, 205, "left") >= 180, (extent(old, 205, "left"), extent(new, 205, "left"))
assert extent(old, 205, "right") > 420 + 2 and extent(new, 205, "right") <= 420
# the chin is still covered past the contour, as before
assert new[:, 1].max() > 400 + 5 and abs(new[:, 1].max() - old[:, 1].max()) < 2

# the soft edge grows outwards along the jaw and chin only, not beside the ears
M = np.array([[0.5, 0, 0], [0, 0.5, 0]], np.float32)   # frame -> 256 px crop
m = outline_mask(new, M, 256, blur=0.3)
ear_y, chin_x = 103, 150
assert m[ear_y, int(180 * 0.5) - 6] < 0.15, m[ear_y, int(180 * 0.5) - 6]      # left of the left ear end: barely touched
assert m[int(400 * 0.5) + 3, chin_x] > 0.5                                      # just below the chin: still swapped
print("ears: all ok")
