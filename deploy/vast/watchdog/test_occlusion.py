"""Hands and objects in front of the face stay real (app/occluder.py): python deploy/vast/watchdog/test_occlusion.py"""
import inspect
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from app.occluder import SIZE, visible_in  # noqa: E402

# a visible-face map in the occluder's 256 crop: a "hand" (0) over the lower right quarter
p = np.ones((SIZE, SIZE), np.float32)
p[128:, 128:] = 0.0
Mo = np.array([[0.5, 0, 0], [0, 0.5, 0]], np.float32)          # frame (512 px) -> occluder crop

# the same map in a swap crop with a different scale and shift: frame -> 128 px crop of x,y in 128..384
M = np.array([[0.5, 0, -64], [0, 0.5, -64]], np.float32)
v = visible_in((p, Mo), M, 128)
# the hand covers frame x, y >= 256
assert v[int(200 * 0.5 - 64), int(200 * 0.5 - 64)] > 0.99                     # frame 200,200: face
assert v[int(300 * 0.5 - 64), int(300 * 0.5 - 64)] < 0.01                     # frame 300,300: hand
assert v[int(300 * 0.5 - 64), int(200 * 0.5 - 64)] > 0.99                     # frame x200,y300: face
# outside the occluder's crop nothing is known to cover the face: left as it was
M2 = np.array([[0.5, 0, 200], [0, 0.5, 200]], np.float32)
assert visible_in((p, Mo), M2, 128)[10, 10] > 0.99

# with a face outline, only what covers the face INSIDE it is cut: the "not face" neck below the
# outline keeps the swap's soft edge
outline = np.array([[100, 100], [400, 100], [400, 300], [100, 300]], np.float32)   # frame coords
p2 = np.ones((SIZE, SIZE), np.float32)
p2[int(250 * 0.5):, :] = 0.0                    # "not face" from frame y=250 down (hand + neck)
Mi = np.array([[0.25, 0, 0], [0, 0.25, 0]], np.float32)          # frame -> 128 crop
gated = visible_in((p2, Mo), Mi, 128, outline)
assert gated[int(280 * 0.25), int(250 * 0.25)] < 0.05            # inside the outline: cut (hand)
assert gated[int(380 * 0.25), int(250 * 0.25)] > 0.95            # below the outline: kept (neck edge)
assert gated[int(150 * 0.25), int(250 * 0.25)] > 0.99            # upper face: untouched

# the swap and the enhancer both take it
from app.enhancer import FaceEnhancer  # noqa: E402
from app.swapper import FaceSwapper  # noqa: E402
assert "visible" in inspect.signature(FaceSwapper.swap_into).parameters
assert "visible" in inspect.signature(FaceEnhancer.enhance_into).parameters

# the setting is on by default, and the studio has a switch for it
from app.pipeline import Settings  # noqa: E402
assert Settings().occlusion is True
html = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "static", "index.html"), encoding="utf-8").read()
assert 'data-key="occlusion"' in html

# the real model, when it is here (models/ is not in git)
from app import config  # noqa: E402
path = config.MODELS / "occluder" / "faceocc.onnx"
if path.exists():
    from app.occluder import FaceOccluder
    occ = FaceOccluder(path)
    frame = np.full((480, 640, 3), 128, np.uint8)
    kps = np.array([[280, 220], [360, 220], [320, 260], [290, 300], [350, 300]], np.float32)
    prob, Mx = occ.visible(frame, kps)
    assert prob.shape == (SIZE, SIZE) and prob.dtype == np.float32 and 0 <= prob.min() <= prob.max() <= 1
    print("occlusion: model checked")
print("occlusion: all ok")
