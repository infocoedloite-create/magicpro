"""Closed eyes keep the real eyelids (app/pipeline.closed_eyes): python deploy/vast/watchdog/test_eyes.py
Synthetic 106-point faces; no models needed."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from app.landmarks import EYES, eye_openness, eye_region  # noqa: E402
from app.pipeline import TrackState, closed_eyes  # noqa: E402


def face(open_ratio, width=40.0):
    """106 points with both eyes `open_ratio` open (lid gap / eye width)."""
    pts = np.zeros((106, 2), np.float32)
    for side, e in enumerate(EYES):
        cx = 200 + (side * 2 - 1) * 45
        a, b = e["corners"]
        pts[a] = (cx - width / 2, 200)
        pts[b] = (cx + width / 2, 200)
        for k, (u, d) in enumerate(zip(e["upper"], e["lower"])):
            x = cx + (k - 1) * width / 4
            pts[u] = (x, 200 - open_ratio * width / 2)
            pts[d] = (x, 200 + open_ratio * width / 2)
    return pts


assert [round(v, 2) for v in eye_openness(face(0.3))] == [0.3, 0.3]


def run(ratios, amount=1.0):
    tr = TrackState()
    out = []
    for r in ratios:
        keeps = closed_eyes(tr, 0, face(r), amount)
        out.append(max([k[2] for k in keeps], default=0.0))
    return out, tr


# open eyes: fully swapped, nothing kept
s, _ = run([0.3] * 10)
assert max(s) == 0.0, s
# naturally narrow eyes (0.2) never count as closing
assert max(run([0.2] * 10)[0]) == 0.0
# eyes closed from the very first frame (a stream that starts with eyes shut) are kept
s, _ = run([0.08] * 5)
assert s[-1] > 0.9, s
# a blink: in within 2 frames, out again within a few, no flicker in between
s, _ = run([0.3] * 5 + [0.05] * 3 + [0.3] * 6)
assert s[4] == 0.0 and s[6] > 0.8 and s[-1] < 0.05, [round(x, 2) for x in s]
# half closed: a partial blend
s, _ = run([0.15] * 6)
assert 0.3 < s[-1] < 0.9, s
# someone with wide eyes (0.4) is learned: their half-closed 0.22 counts as closing
s, tr = run([0.4] * 20 + [0.22] * 6)
assert tr.eye_open[(0, 0)] > 0.35 and s[-1] > 0.2, (tr.eye_open, s[-1])
# the setting scales it, 0 switches it off in the pipeline
assert run([0.05] * 5, amount=0.5)[0][-1] <= 0.5
# the kept region covers the eye and both lids even when the eye is a closed slit
poly, sigma = eye_region(face(0.02), 0)
h = poly[:, 1].max() - poly[:, 1].min()
assert h > 25 and sigma > 4, (h, sigma)
print("eyes: all ok")
