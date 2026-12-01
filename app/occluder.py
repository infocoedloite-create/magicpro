"""Hands, phones and other things in front of the face stay real.

FaceOcc (U-Net / ResNet18, MIT licence, https://huggingface.co/mertakin/FaceOcc, based on FaceOcc by
Xiangnan Yin and Liming Chen) marks which pixels of an aligned face crop are visible face. The swap
and enhancer masks are multiplied by it, so whatever covers the face is never painted over.
models/occluder/faceocc.onnx is made once with tools/export_faceocc.py. About 1 ms per face.
"""
import cv2
import numpy as np

from .align import estimate_affine, template
from .onnx_utils import create_session

SIZE = 256
ZOOM = 0.7            # face framing in the 256 crop: forehead to chin with a margin (chosen on test frames)
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)


class FaceOccluder:
    def __init__(self, path):
        # TensorRT FP16 when available: the same mask (max difference 0.004 of 1 against full
        # precision on test faces), 2.3x faster (1.9 -> 0.8 ms on a Blackwell GPU)
        import onnxruntime as ort
        name = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"]).get_inputs()[0].name
        self.session = create_session(path, trt_shapes={name: ((1, 3, SIZE, SIZE),) * 3})
        self.input_name = self.session.get_inputs()[0].name
        self.provider = self.session.get_providers()[0]
        self.template = ((template("arcface_128", SIZE) - SIZE / 2) * ZOOM + SIZE / 2).astype(np.float32)

    def visible(self, frame, kps):
        """-> (probability the pixel is visible face, SIZE x SIZE float32; M frame -> that crop)."""
        M = estimate_affine(kps, self.template)
        crop = cv2.warpAffine(frame, M, (SIZE, SIZE), borderMode=cv2.BORDER_REPLICATE)
        x = (cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0 - MEAN) / STD
        logits = self.session.run(None, {self.input_name: x.transpose(2, 0, 1)[None]})[0][0, 0]
        p = 1.0 / (1.0 + np.exp(-logits))
        # firm inside, soft only at the boundary: a clean edge around fingers without a halo
        p = np.clip((p - 0.3) / 0.4, 0.0, 1.0)
        return cv2.GaussianBlur(p, (0, 0), 1.5).astype(np.float32), M


def visible_in(visible, M, size, outline=None):
    """Warp a visible-face map (from FaceOccluder.visible) into another aligned crop (frame -> crop M).
    With a face outline (frame coordinates) only what covers the face INSIDE it is cut out: the
    model also calls the neck "not face", and the swap's soft edge over the neck must stay."""
    p, Mo = visible
    Io = cv2.invertAffineTransform(Mo)
    A = M[:, :2] @ Io[:, :2]
    T = np.hstack([A, (M[:, :2] @ Io[:, 2] + M[:, 2]).reshape(2, 1)]).astype(np.float32)
    # outside the occluder's crop nothing is known to cover the face
    v = cv2.warpAffine(p, T, (size, size), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=1.0)
    if outline is None:
        return v
    inside = np.zeros((size, size), np.float32)
    poly = outline @ M[:, :2].T + M[:, 2]
    cv2.fillPoly(inside, [np.round(poly * 16).astype(np.int32)], 1.0, lineType=cv2.LINE_AA, shift=4)
    inside = cv2.GaussianBlur(inside, (0, 0), max(size * 0.012, 1.0))
    return 1.0 - (1.0 - v) * inside
