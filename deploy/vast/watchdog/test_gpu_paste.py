"""The GPU paste (app/gpu_paste.py) gives the CPU paste's result: python deploy/vast/watchdog/test_gpu_paste.py
Runs on the GPU when CUDA is there, otherwise the same graph on the CPU."""
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
import onnxruntime as ort  # noqa: E402

from app.blending import paste_back  # noqa: E402
from app.gpu_paste import GpuPaste  # noqa: E402
from app.landmarks import outline_mask  # noqa: E402

g = GpuPaste()                     # CUDA when it loads, else ONNX Runtime runs the same graph on the CPU
print("graph runs on", g.provider)
rng = np.random.default_rng(1)
worst = []
for trial in range(18):
    size = (128, 256, 512)[trial % 3]
    H, W = (1080, 1920) if trial % 2 else (720, 1280)
    frame = cv2.GaussianBlur(rng.integers(0, 256, (H, W, 3), dtype=np.uint8), (0, 0), 2)
    frame = cv2.add(frame, rng.integers(0, 40, (H, W, 3), dtype=np.uint8))     # fine texture too
    crop = cv2.GaussianBlur(rng.uniform(-20, 275, (size, size, 3)).astype(np.float32), (0, 0), 1.5)
    # a face outline mask, as the swap uses, at an angle and size like a real face
    ang = np.radians(rng.uniform(-30, 30))
    face_px = rng.uniform(0.25, 0.45) * H                      # face height in the frame
    k = size / face_px                                          # frame -> crop scale
    cx, cy = rng.uniform(0.35, 0.65) * W, rng.uniform(0.35, 0.65) * H
    R = np.array([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]]) * k
    M = np.hstack([R, (np.array([size / 2, size / 2]) - R @ np.array([cx, cy])).reshape(2, 1)]).astype(np.float32)
    t = np.linspace(0, 2 * np.pi, 40, endpoint=False)
    poly_crop = np.stack([size / 2 + size * 0.33 * np.cos(t), size / 2 + size * 0.4 * np.sin(t)], 1).astype(np.float32)
    IM = cv2.invertAffineTransform(M)
    outline = poly_crop @ IM[:, :2].T + IM[:, 2]
    mask = outline_mask(outline, M, size, 0.3)
    detail = (0.0, 0.4)[trial % 2]
    # trials 12+: the camera's texture over the face (swapper.texture_map), none in a feature hole
    texture = None
    if trial >= 12:
        yy, xx = np.mgrid[:size, :size].astype(np.float32)
        hole = ((xx - size * 0.4) ** 2 + (yy - size * 0.4) ** 2) < (size * 0.1) ** 2
        texture = cv2.GaussianBlur(np.where(hole, 0.0, 0.85).astype(np.float32), (0, 0), size / 64)
    a, b = frame.copy(), frame.copy()
    paste_back(a, crop, M, mask, detail=detail, gpu=False, texture=texture)
    paste_back(b, crop, M, mask, detail=detail, gpu=g, texture=texture)
    d = np.abs(a.astype(np.int16) - b.astype(np.int16))
    changed = (a != frame).any(axis=2).sum()
    worst.append(int(d.max()))
    psnr = cv2.PSNR(a, b)
    print(f"crop {size:3d} frame {W}x{H} detail {detail} texture {texture is not None:d}: changed px {changed:7d} | max diff {d.max():2d} | "
          f"px off by >2: {(d.max(axis=2) > 2).sum():4d} | PSNR {psnr:5.1f} dB")
    assert changed > 1000, "the test must actually paste a face"
    assert psnr > 45 and (d.max(axis=2) > 2).sum() < 0.002 * changed, (psnr, d.max())

# speed (on the GPU this is the point)
size, H, W = 512, 1080, 1920
frame = rng.integers(0, 256, (H, W, 3), dtype=np.uint8)
crop = rng.uniform(0, 255, (size, size, 3)).astype(np.float32)
M = np.array([[0.6, 0, -300], [0, 0.6, -100]], np.float32)
mask = np.zeros((size, size), np.float32); mask[40:-40, 40:-40] = 1
for gpu, name in ((False, "CPU"), (g, "graph")):
    for _ in range(3):
        paste_back(frame, crop, M, mask, detail=0.4, gpu=gpu)
    t0 = time.perf_counter()
    for _ in range(20):
        paste_back(frame, crop, M, mask, detail=0.4, gpu=gpu)
    print(f"{name}: {(time.perf_counter() - t0) / 20 * 1000:.1f} ms per paste (1080p, 512 crop, edge detail)")
print("gpu paste: all ok")
