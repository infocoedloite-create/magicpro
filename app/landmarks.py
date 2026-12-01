"""106-point face landmarks (insightface 2d106det) -> face-shaped swap masks that follow the
real jawline: the swap covers down to the chin and along both sides of the jaw, with a soft edge
only outside the face."""
import cv2
import numpy as np

from .onnx_utils import create_session, input_dtype

# 2d106det contour (jaw) points are indices 0-32; the rest are brows, eyes, nose and mouth.
CONTOUR = list(range(33))
FEATHER_OUTSIDE = True     # soft mask edge outside the jawline (see outline_mask)
# Mouth (verified by drawing the numbered points): outer lip line and inner lip line (the opening).
LIPS_OUTER = [52, 64, 63, 71, 67, 68, 61, 58, 59, 53, 56, 55]
LIPS_INNER = [65, 66, 62, 70, 69, 57, 60, 54]
# Eyes (verified by drawing the numbered points): corners, upper lid, lower lid, per side.
EYES = (
    {"corners": (35, 39), "upper": (41, 40, 42), "lower": (36, 33, 37)},
    {"corners": (89, 93), "upper": (95, 94, 96), "lower": (90, 87, 91)},
)


def eye_openness(pts106):
    """-> (left, right): lid gap / eye width. About 0.25-0.4 open, under 0.1 closed."""
    out = []
    for e in EYES:
        a, b = pts106[e["corners"][0]], pts106[e["corners"][1]]
        width = max(float(np.linalg.norm(a - b)), 1.0)
        gap = np.mean([np.linalg.norm(pts106[u] - pts106[d]) for u, d in zip(e["upper"], e["lower"])])
        out.append(float(gap) / width)
    return tuple(out)


EYE_PATCH = (64, 40)       # aligned eye patch: 1.0 x 0.625 eye widths


def eye_contrast(frame, pts106, side):
    """How much the real eye shows: the spread of brightness in the middle of an eye patch aligned
    on the eye corners, relative to the skin above and below it. An open eye (iris, pupil, white)
    measures about 0.85-1.25, a closed one (lid skin and a lash line) 0.2-0.4, in good and in dim
    webcam light. Needed because the 106-point lids stay apart on a closed eye (measured 0.15-0.25
    lid gap on closed eyes, where 0.05 would be right), so the lid gap alone reads them as open."""
    e = EYES[side]
    a, b = pts106[e["corners"][0]].astype(np.float32), pts106[e["corners"][1]].astype(np.float32)
    if a[0] > b[0]:
        a, b = b, a
    w = float(np.linalg.norm(b - a))
    if w < 6:
        return None
    pw, ph = EYE_PATCH
    c, d = (a + b) / 2, (b - a) / w
    n = np.array([-d[1], d[0]], np.float32)
    src = np.float32([c - d * w * 0.5 - n * w * 0.3125, c + d * w * 0.5 - n * w * 0.3125,
                      c - d * w * 0.5 + n * w * 0.3125])
    M = cv2.getAffineTransform(src, np.float32([[0, 0], [pw, 0], [0, ph]]))
    patch = cv2.warpAffine(frame, M, (pw, ph), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)
    g = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).astype(np.float32) if patch.ndim == 3 else patch.astype(np.float32)
    skin = float(np.median(np.concatenate([g[:5].ravel(), g[-5:].ravel()])))
    band = g[int(ph * 0.3):int(ph * 0.7), int(pw * 0.2):int(pw * 0.8)]
    lo, hi = np.percentile(band, (10, 90))
    return float((hi - lo) / max(skin, 1.0))


def eye_region(pts106, side):
    """An oval over the eye and both lids, sized from the eye corners (still right when the eye is
    a closed slit). -> (polygon in frame coordinates, feather sigma in frame pixels)."""
    e = EYES[side]
    a, b = pts106[e["corners"][0]], pts106[e["corners"][1]]
    width = max(float(np.linalg.norm(a - b)), 1.0)
    d = (b - a) / width
    up = np.array([d[1], -d[0]], np.float32)
    if up[1] > 0:                                   # "up" points towards the brows
        up = -up
    c = (a + b) / 2 + up * width * 0.08            # a little up: the upper lid moves most
    angle = float(np.degrees(np.arctan2(d[1], d[0])))
    poly = cv2.ellipse2Poly((int(round(c[0] * 8)), int(round(c[1] * 8))),
                            (int(width * 0.68 * 8), int(width * 0.42 * 8)), int(round(angle)), 0, 360, 15)
    return (poly.astype(np.float32) / 8.0), width * 0.14


def mouth_polygon(pts106, mode, scale=1.0):
    """'inner' = the mouth opening (teeth, tongue); 'lips' = the whole lips. Frame coordinates.
    Returns (polygon, feather sigma in frame pixels)."""
    idx = LIPS_INNER if mode == "inner" else LIPS_OUTER
    poly = pts106[idx]
    c = poly.mean(axis=0)
    width = float(np.linalg.norm(pts106[61] - pts106[52]))
    grow = (1.15 if mode == "inner" else 1.08) * scale
    return (c + (poly - c) * grow).astype(np.float32), width * (0.05 if mode == "inner" else 0.07)


def polygon_mask(poly, M, size, sigma_frame):
    """Frame-space polygon -> soft mask in an aligned crop (affine M, size x size)."""
    p = poly @ M[:, :2].T + M[:, 2]
    m = np.zeros((size, size), np.float32)
    cv2.fillPoly(m, [np.round(p).astype(np.int32)], 1.0)
    sigma = sigma_frame * float(np.sqrt(abs(np.linalg.det(M[:, :2]))))
    return cv2.GaussianBlur(m, (0, 0), max(sigma, 0.6))


BROWS = (list(range(43, 52)), list(range(97, 106)))


def feature_mask(pts106, M, size):
    """Soft mask (0..1) in an aligned crop over the eyes with their lids, the brows and the lips:
    where the swapped face keeps its OWN fine detail. Elsewhere (skin, beard, stubble) the camera's
    fine texture can replace the swap's (blending.paste_back texture=): the real lash lines, brow
    hairs and lip lines would show double next to the swapped ones."""
    m = np.zeros((size, size), np.float32)
    polys = [eye_region(pts106, side)[0] for side in (0, 1)]
    polys += [cv2.convexHull(pts106[b].astype(np.float32)).reshape(-1, 2) for b in BROWS]
    polys.append(pts106[LIPS_OUTER])
    for p in polys:
        q = p @ M[:, :2].T + M[:, 2]
        cv2.fillPoly(m, [np.round(q).astype(np.int32)], 1.0)
    scale = float(np.sqrt(abs(np.linalg.det(M[:, :2]))))
    eye_w = float(np.linalg.norm(pts106[35] - pts106[39])) * scale
    k = max(3, int(eye_w * 0.25)) | 1                      # a quarter eye width around each feature
    m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    return cv2.GaussianBlur(m, (0, 0), max(0.6, eye_w * 0.12))


class Landmarks106:
    def __init__(self, path):
        self.session = create_session(path, use_trt=False)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.dtype = input_dtype(inp)
        self.size = 192

    def detect(self, img, bbox):
        """bbox x1,y1,x2,y2 in img -> (106, 2) points in img coordinates."""
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
        s = self.size / (max(w, h) * 1.5)
        M = np.array([[s, 0, self.size / 2 - cx * s], [0, s, self.size / 2 - cy * s]], np.float32)
        crop = cv2.warpAffine(img, M, (self.size, self.size), borderValue=0)
        # the model normalises internally (Sub/Mul first): mean 0, std 1
        blob = cv2.dnn.blobFromImage(crop, 1.0, (self.size, self.size), (0, 0, 0), swapRB=True)
        pred = self.session.run(None, {self.input_name: blob.astype(self.dtype, copy=False)})[0][0]
        pts = (pred.reshape(-1, 2).astype(np.float32) + 1) * (self.size // 2)
        IM = cv2.invertAffineTransform(M)
        return pts @ IM[:, :2].T + IM[:, 2]


EAR_INSET = 0.03          # near the ears the mask edge sits this far inside the face contour


def face_outline(pts106, expand=0.06, forehead=0.35, chin=0.0, ears=True):
    """Polygon around the face in frame coordinates: the jaw contour pushed outwards by `expand`
    (fraction of face height) so the jaw edge, chin and sideburns are inside, closed over the
    forehead by lifting the upper contour by `forehead` of the face height. `chin` > 0 adds the
    area below the jaw (under the chin, neck beard): the lower jaw contour copied downwards by
    that fraction of the face height, along the face's own vertical axis (works when the head
    tilts or turns). ears=True keeps the real ears: the push outwards fades to nothing towards the
    two ends of the contour (beside the ears) and the edge there sits a little inside the face."""
    jaw = pts106[CONTOUR]
    top = pts106.min(axis=0)[1]
    bottom = pts106.max(axis=0)[1]
    height = max(bottom - top, 1.0)
    center = pts106.mean(axis=0)
    if ears:
        # 0 at the ear ends of the contour, 1 at the chin, along the face's own down axis
        down = jaw[len(CONTOUR) // 2] - center
        down = down / max(np.linalg.norm(down), 1.0)
        depth = (jaw - center) @ down
        w = np.clip((depth - depth.min()) / max(float(depth.max() - depth.min()), 1.0), 0.0, 1.0)
        w = np.clip((w - 0.15) / 0.45, 0.0, 1.0)
        w = w * w * (3 - 2 * w)                                  # smoothstep
        e = expand * w - EAR_INSET * (1.0 - w)
        out = center + (jaw - center) * (1 + e[:, None])
    else:
        out = center + (jaw - center) * (1 + expand)
    # forehead: copy of the contour's upper part, raised
    upper = out[out[:, 1] < center[1]]
    raised = upper - np.array([0, forehead * height], np.float32)
    parts = [out, raised]
    if chin > 0:
        # face "down" direction: from between the eyes towards the chin point (middle of contour)
        down = jaw[len(CONTOUR) // 2] - center
        down = down / max(np.linalg.norm(down), 1.0)
        lower = out[(out - center) @ down > 0]
        parts.append(lower + down * (chin * height))
    return cv2.convexHull(np.concatenate(parts).astype(np.float32)).reshape(-1, 2)


def outline_mask(outline, M, size, blur=0.3):
    """Rasterise a frame-space outline into an aligned crop (affine M, size x size), feathered."""
    poly = outline @ M[:, :2].T + M[:, 2]
    k = size * 0.5 * blur * 0.25
    if k > 0.5 and FEATHER_OUTSIDE:
        # Put the soft edge OUTSIDE the jaw: grow the sides and chin by 2 sigma before blurring,
        # so the mask is still ~1 at the real jawline and fades over neck/background. With the
        # feather centred on the jaw, the real beard showed through as a second jawline.
        # Only along the jaw and chin: beside the ears (level with the face centre) and on the
        # forehead (hair) the edge stays put, so real ears and hair are never painted over.
        c = poly.mean(axis=0)
        d = poly - c
        r = np.linalg.norm(d, axis=1, keepdims=True).clip(1e-3)
        dy, dx = d[:, 1:2] / r, np.abs(d[:, 0:1]) / r
        # the ears are where the face is widest: a band around that height pulls the edge inwards
        # by 1.5 feather widths, so the soft edge fades on the cheek, not over the ear
        wide = np.abs(d[:, 0]) >= np.abs(d[:, 0]).max() * 0.9
        y_ear = float(poly[wide, 1].mean())
        height = max(float(np.ptp(poly[:, 1])), 1.0)
        ear = np.clip(1.0 - np.abs(poly[:, 1:2] - y_ear) / (0.2 * height), 0.0, 1.0) * dx
        g = np.clip((dy - 0.1) / 0.45, 0.0, 1.0) * (1.0 - ear)        # jaw and chin: grow outwards
        poly = (poly + d / r * (2.0 * k * g - 1.5 * k * ear)).astype(np.float32)
    if k > 2:
        # a wide feather is a smooth ramp: draw and blur at quarter size, then scale up (same
        # result, a fraction of the cost of a ~100 px kernel at 512)
        q = size // 4
        m = np.zeros((q, q), np.float32)
        cv2.fillPoly(m, [np.round(poly / 4 * 16).astype(np.int32)], 1.0, lineType=cv2.LINE_AA, shift=4)
        m = cv2.resize(cv2.GaussianBlur(m, (0, 0), k / 4), (size, size), interpolation=cv2.INTER_LINEAR)
    else:
        m = np.zeros((size, size), np.float32)
        cv2.fillPoly(m, [np.round(poly * 16).astype(np.int32)], 1.0, lineType=cv2.LINE_AA, shift=4)
        if k > 0.5:
            m = cv2.GaussianBlur(m, (0, 0), k)
    # always fade the last few pixels of the crop so its square border never shows
    edge = max(2, size // 64)
    ramp = np.minimum(np.arange(size, dtype=np.float32) + 1, np.arange(size, dtype=np.float32)[::-1] + 1) / edge
    ramp = np.clip(ramp, 0, 1)
    return m * ramp[None, :] * ramp[:, None]
