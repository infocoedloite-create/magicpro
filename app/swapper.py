"""Generic InSwapper-family runner.

Works with inswapper_128.onnx / inswapper_128_fp16.onnx out of the box. Other variants
(512, 512 Live, Studio) are picked up the same way: input size and dtype are read from the
model. If a variant needs a different alignment or normalisation, put a sidecar JSON next to
it, e.g. models/swappers/inswapper_512.json:

    {"template": "arcface_128", "normalize": "0_1", "use_emap": true}

template:  arcface_128 (insightface default) | arcface_112 | ffhq
normalize: 0_1 (insightface default) | -1_1
use_emap:  project the ArcFace embedding through the model's emap initialiser
"""
import json
import os
import time
from pathlib import Path

import cv2
import numpy as np

from .align import estimate_affine, template, warp_face
from .batcher import Batcher
from .landmarks import feature_mask, outline_mask, polygon_mask

PASS_SMOOTH = float(os.environ.get("MAGIC_PASS_SMOOTH", "0.5"))   # sigma per 128 px, input of extra passes
DEMOSAIC = float(os.environ.get("MAGIC_DEMOSAIC", "0.3"))         # sigma per 128 px, after pixel boost
SHARPEN_SIGMA = float(os.environ.get("MAGIC_SHARPEN_SIGMA", "1.0"))  # sigma per 128 px of the sharpening pass
PASS_DETAIL = float(os.environ.get("MAGIC_PASS_DETAIL", "1.0"))   # sigma per 128 px: detail kept from pass 1
from .blending import color_match, paste_back
from .onnx_utils import create_session, input_dtype


def features_in(pts106, M, size):
    """landmarks.feature_mask (eyes, brows, lips) for a crop of any size, built at 128 px (cheap)."""
    small = min(size, 128)
    f = feature_mask(pts106, np.asarray(M, np.float32) * np.float32(small / size), small)
    return f if small == size else cv2.resize(f, (size, size), interpolation=cv2.INTER_LINEAR)


def _grey128(img):
    if img.shape[0] != 128:
        img = cv2.resize(img, (128, 128), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(np.clip(img, 0, 255).astype(np.uint8), cv2.COLOR_BGR2GRAY).astype(np.float32)


def texture_need(face, camera):
    """-> 128x128: where the camera has MORE fine texture than the swapped face (aligned crops),
    1 there, falling to camera/face where the swapped face has more (it drew a beard the camera
    doesn't have, or the restorer drew hair and pores: those stay)."""
    def energy(g):
        hp = g - cv2.GaussianBlur(g, (0, 0), 1.0)
        return np.sqrt(cv2.GaussianBlur(hp * hp, (0, 0), 3.0))
    return np.clip((energy(_grey128(camera)) + 0.5) / (energy(_grey128(face)) + 0.5), 0.0, 1.0)


def texture_map(pts106, M, size, strength, face=None, camera=None):
    """Crop-space weight of the camera's own fine texture (blending.paste_back texture=): strength
    on skin, beard and stubble, none on the eyes, brows and lips, which keep the swapped face's
    detail; with face/camera crops, only as much as the camera has more texture (texture_need).
    All at 128 px, one resize at the end (about 1 ms per face at any crop size)."""
    if strength <= 0:
        return None
    t = (1.0 - feature_mask(pts106, np.asarray(M, np.float32) * np.float32(128 / size), 128)) * np.float32(min(strength, 1.0))
    if face is not None:
        t *= texture_need(face, camera)
    return t if size == 128 else cv2.resize(t, (size, size), interpolation=cv2.INTER_LINEAR)


def keep_factor(keeps, M, size):
    """Mask multiplier that shows the real frame in kept regions. keeps: (polygon, sigma) or a list
    of (polygon, sigma[, strength]); strength 0..1 blends partly (a half-closed eye)."""
    if isinstance(keeps, tuple):
        keeps = [keeps]
    f = np.ones((size, size), np.float32)
    for k in keeps:
        strength = k[2] if len(k) > 2 else 1.0
        if strength > 0.01:
            f *= 1.0 - strength * polygon_mask(k[0], M, size, k[1])
    return f


def eye_keeps_into(out, crop, eyes, M, size):
    """Closed eyes stay closed: the real eyelids go INTO the swapped crop, in the swapped face's colour.
    Pasting the camera's own pixels showed an oval: real webcam light (a screen's blue on one side,
    dim exposure) is not the swapped face's. So only the real eye area's BRIGHTNESS is kept (lid shape,
    lash line), matched in level to the swapped skin on a ring around the eye; its COLOUR is the swapped
    skin's, plus half of the real colour variation (lash line, lid crease). eyes: [(polygon, sigma,
    strength)] from pipeline.closed_eyes."""
    for poly, sigma, strength in eyes:
        if strength <= 0.01:
            continue
        m = polygon_mask(poly, M, size, sigma)
        core = (m > 0.05).astype(np.uint8)
        ys, xs = np.nonzero(core)
        if not len(ys):
            continue
        k = max(7, int(size * 0.09)) | 1                     # ring about half an eye height wide
        x0, x1 = max(xs.min() - k, 0), min(xs.max() + k + 1, size)
        y0, y1 = max(ys.min() - k, 0), min(ys.max() + k + 1, size)
        c, mm = core[y0:y1, x0:x1], m[y0:y1, x0:x1]
        ring = (cv2.dilate(c, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))) > 0) & (c == 0)
        if ring.sum() < 8:
            continue
        o = np.clip(out[y0:y1, x0:x1], 0, 255).astype(np.float32)
        ol = cv2.cvtColor(o * (1 / 255.0), cv2.COLOR_BGR2LAB)
        rl = cv2.cvtColor(crop[y0:y1, x0:x1].astype(np.float32) * (1 / 255.0), cv2.COLOR_BGR2LAB)
        o_ring, r_ring = ol[ring].mean(axis=0), rl[ring].mean(axis=0)
        lid = np.empty_like(rl)
        lid[..., 0] = rl[..., 0] * float(np.clip((o_ring[0] + 1.0) / (r_ring[0] + 1.0), 0.6, 1.8))
        # The lid keeps the swapped skin's full colour; only the really dark lash line fades to neutral
        # (not red-brown). Fading with any darkness turned the whole closed lid grey, which reads as a
        # dark green patch next to warm skin (measured on a webcam: lid chroma 3.6 against skin 8.1,
        # a* 5.7 greener). The real colour variation is taken at a quarter: at half, the webcam's own
        # cast in the lid fold came through as green.
        rel = lid[..., 0] / max(float(o_ring[0]), 1.0)
        tone = np.clip((rel - 0.35) / 0.4, 0.0, 1.0)[..., None]
        lid[..., 1:] = o_ring[1:] * tone + (rl[..., 1:] - r_ring[1:]) * 0.25 * tone
        lid = cv2.cvtColor(lid, cv2.COLOR_LAB2BGR) * 255.0
        w = (min(1.0, strength) * mm)[..., None]
        out[y0:y1, x0:x1] = o * (1.0 - w) + lid * w
    return out


def load_emap(path: Path):
    side = path.with_name(path.stem + ".emap.npy")
    if side.exists():
        arr = np.load(side)
        return arr if arr.size else None
    import onnx
    from onnx import numpy_helper
    model = onnx.load(str(path))
    emap = None
    if model.graph.initializer:
        last = model.graph.initializer[-1]
        if list(last.dims) == [512, 512]:
            emap = numpy_helper.to_array(last).astype(np.float32)
    try:
        np.save(side, emap if emap is not None else np.zeros(0, np.float32))
    except OSError:
        pass
    return emap


class FaceSwapper:
    def __init__(self, path):
        self.path = Path(path)
        self.name = self.path.stem
        side = self.path.with_suffix(".json")
        opts = json.loads(side.read_text()) if side.exists() else {}

        # models/batched/<name>.onnx (made by tools/make_batchable.py) accepts many crops per call
        batched = self.path.parent.parent / "batched" / self.path.name
        model = batched if batched.exists() else self.path
        shapes = None
        if batched.exists():   # TensorRT profile: 1..32 crops per call, tuned for 16 (512 pixel boost)
            import onnx
            g = onnx.load(str(model), load_external_data=False).graph
            shapes = {}
            for i in g.input:
                d = [x.dim_value for x in i.type.tensor_type.shape.dim][1:]
                shapes[i.name] = ((1, *d), (16, *d), (32, *d))
        # No TensorRT by default: in FP16 it destroys InSwapper's identity transfer (similarity to the
        # source 0.06 instead of 0.63, the face stays the original), and in FP32 it is slower than CUDA.
        # A sidecar {"tensorrt": true, "trt_exclude": "ReduceMean,Sqrt,Div,Gemm,Sub,Mul,Add"} runs the
        # convolutions in TensorRT FP16 and leaves the identity (AdaIN) layers to CUDA in the model's own
        # precision: measured on an RTX 5070 with the full-precision model, the 4-crop HD Live call went
        # from 30.6 ms (FP16 model, CUDA) to 17 ms, with the same distance to the full-precision output
        # (mean 0.23 / max 4 levels of 255, against 0.22 / 4 for the FP16 model).
        exclude = opts.get("trt_exclude") or None
        use_trt = bool(opts.get("tensorrt", False))
        self.session = create_session(model, trt_shapes=None if exclude else shapes, use_trt=use_trt,
                                      trt_exclude=exclude)
        ins = self.session.get_inputs()
        self.batchable = not isinstance(ins[0].shape[0], int)
        if use_trt and exclude and self.session.get_providers()[0] == "TensorrtExecutionProvider":
            self._trt_range(model)
        tgt = [i for i in ins if len(i.shape) == 4]
        src = [i for i in ins if len(i.shape) != 4]
        if len(tgt) != 1 or len(src) != 1:
            raise RuntimeError(f"{self.name}: expected one image input and one embedding input")
        self.t_in, self.s_in = tgt[0], src[0]
        self.t_dtype, self.s_dtype = input_dtype(self.t_in), input_dtype(self.s_in)
        dim = self.t_in.shape[2]
        self.size = int(opts.get("size", dim if isinstance(dim, int) else 128))
        self.out_name = self.session.get_outputs()[0].name
        self.template_kind = opts.get("template", "arcface_128")
        self.template = template(self.template_kind, self.size)
        self._boost_templates = {1: self.template}
        self.signed = opts.get("normalize", "0_1") == "-1_1"
        self.emap = load_emap(self.path) if opts.get("use_emap", True) else None
        self.provider = self.session.get_providers()[0]
        # one dispatcher runs the GPU calls of every stream in this process, batched
        self._batcher = Batcher(self._run_rows, max_items=32, name=f"batch-{self.name}") if self.batchable else None
        self.nonfinite = 0                      # frames whose output had NaN/inf (FP16 failing on this GPU)
        self._warmup()

    def _run_rows(self, items):
        """items: [(blob (n,3,s,s), latents (n,512))] from several streams -> list of outputs."""
        blob = np.concatenate([b for b, _ in items])
        lat = np.concatenate([lt for _, lt in items])
        outs = []
        for i in range(0, len(blob), 32):          # TensorRT profile max batch
            outs.append(self.session.run([self.out_name], {self.t_in.name: blob[i:i + 32],
                                                           self.s_in.name: lat[i:i + 32]})[0])
        pred = np.concatenate(outs)
        res, k = [], 0
        for b, _ in items:
            res.append(pred[k:k + len(b)])
            k += len(b)
        return res

    def _trt_range(self, model):
        """A TensorRT engine split around excluded layers takes its batch range from the shapes it has
        seen, and rebuilds (tens of seconds, frozen video) on a batch size outside it. Run the
        smallest and largest batch once now, so every later batch (1..32 crops) is in range. The
        engines are cached in models/.trt_cache, so this is slow only the first time."""
        if not self.batchable:
            return
        t = time.perf_counter()
        ins = self.session.get_inputs()
        for n in (1, 32):
            feeds = {}
            for i in ins:
                shape = [n] + [d if isinstance(d, int) else 1 for d in i.shape[1:]]
                feeds[i.name] = np.zeros(shape, input_dtype(i))
            self.session.run(None, feeds)
        print(f"[model] {Path(model).stem}: TensorRT ready for 1-32 crops in {time.perf_counter() - t:.1f}s", flush=True)

    def _warmup(self):
        blank = np.zeros((self.size, self.size, 3), np.uint8)
        self._infer(blank, self.latent(np.ones(512, np.float32) / np.sqrt(512)))

    def latent(self, embedding):
        lat = embedding.reshape(1, -1).astype(np.float32)
        if self.emap is not None and self.emap.shape[0] == lat.shape[1]:
            lat = lat @ self.emap
            lat /= np.linalg.norm(lat)
        return lat

    def _infer(self, crop, latent):
        return self._infer_many([crop], latent)[0]

    def _infer_many(self, crops, latent):
        """Swap several aligned crops (same identity). One GPU call when the model is batchable."""
        if not self.batchable and len(crops) > 1:
            return [self._infer_many([c], latent)[0] for c in crops]
        if self.signed:
            blob = cv2.dnn.blobFromImages(crops, 1 / 127.5, (self.size, self.size), (127.5, 127.5, 127.5), swapRB=True)
        else:
            blob = cv2.dnn.blobFromImages(crops, 1 / 255.0, (self.size, self.size), (0, 0, 0), swapRB=True)
        lat = np.repeat(latent.reshape(1, -1), len(crops), axis=0).astype(self.s_dtype, copy=False)
        blob = blob.astype(self.t_dtype, copy=False)
        if self._batcher is not None:
            pred = self._batcher((blob, lat))
        else:
            pred = self.session.run([self.out_name], {self.t_in.name: blob, self.s_in.name: lat})[0]
        pred = pred.astype(np.float32).transpose(0, 2, 3, 1)
        if not np.isfinite(pred).all():
            # half precision failing on this GPU (black face): the engine moves to the full-precision
            # model; this frame gets neutral values instead of NaN
            self.nonfinite += 1
            pred = np.nan_to_num(pred, nan=0.0, posinf=1.0, neginf=0.0)
        if self.signed:
            pred = (pred + 1.0) * 0.5
        pred = np.clip(pred, 0, 1)[..., ::-1] * 255.0
        return [np.ascontiguousarray(p) for p in pred]

    def output_size(self, boost=1):
        return self.size * boost

    def swap_into(self, frame, kps, latent, mask, color_strength=0.0, boost=1, outline=None,
                  outline_blur=0.3, keep=None, zoom=1.0, keep_poly=None, edge_detail=0.0, passes=1, sharpness=0.0, visible=None,
                  texture=None):
        """boost > 1 = pixel boost: align the face at size*boost, split it into boost x boost
        interleaved sub-images of the model's native size, swap each and re-interleave. Gives a
        real 256/512 swap from a 128 model (mask must be output_size(boost) square).
        outline: face polygon in frame coordinates -> a face-shaped mask that follows the jaw
        (replaces the square `mask`); keep: crop-space multiplier (e.g. keep the real mouth).
        zoom < 1 aligns the face smaller in the crop, so more chin and jaw get repainted.
        texture: (106 landmarks, strength) -> the camera's fine texture (skin, beard, stubble) over
        the face, the swap's own detail on eyes, brows and lips (texture_map)."""
        size = self.size * boost
        key = (boost, round(zoom, 3))
        tmpl = self._boost_templates.get(key)
        if tmpl is None:
            tmpl = template(self.template_kind, size)
            if zoom != 1.0:
                c = np.float32(size / 2)
                tmpl = (c + (tmpl - c) * np.float32(zoom)).astype(np.float32)
            self._boost_templates[key] = tmpl
        M = estimate_affine(kps, tmpl)
        eyes = []
        if outline is not None:
            mask = outline_mask(outline, M, size, outline_blur)
            if keep_poly is not None:           # real mouth (as it is) / eyelids (in the face's tone)
                kp = [keep_poly] if isinstance(keep_poly, tuple) else list(keep_poly)
                eyes = [k for k in kp if len(k) > 2]
                others = [k for k in kp if len(k) <= 2]
                if others:
                    mask = mask * keep_factor(others, M, size)
            elif keep is not None:
                mask = mask * keep
        if visible is not None:                 # hands, phones in front of the face stay real
            from .occluder import visible_in
            mask = mask * visible_in(visible, M, size, outline)
        crop = warp_face(frame, M, size)
        out = self._swap_crop(crop, latent, boost)
        if passes > 1:
            first = out
            for _ in range(passes - 1):
                # extra passes re-swap the swapped crop directly in crop space (one paste at the end,
                # no double resampling). The model's own fine grid artifacts are smoothed out of its
                # input first, otherwise feeding it its own output amplifies them into blocks.
                src = cv2.GaussianBlur(out, (0, 0), PASS_SMOOTH * boost)
                out = self._swap_crop(np.clip(src + 0.5, 0, 255).astype(np.uint8), latent, boost)
            # ...and each pass came out softer (smoothed input, the model smooths too): the likeness
            # of the last pass with the first pass's fine detail (eyes, lips, lashes stay crisp)
            sig = PASS_DETAIL * boost
            out = cv2.GaussianBlur(out, (0, 0), sig) + (first - cv2.GaussianBlur(first, (0, 0), sig))
        if color_strength > 0:
            out = color_match(out, crop, mask, color_strength)
        feats = features_in(texture[0], M, size) if (texture and sharpness > 0) else None
        if sharpness > 0:
            # crisp face without the enhancer: unsharp mask on the swapped crop (about 1 ms), at a
            # scale above the model's pixel grid so it brings out features, not blocks. With the
            # camera's texture on the skin only the eyes, brows and lips need it (sharpening the
            # whole crop also sharpened the tone step at the mask edge into a visible line)
            soft = cv2.GaussianBlur(out, (0, 0), SHARPEN_SIGMA * boost)
            sharp = np.clip(cv2.addWeighted(out, 1.0 + sharpness, soft, -sharpness, 0), 0, 255)
            out = sharp if feats is None else out + feats[..., None] * (sharp - out)
        if eyes:
            out = eye_keeps_into(np.ascontiguousarray(out, dtype=np.float32), crop, eyes, M, size)
        paste_back(frame, out, M, mask, detail=edge_detail,
                   texture=texture_map(texture[0], M, size, texture[1], out, crop) if texture else None)

    def _swap_crop(self, crop, latent, boost):
        if boost == 1:
            return self._infer(crop, latent)
        size = crop.shape[0]
        out = np.empty((size, size, 3), np.float32)
        cells = [(i, j) for i in range(boost) for j in range(boost)]
        results = self._infer_many([np.ascontiguousarray(crop[i::boost, j::boost]) for i, j in cells], latent)
        for (i, j), r in zip(cells, results):
            out[i::boost, j::boost] = r
        # the interleaved sub-swaps never line up exactly: a very light blur (under one source
        # pixel) removes the checkerboard ("mosaic") it leaves in fine texture like beard
        return cv2.GaussianBlur(out, (0, 0), DEMOSAIC * boost)
