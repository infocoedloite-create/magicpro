"""Live pipeline: camera thread -> GPU swap thread -> virtual camera + MJPEG preview.

Latency design:
  * the camera thread always keeps only the newest frame (stale frames are dropped, never queued)
  * the processing thread works on the newest frame and hands it straight to the outputs
  * preview JPEGs are encoded per viewer, downscaled, outside the processing thread
"""
import json
import os
import tempfile
import threading
import time
import traceback
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import cv2
import numpy as np

from . import batcher, codec, config
from .blending import draw_label, mouth_mask, swap_mask
from .landmarks import Landmarks106, eye_contrast, eye_openness, eye_region, face_outline, mouth_polygon
from .enhancer import FaceEnhancer
from .fpsguard import FpsGuard, quality_at
from .occluder import FaceOccluder
from .face import FaceDetector, FaceRecognizer, KpsSmoother
from .library import FaceLibrary
from .onnx_utils import fp16_reliable, runtime_info
from .swapper import FaceSwapper

RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080)}


def fit_resolution(frame, resolution):
    """Scale to the chosen resolution keeping the camera's own shape: a phone held upright stays
    portrait (720x1280), a 4:3 webcam stays 4:3 (960x720). Stretching every frame to 16:9 used to
    squash faces. Sides are even, as H.264 needs."""
    w, h = RESOLUTIONS.get(resolution, RESOLUTIONS["720p"])
    fh, fw = frame.shape[:2]
    if fh > fw:
        w, h = h, w
    scale = min(w / fw, h / fh)
    tw, th = int(round(fw * scale)) & ~1, int(round(fh * scale)) & ~1
    if (tw, th) == (fw, fh):
        return frame
    return cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
STATS_DIR = Path(tempfile.gettempdir()) / f"magicpro-stats-{config.PORT}"
RESTART_KEYS = {"camera", "camera_backend", "resolution", "fps"}


@dataclass
class Settings:
    # capture / output
    input_source: str = "browser"      # browser (webcam streamed from the page) | server (camera on this machine)
    stream_quality: int = 85           # JPEG quality (fallback mode for browsers without WebCodecs)
    stream_bitrate_mbps: float = 4.0   # H.264 bitrate, both directions (ceiling: the page lowers it on a busy link)
    camera: int = 0
    camera_backend: str = "dshow"      # dshow | msmf | any
    resolution: str = "720p"           # 1080p doubles the data per frame: more delay on most links
    fps: int = 30
    mirror: bool = False
    virtual_cam: bool = True
    # identity
    source_ids: list = field(default_factory=list)
    swap_enabled: bool = True
    swapper: str = ""
    many_faces: bool = False
    swap_passes: int = 1               # 2 = swap again in crop space: measured only +0.01 likeness
    mask_mode: str = "face"            # face = follows the real jawline (106 landmarks) | box = square crop
    face_mask_expand: float = 0.08     # push the face mask past the jaw edge (fraction of face height)
    chin_extend: float = 0.04          # also cover below the jaw: under the chin, neck beard
    swap_zoom: float = 0.9             # < 1 repaints more chin/jaw around the face (less detail)
    edge_detail: float = 0.4           # real skin texture in the mask edge (no blurry halo); higher
                                       # shows more of the real beard outside the jaw
    camera_detail: float = 0.85        # the camera's own fine texture (skin, beard, stubble) over the
                                       # swapped face: camera-sharp, no blocks, no edge (0 = off)
    occlusion: bool = True             # hands, phones and objects in front of the face stay real
    keep_ears: bool = True             # the swap mask stops short of the ears (real ears stay)
    eyes_keep: float = 1.0             # real eyelids show through when the eyes close (0 = off)
    mouth_keep: str = "inner"          # off | inner (real teeth + tongue) | lips (real lips too)
    # detection / tracking (side views: lower threshold, a few hold frames)
    det_size: int = 640
    det_thresh: float = 0.35
    smoothing: float = 0.5
    hold_frames: int = 4               # (older setting, replaced by hold_ms)
    track_thresh: float = 0.3          # score needed to KEEP a face already being tracked
    hold_ms: int = 600                 # keep swapping at the last position through a miss this long
    # blending
    mask_blur: float = 0.3             # higher blends more of the real face back in (weaker swap)
    mask_top: int = 0
    mask_bottom: int = 0
    mask_left: int = 0
    mask_right: int = 0
    mouth_mask: bool = False
    mouth_size: float = 1.0
    color_match: float = 0.0
    # enhancer
    enhancer: str = ""
    enhancer_blend: float = 0.8
    enhancer_fidelity: float = 0.7
    skin_texture: float = 0.7          # natural pores and micro-contrast after the enhancer (0 = off)
    sharpness: float = 0.5             # crisp swapped face without the enhancer (unsharp mask, 0 = off)
    # preview / disclosure
    preview_width: int = 960
    preview_quality: int = 80
    disclosure_label: bool = True


def pretty(stem):
    words = stem.replace("-", "_").split("_")
    fix = {"inswapper": "InSwapper", "fp16": "FP16", "gfpgan": "GFPGAN", "gpen": "GPEN",
           "bfr": "BFR", "codeformer": "CodeFormer"}
    return " ".join(fix.get(w.lower(), w.capitalize()) for w in words if w)


def list_models(folder):
    return [{"id": p.stem, "name": pretty(p.stem), "size_mb": round(p.stat().st_size / 2**20)}
            for p in sorted(folder.glob("*.onnx"))]


# High-resolution swap presets built on inswapper_128 with pixel boost. A real .onnx file with the
# same id in models/swappers takes precedence over the preset.
SWAP_PRESETS = {
    "inswapper_512_live": {"base": "inswapper_128_fp16", "boost": 2, "name": "InSwapper 512 Live",
                           "detail": "256 px swap, fast"},
    "inswapper_512": {"base": "inswapper_128_fp16", "boost": 4, "name": "InSwapper 512",
                      "detail": "512 px swap"},
    "inswapper_studio": {"base": "inswapper_128", "boost": 4, "name": "InSwapper Studio",
                         "detail": "512 px, full precision + skin tone match", "color_match": 0.6},
}


def list_swappers():
    files = list_models(config.SWAPPERS)
    ids = {m["id"] for m in files}
    presets = [{"id": k, "name": v["name"], "detail": v["detail"]}
               for k, v in SWAP_PRESETS.items() if v["base"] in ids and k not in ids]
    return files + presets


def _full_precision_on_trt():
    """True when inswapper_128 (full precision) runs on TensorRT through its sidecar
    (swapper.py: FP16 convolutions, identity layers kept out): then it is both faster than the FP16
    model on CUDA and as close to full precision, so the pixel-boost presets use it."""
    if not hasattr(_full_precision_on_trt, "v"):
        v = False
        try:
            side = config.SWAPPERS / "inswapper_128.json"
            o = json.loads(side.read_text()) if side.exists() else {}
            if o.get("tensorrt") and o.get("trt_exclude") and (config.SWAPPERS / "inswapper_128.onnx").exists():
                from .onnx_utils import tensorrt_available
                v = tensorrt_available()
        except (OSError, ValueError):
            v = False
        _full_precision_on_trt.v = v
    return _full_precision_on_trt.v


def resolve_swapper(name):
    """-> (model file id, pixel boost, preset colour match)"""
    p = SWAP_PRESETS.get(name)
    if p and not (config.SWAPPERS / f"{name}.onnx").exists():
        base = "inswapper_128" if p["base"] == "inswapper_128_fp16" and _full_precision_on_trt() else p["base"]
        return base, p["boost"], p.get("color_match", 0.0)
    return name, 1, 0.0


# The most frames per second a stream is processed at: streams and calls don't gain from more, and
# every extra frame is GPU time another user's stream could use (MAGIC_MAX_FPS to change it)
MAX_FPS = int(os.environ.get("MAGIC_MAX_FPS", "30"))
# Camera frames of the PC's own camera processed at once (see Engine._process_loop)
CAMERA_WORKERS = max(1, int(os.environ.get("MAGIC_CAMERA_WORKERS", "6")))
# Closed eyes: the swap model paints the swapped face's eyes open even when the real ones close.
# Measure each eye's openness against this person's own open level and, as it closes, show the
# real eyelids (blend starts at EYE_FROM closed and is full at EYE_FULL). The open level starts at
# a typical open eye (EYE_OPEN, lid gap / eye width) and only rises with what this person shows, so
# a stream that starts with the eyes half shut still gets them right.
EYE_FROM, EYE_FULL, EYE_OPEN = 0.3, 0.6, 0.26
# The 106-point lids stay apart on a closed eye (user frames 2026-11-30: lid gap 0.15-0.26 with the
# eyes shut, read as 0-42 % closed), so how the real eye LOOKS decides too: eye_contrast() against
# this person's own open-eye contrast (starts at EYE_C_OPEN, rises with what the stream shows, sinks
# back slowly). Below EYE_C_FROM of it the real eyelids start to show, below EYE_C_FULL they are
# complete. Measured: open 0.84-1.24, closed 0.22-0.38, nearly closed 0.37-0.60. A narrow but open
# eye still shows its iris (high contrast), so it never counts as closing.
EYE_C_OPEN, EYE_C_FROM, EYE_C_FULL = 0.8, 0.75, 0.45


def closed_eyes(track, face_i, pts, amount=1.0, frame=None):
    """-> keep regions [(polygon, sigma, strength)] for the eyes that are closing.
    frame: the real camera frame (before the swap) for the eye-appearance check."""
    keeps = []
    for side, ratio in enumerate(eye_openness(pts)):
        key = (face_i, side)
        base = track.eye_open.get(key, EYE_OPEN)
        if ratio > base:
            base = min(base * 0.8 + ratio * 0.2, 0.5)                       # wider eyes than usual: learn
        track.eye_open[key] = base
        closed = 1.0 - ratio / max(base, 1e-3)
        want = float(np.clip((closed - EYE_FROM) / (EYE_FULL - EYE_FROM), 0.0, 1.0))
        c = eye_contrast(frame, pts, side) if frame is not None else None
        if c is not None:
            cb = track.eye_contrast.get(key, EYE_C_OPEN)
            if c > cb:
                cb = min(cb + (c - cb) * 0.2, 1.4)                          # this person's open eye: learn
            else:
                cb = max(cb - (cb - c) * 0.001, EYE_C_OPEN * 0.75)          # lighting changed: very slowly
            track.eye_contrast[key] = cb
            looks = float(np.clip((EYE_C_FROM - c / cb) / (EYE_C_FROM - EYE_C_FULL), 0.0, 1.0))
            want = max(want, looks)
        want *= min(1.0, amount)
        prev = track.eye_keep.get(key, 0.0)
        strength = prev + (want - prev) * (0.7 if want > prev else 0.5)     # fast for a blink, no flicker
        track.eye_keep[key] = strength
        if strength > 0.02:
            poly, sigma = eye_region(pts, side)
            keeps.append((poly, sigma, strength))
    return keeps


FULL_DETECT_EVERY = 5      # full-frame detection every N frames; in between, only around the last face


class TrackState:
    """Per-stream face tracking (smoothing + hold). Never shared between users."""

    def __init__(self, space=None):
        self.smoother = KpsSmoother()
        self.last_faces = []
        self.last_seen = 0.0          # perf_counter() of the last frame a face was really detected
        self.miss = 0
        self.since_full = FULL_DETECT_EVERY
        self.outlines = []
        self.lock = threading.Lock()
        self.space = space            # the user's settings + library (None = the local one)
        self.guard = FpsGuard()       # lowers this stream's cost when it can't keep its frame rate
        self.eye_open = {}            # (face index, side) -> this person's usual open-eye ratio
        self.eye_keep = {}            # (face index, side) -> current keep strength (smoothed)
        self.eye_contrast = {}        # (face index, side) -> this person's usual open-eye contrast

    def tracking(self, now, window=1.0):
        return bool(self.last_faces) and now - self.last_seen < window


def detect_tracked(detector, frame, s, track, now):
    """Detection with hysteresis, as face trackers do:
    * a NEW face must pass det_thresh (strict: no false faces);
    * a face already being tracked only needs track_thresh near its last position, so a dip in
      score while turning, talking, blinking or in motion blur never drops the swap;
    * between full-frame passes (every FULL_DETECT_EVERY frames) detection runs at 320 px in a box
      around the last face: a fraction of the cost, landmarks just as precise."""
    tracking = track.tracking(now)
    keep = min(s.det_thresh, s.track_thresh)
    if not s.many_faces and tracking and track.since_full < FULL_DETECT_EVERY:
        f = track.last_faces[0]
        h, w = frame.shape[:2]
        cx, cy = (f.bbox[0] + f.bbox[2]) / 2, (f.bbox[1] + f.bbox[3]) / 2
        half = f.size * 1.2
        x0, y0 = int(max(cx - half, 0)), int(max(cy - half, 0))
        x1, y1 = int(min(cx + half, w)), int(min(cy + half, h))
        if x1 - x0 > 32 and y1 - y0 > 32:
            faces = detector.detect(frame[y0:y1, x0:x1], 320, keep, max_faces=1)
            if faces:
                for g in faces:
                    g.bbox += (x0, y0, x0, y0)
                    g.kps += (x0, y0)
                track.since_full += 1
                return faces
    track.since_full = 0
    faces = detector.detect(frame, s.det_size, keep if tracking else s.det_thresh, max_faces=0)
    if tracking and faces and not s.many_faces:
        # weak detections are only trusted next to where the face was; strong ones anywhere
        last = track.last_faces[0]
        lc = np.array([(last.bbox[0] + last.bbox[2]) / 2, (last.bbox[1] + last.bbox[3]) / 2])
        def near(g):
            gc = np.array([(g.bbox[0] + g.bbox[2]) / 2, (g.bbox[1] + g.bbox[3]) / 2])
            return float(np.linalg.norm(gc - lc)) < last.size
        faces = [g for g in faces if g.score >= s.det_thresh or near(g)]
        faces.sort(key=lambda g: (not near(g), -g.area))
    return faces if s.many_faces else faces[:1]


# Settings a brand-new user starts with (measured best likeness and edges, 30+ fps at 720p)
NEW_USER_SETTINGS = dict(
    input_source="browser", resolution="720p", fps=30, swapper="inswapper_128_fp16", enhancer="gfpgan_1.4",
    enhancer_blend=0.7, mask_mode="face", face_mask_expand=0.08, chin_extend=0.04, swap_zoom=0.9,
    swap_passes=1, mask_blur=0.3, edge_detail=0.4, mouth_keep="inner", smoothing=0.5, det_thresh=0.5,
    track_thresh=0.3, hold_ms=600, disclosure_label=True, stream_bitrate_mbps=4.0, skin_texture=0.7, camera_detail=0.85)


class Space:
    """One user's settings + face library (or the single shared one in local mode). Settings live
    in a JSON file and are re-read when another worker process changes them."""

    def __init__(self, settings_file, library_dir, tools, defaults=None):
        self.settings_file = Path(settings_file)
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        Path(library_dir).mkdir(parents=True, exist_ok=True)
        self.s = Settings()
        self._mtime = 0.0
        self._checked = 0.0
        if defaults and not self.settings_file.exists():
            self.apply(defaults)
        self.load()
        self.library = FaceLibrary(Path(library_dir), tools)
        self.pick_default_models()

    def load(self):
        if self.settings_file.exists():
            try:
                self._mtime = self.settings_file.stat().st_mtime
                self.apply(json.loads(self.settings_file.read_text(encoding="utf-8")))
            except Exception as e:  # noqa: BLE001
                print(f"[settings] ignored broken {self.settings_file.name}: {e}")

    def sync(self):
        now = time.perf_counter()
        if now - self._checked < 0.5:
            return
        self._checked = now
        try:
            if self.settings_file.stat().st_mtime != self._mtime:
                self.load()
        except FileNotFoundError:
            pass
        self.library.sync()

    def pick_default_models(self):
        sw = [m["id"] for m in list_swappers()]
        if self.s.swapper not in sw:
            pref = [m for m in ("inswapper_128_fp16", "inswapper_128") if m in sw]
            self.s.swapper = pref[0] if pref else (sw[0] if sw else "")
        en = [m["id"] for m in list_models(config.ENHANCERS)]
        if self.s.enhancer and self.s.enhancer not in en:
            self.s.enhancer = "gfpgan_1.4" if "gfpgan_1.4" in en else ""

    def apply(self, patch):
        changed = set()
        types = {f.name: f.type for f in fields(Settings)}
        for k, v in patch.items():
            if k not in types:
                continue
            cur = getattr(self.s, k)
            if isinstance(cur, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "on", "yes")
            elif isinstance(cur, int):
                v = int(float(v))
            elif isinstance(cur, float):
                v = float(v)
            elif isinstance(cur, list):
                v = [str(x) for x in v]
            else:
                v = str(v)
            if v != cur:
                setattr(self.s, k, v)
                changed.add(k)
        if self.s.resolution not in RESOLUTIONS:
            self.s.resolution = "720p"
        self.s.fps = int(np.clip(self.s.fps, 15, MAX_FPS))
        return changed

    def save(self):
        tmp = self.settings_file.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(asdict(self.s), indent=1), encoding="utf-8")
        os.replace(tmp, self.settings_file)       # atomic: other workers never read half a file
        self._mtime = self.settings_file.stat().st_mtime

    def update(self, patch):
        changed = self.apply(patch)
        if changed:
            self.save()
        return changed


class Engine:
    def __init__(self):
        self._lock = threading.RLock()
        self._det = self._rec = None
        self._swappers, self._enhancers = {}, {}
        tools = lambda: (self.detector, self.recognizer)  # noqa: E731
        self._tools = tools
        self.space = Space(config.SETTINGS_FILE, config.LIBRARY, tools)   # local / single-user mode
        self._spaces = {}

        self.running = False
        self._stop = threading.Event()
        self._restart_cam = threading.Event()
        self._threads = []
        self._in_cond = threading.Condition()
        self._in_frame, self._in_time, self._in_seq = None, 0.0, 0
        self._out_cond = threading.Condition()
        self._out_frame, self._out_seq, self._out_time = None, 0, 0.0
        self._taken_seq = self._emitted_seq = 0       # camera frames handed to a worker / sent out
        self._emit_lock = threading.Lock()
        self._fps_lock = threading.Lock()
        self._fps_t, self._fps_n = time.perf_counter(), 0
        self.browser_clients = 0
        self._fp16_failed = False     # an FP16 model returned NaN/inf here: full precision from then on
        self._vcam = None
        self._camera_track = TrackState()       # the server-camera stream's own tracking state
        batcher.active_streams = self.active_streams
        self.stats = {"fps": 0.0, "latency_ms": 0.0, "detect_ms": 0.0, "swap_ms": 0.0,
                      "enhance_ms": 0.0, "faces": 0, "camera": "", "output": "",
                      "swap_provider": "", "status": "idle", "error": "", "vcam": "off", "encoder": ""}
        STATS_DIR.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._stats_writer, name="stats", daemon=True).start()

    # ---------- stats shared between worker processes ----------
    def _stats_writer(self):
        path = STATS_DIR / f"{os.getpid()}.json"
        while True:
            try:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps({**self.stats, "batch": batcher.mean_batch_sizes(),
                                           "pid": os.getpid(), "t": time.time(),
                                           "browser_clients": self.browser_clients, "running": self.running}))
                os.replace(tmp, path)
            except OSError:
                pass
            time.sleep(1.0)

    def cluster_stats(self):
        """Stats of all worker processes combined (fps and timings weighted by streams)."""
        now, workers = time.time(), []
        for f in STATS_DIR.glob("*.json"):
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if now - d.get("t", 0) < 3:
                workers.append(d)
            elif now - d.get("t", 0) > 60:
                try:
                    f.unlink(missing_ok=True)
                except OSError:     # still held by an exiting process (Windows): next time
                    pass
        if not workers:
            return {"running": self.running, "browser_clients": self.browser_clients, **self.stats}
        active = [w for w in workers if w["browser_clients"] or w["running"]]
        out = dict(max(workers, key=lambda w: (w["browser_clients"], w["t"])))
        out["browser_clients"] = sum(w["browser_clients"] for w in workers)
        out["running"] = any(w["running"] for w in workers)
        out["workers"] = len(workers)
        if active:
            weight = lambda w: w["browser_clients"] + (1 if w["running"] else 0)  # noqa: E731
            total = sum(weight(w) for w in active)
            for k in ("fps", "latency_ms", "detect_ms", "swap_ms", "enhance_ms"):
                out[k] = round(sum(w.get(k, 0) * weight(w) for w in active) / total, 1)
            out["status"] = "live"
        out["error"] = next((w["error"] for w in workers if w.get("error")), "")
        for k in ("pid", "t"):
            out.pop(k, None)
        return out

    # ---------- settings: the local space, or one space per signed-in user ----------
    @property
    def s(self):
        return self.space.s

    @property
    def library(self):
        return self.space.library

    def space_for(self, user_key):
        """Each signed-in user's own settings + face library under data/users/<key>/."""
        if not user_key:
            return self.space
        with self._lock:
            sp = self._spaces.get(user_key)
            if sp is None:
                root = config.DATA / "users" / user_key
                sp = Space(root / "settings.json", root / "library", self._tools, defaults=NEW_USER_SETTINGS)
                self._spaces[user_key] = sp
            return sp

    def sync(self, space=None):
        (space or self.space).sync()

    def _pick_default_models(self):
        self.space.pick_default_models()

    def update(self, patch, space=None):
        sp = space or self.space
        changed = sp.update(patch)
        if sp is self.space and changed & RESTART_KEYS and self.running:
            self._restart_cam.set()
        return asdict(sp.s)

    def settings_dict(self, space=None):
        return asdict((space or self.space).s)

    # ---------- models ----------
    @property
    def detector(self):
        with self._lock:
            if self._det is None:
                if not config.DETECTOR.exists():
                    raise RuntimeError("Missing models/det_10g.onnx. Run setup.ps1.")
                self._det = FaceDetector(config.DETECTOR)
            return self._det

    @property
    def landmarks(self):
        """106-point landmarks for face-shaped masks; None if the model file is missing."""
        with self._lock:
            if getattr(self, "_lm", None) is None:
                path = config.MODELS / "2d106det.onnx"
                self._lm = Landmarks106(path) if path.exists() else False
            return self._lm or None

    @property
    def occluder(self):
        """Visible-face model (app/occluder.py); None if models/occluder/faceocc.onnx is missing."""
        with self._lock:
            if getattr(self, "_occ", None) is None:
                path = config.MODELS / "occluder" / "faceocc.onnx"
                self._occ = FaceOccluder(path) if path.exists() else False
            return self._occ or None

    @property
    def recognizer(self):
        with self._lock:
            if self._rec is None:
                if not config.RECOGNIZER.exists():
                    raise RuntimeError("Missing models/w600k_r50.onnx. Run setup.ps1.")
                self._rec = FaceRecognizer(config.RECOGNIZER)
            return self._rec

    def _get(self, cache, folder, cls, name):
        if not name:
            return None
        with self._lock:
            m = cache.get(name)
            if m is None:
                path = folder / f"{name}.onnx"
                if not path.exists():
                    raise RuntimeError(f"Model not found: {path.name}")
                self.stats["status"] = f"loading {pretty(name)}"
                t = time.perf_counter()
                m = cls(path)
                print(f"[model] {name} loaded on {m.provider} in {time.perf_counter() - t:.1f}s")
                cache[name] = m
            return m

    def runtime(self):
        info = runtime_info()
        info["loaded"] = {
            "swappers": {k: v.provider for k, v in self._swappers.items()},
            "enhancers": {k: v.provider for k, v in self._enhancers.items()},
        }
        return info

    # ---------- lifecycle ----------
    def start(self):
        if self.running:
            return
        self._stop.clear()
        self.running = True
        self.stats.update(status="starting", error="")
        self._taken_seq = self._emitted_seq = 0
        self._threads = [threading.Thread(target=self._capture_loop, name="capture", daemon=True)]
        self._threads += [threading.Thread(target=self._process_loop, name=f"process-{i}", daemon=True)
                          for i in range(CAMERA_WORKERS)]
        for t in self._threads:
            t.start()

    def stop(self):
        if not self.running:
            return
        self._stop.set()
        with self._in_cond:
            self._in_cond.notify_all()
        for t in self._threads:
            t.join(timeout=3)
        self.running = False
        self._close_vcam()
        self.stats.update(status="idle", fps=0.0)

    # ---------- capture ----------
    def _backend(self):
        if self.s.camera_backend == "dshow" and os.name == "nt":
            return cv2.CAP_DSHOW
        if self.s.camera_backend == "msmf" and os.name == "nt":
            return cv2.CAP_MSMF
        return cv2.CAP_ANY

    def _camera_modes(self):
        """Ways to open the camera, the chosen one first. Some webcams deliver a fraction of the
        asked frame rate in one of them (DirectShow falling back from MJPG to uncompressed 720p,
        which USB 2 can only carry at a few frames a second; a driver that ignores the format)."""
        first = (self.s.camera_backend, True)
        if os.name != "nt":
            return [first]
        modes = [first, ("msmf", True), ("dshow", True), ("dshow", False), ("any", False)]
        return list(dict.fromkeys(modes))

    def _open_camera(self, mode=None):
        backend, mjpg = mode or (self.s.camera_backend, True)
        api = {"dshow": cv2.CAP_DSHOW, "msmf": cv2.CAP_MSMF}.get(backend, cv2.CAP_ANY) if os.name == "nt" else cv2.CAP_ANY
        w, h = RESOLUTIONS[self.s.resolution]
        cap = cv2.VideoCapture(self.s.camera, api)
        if not cap.isOpened():
            return None
        if mjpg:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
        cap.set(cv2.CAP_PROP_FPS, self.s.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        aw, ah = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        afps = cap.get(cv2.CAP_PROP_FPS)
        self._cam_label = f"{aw}x{ah} @ {afps:.0f}fps"
        self.stats["camera"] = self._cam_label
        return cap

    def _capture_loop(self):
        """Reads the camera as fast as it delivers and measures what it REALLY delivers (a driver says
        30 fps whatever it sends). A camera that sends under 60 % of the asked rate (of 30 at most) is reopened in the
        other ways (_camera_modes), each measured for a few seconds while the swap keeps running, and
        the fastest kept for this camera, resolution and rate."""
        best = {}                                    # (camera, resolution, fps) -> chosen mode
        while not self._stop.is_set():
            self._restart_cam.clear()
            key = (self.s.camera, self.s.resolution, self.s.fps)
            known = best.get(key)
            modes = [known] if known else self._camera_modes()
            results, opened = [], False
            for i, mode in enumerate(modes):
                if self._stop.is_set() or self._restart_cam.is_set():
                    break
                cap = self._open_camera(mode)
                if cap is None:
                    continue
                opened = True
                self.stats["error"] = ""
                if known:
                    self._read_camera(cap, measure=False)
                    cap.release()
                    break
                rate = self._read_camera(cap, measure=True)
                if rate is None:                       # stopped or settings changed
                    cap.release()
                    break
                print(f"[camera] {self._cam_label} via {mode[0]}{' MJPG' if mode[1] else ''}: "
                      f"sending {rate:.1f} fps", flush=True)
                results.append((rate, -i, mode))
                if rate >= 0.6 * min(self.s.fps, 30) or i == len(modes) - 1:   # most webcams top out at 30
                    rate, _, choice = max(results)
                    best[key] = choice
                    if len(results) > 1:
                        print(f"[camera] keeping {choice[0]}{' MJPG' if choice[1] else ''} ({rate:.1f} fps)", flush=True)
                    if choice == mode:                 # this one: keep it running
                        self._read_camera(cap, measure=False)
                    cap.release()
                    break
                cap.release()
            if not opened and not self._stop.is_set() and not self._restart_cam.is_set():
                self.stats.update(status="error", error=f"Camera {self.s.camera} could not be opened")
                self._stop.wait(1.0)

    def _read_camera(self, cap, measure):
        """Feeds frames to the engine until stopped. measure=True: after a 1 s settle, returns the
        rate the camera really delivers over the next 2 s (the caller decides whether to keep this
        way of opening it). Returns None when the loop ends for another reason."""
        fails, t_open, times = 0, time.perf_counter(), []
        while not self._stop.is_set() and not self._restart_cam.is_set():
            ok, frame = cap.read()
            if not ok:
                fails += 1
                if fails > 30:
                    return None if not measure else 0.0
                continue
            fails = 0
            now = time.perf_counter()
            with self._in_cond:
                self._in_frame, self._in_time = frame, now
                self._in_seq += 1
                self._in_cond.notify_all()
            times.append(now)
            if len(times) > 90:
                del times[:30]
            if len(times) >= 2 and now - times[0] >= 1.0:
                got = (len(times) - 1) / (now - times[0])
                self.stats["camera"] = f"{self._cam_label} (sending {got:.0f})"
                self.stats["camera_fps"] = round(got, 1)
            if measure and now - t_open >= 3.0:
                tail = [t for t in times if t >= t_open + 1.0]
                return (len(tail) - 1) / max(tail[-1] - tail[0], 1e-3) if len(tail) > 1 else 0.0
        return None

    # ---------- processing ----------
    def _safe_process(self, frame, track=None):
        """Thread-safe: several streams process concurrently (ONNX Runtime and OpenCV release the
        GIL), each with its own TrackState so faces never leak between users."""
        track = track or self._camera_track
        (track.space or self.space).sync()
        try:
            out = self._process(frame, track)
            self.stats.update(status="live", error="")
        except Exception as e:  # noqa: BLE001  keep the stream alive, show the error
            traceback.print_exc()
            self.stats.update(status="error", error=str(e))
            out = frame
        with self._fps_lock:
            self._fps_n += 1
            now = time.perf_counter()
            if now - self._fps_t >= 1.0:
                # frames per second per stream
                self.stats["fps"] = round(self._fps_n / (now - self._fps_t) / max(1, self.active_streams()), 1)
                self._fps_t, self._fps_n = now, 0
        return out

    def quality(self, s, level):
        """The (swap model, pixel boost, enhancer on) a stream runs at a guard level (app/fpsguard.py)."""
        model_id, boost, _ = resolve_swapper(s.swapper)
        fp16_ok = fp16_reliable() and not self._fp16_failed
        have_fp16 = fp16_ok and (config.SWAPPERS / "inswapper_128_fp16.onnx").exists()
        model_id, boost, enh = quality_at(model_id, boost, bool(s.enhancer), level, have_fp16)
        if model_id.endswith("_fp16") and not fp16_ok and (config.SWAPPERS / f"{model_id[:-5]}.onnx").exists():
            model_id = model_id[:-5]            # same model in full precision (GTX 16xx and older GPUs)
        return model_id, boost, enh

    def active_streams(self):
        return self.browser_clients + (1 if self.running else 0)

    def _process_loop(self):
        # CAMERA_WORKERS of these run at once (MAGIC_CAMERA_WORKERS), like the browser stream's
        # workers: the GPU work of one frame overlaps the CPU work of the next, so the rate is no
        # longer capped at 1 / (time per frame). Each takes the newest frame no other worker has
        # taken; a frame that finishes after a newer one was already sent is dropped, so the output
        # never goes back in time. Every frame is processed exactly as with one worker.
        while not self._stop.is_set():
            with self._in_cond:
                self._in_cond.wait_for(lambda: self._in_seq != self._taken_seq or self._stop.is_set(), timeout=0.5)
                if self._stop.is_set() or self._in_seq == self._taken_seq:
                    continue
                frame, t_in, seq = self._in_frame, self._in_time, self._in_seq
                self._taken_seq = seq
            out = self._safe_process(frame)
            with self._emit_lock:
                if seq <= self._emitted_seq:
                    continue
                self._emitted_seq = seq
                self._emit(out)
            self.stats["latency_ms"] = round((time.perf_counter() - t_in) * 1000, 1)

    def process_jpeg(self, data: bytes, track=None):
        """Browser mode: JPEG in -> swapped JPEG out. Returns None for an unreadable frame."""
        t = time.perf_counter()
        frame = codec.decode(data)
        if frame is None:
            return None
        out = self._safe_process(frame, track)
        if track is None or track.space is None:      # the shared preview never shows a user's stream
            self._publish(out)
        jpg = codec.encode(out, ((track.space if track else None) or self.space).s.stream_quality)
        self.stats["latency_ms"] = round((time.perf_counter() - t) * 1000, 1)
        return jpg

    def _process(self, frame, track):
        space = track.space or self.space
        s = space.s
        if s.mirror:
            frame = cv2.flip(frame, 1)
        frame = fit_resolution(frame, s.resolution)
        h, w = frame.shape[:2]
        self.stats["output"] = f"{w}x{h}"

        emb = space.library.embedding(s.source_ids) if s.swap_enabled else None
        model_id, boost, preset_color = resolve_swapper(s.swapper)
        model_id, boost, use_enh = self.quality(s, track.guard.level)
        swapper = self._get(self._swappers, config.SWAPPERS, FaceSwapper, model_id) if emb is not None else None
        if swapper is not None and swapper.nonfinite and model_id.endswith("_fp16") and not self._fp16_failed:
            self._fp16_failed = True
            print(f"[gpu] {model_id} returned invalid values on this GPU: switching to full precision", flush=True)
        if swapper is None:
            self.stats.update(faces=0, detect_ms=0.0, swap_ms=0.0, enhance_ms=0.0)
            if s.disclosure_label and emb is not None:
                draw_label(frame)
            return frame
        self.stats["swap_provider"] = swapper.provider

        mouth_mode = s.mouth_keep if s.mouth_keep in ("inner", "lips") else ("lips" if s.mouth_mask else "off")
        lm = self.landmarks if s.mask_mode == "face" else None
        # Tracking state is per stream and two frames of a stream may be in flight at once: the
        # short tracking part runs under the stream's lock, the heavy swap/enhance part does not.
        with track.lock:
            t0 = time.perf_counter()
            faces = detect_tracked(self.detector, frame, s, track, t0)
            if faces:
                track.last_faces, track.miss, track.last_seen = faces, 0, t0
            elif track.last_faces and t0 - track.last_seen < s.hold_ms / 1000.0:
                # bridge brief misses (fast turns, hands, blur) for hold_ms, in time not frames
                faces, track.miss = track.last_faces, track.miss + 1
            faces = track.smoother(faces, s.smoothing)
            t1 = time.perf_counter()

            # face-shaped masks that follow each real jawline, and the real mouth, from 106
            # landmarks measured on the frame before swapping
            outlines, mouths = [None] * len(faces), [None] * len(faces)
            all_pts = [None] * len(faces)
            if lm is not None and faces:
                outlines, mouths, all_pts = [], [], []
                for i, f in enumerate(faces):
                    pts = lm.detect(frame, f.bbox)
                    prev = track.outlines[i] if i < len(track.outlines) else None
                    if prev is not None and prev.shape == pts.shape and s.smoothing > 0:
                        # steady jitter only; real movement (jaw dropping while talking) passes
                        motion = float(np.abs(pts - prev).mean()) / max(f.size, 1.0)
                        a = min(s.smoothing, 0.6) * float(np.clip(1.0 - motion * 40.0, 0.0, 1.0))
                        sm = prev * a + pts * (1.0 - a)
                        sm[52:72] = pts[52:72]              # lips never smoothed: lip sync stays exact
                        pts = sm.astype(np.float32)
                    all_pts.append(pts)
                    outlines.append(face_outline(pts, expand=s.face_mask_expand, chin=s.chin_extend, ears=s.keep_ears))
                    keeps = [mouth_polygon(pts, mouth_mode, s.mouth_size)] if mouth_mode != "off" else []
                    if s.eyes_keep > 0:
                        keeps += closed_eyes(track, i, pts, s.eyes_keep, frame)
                    mouths.append(keeps or None)
                track.outlines = all_pts

        # what covers each face right now (hands, phone), measured on the real frame before swapping
        occ = self.occluder if s.occlusion else None
        visibles = [occ.visible(frame, f.kps) for f in faces] if occ is not None else [None] * len(faces)

        latent = swapper.latent(emb)
        size = swapper.output_size(boost)
        mask = swap_mask(size, round(s.mask_blur, 2), s.mask_top, s.mask_right, s.mask_bottom,
                         s.mask_left, round(s.mouth_size, 2) if s.mouth_mask else 0.0)
        keep = (1.0 - mouth_mask(size, round(s.mouth_size, 2))) if s.mouth_mask else None
        color = max(s.color_match, preset_color)
        cam = max(0.0, min(1.0, s.camera_detail))
        cams = [(p, cam) if (p is not None and cam > 0) else None for p in all_pts]
        for f, o, mp, vis, ct in zip(faces, outlines, mouths, visibles, cams):
            swapper.swap_into(frame, f.kps, latent, mask, color, boost, outline=o, visible=vis,
                              outline_blur=s.mask_blur, keep=keep, zoom=s.swap_zoom,
                              keep_poly=mp, edge_detail=s.edge_detail, passes=max(1, min(3, s.swap_passes)),
                              sharpness=0.0 if use_enh else max(0.0, min(1.5, s.sharpness)), texture=ct)
        t2 = time.perf_counter()

        enhancer = self._get(self._enhancers, config.ENHANCERS, FaceEnhancer, s.enhancer) if use_enh else None
        if enhancer is not None and faces:
            for f, o, mp, vis, ct in zip(faces, outlines, mouths, visibles, cams):
                eyes = [k for k in (mp or []) if len(k) > 2]      # only the eyelids: the mouth may be enhanced
                enhancer.enhance_into(frame, f.kps, s.enhancer_blend, s.mask_blur, s.enhancer_fidelity, outline=o,
                                      texture=max(0.0, min(1.0, s.skin_texture)), keeps=eyes or None, visible=vis,
                                      camera=ct)
        t3 = time.perf_counter()

        if s.disclosure_label:
            draw_label(frame)
        self.stats.update(faces=len(faces), detect_ms=round((t1 - t0) * 1000, 1),
                          swap_ms=round((t2 - t1) * 1000, 1), enhance_ms=round((t3 - t2) * 1000, 1))
        return frame

    # ---------- outputs ----------
    def _close_vcam(self):
        if self._vcam is not None:
            try:
                self._vcam.close()
            except Exception:  # noqa: BLE001
                pass
            self._vcam = None
        self.stats["vcam"] = "off"

    def _emit(self, frame):
        if self.s.virtual_cam:
            try:
                h, w = frame.shape[:2]
                if self._vcam is None or (self._vcam.width, self._vcam.height, self._vcam.fps) != (w, h, self.s.fps):
                    self._close_vcam()
                    import pyvirtualcam
                    self._vcam = pyvirtualcam.Camera(w, h, self.s.fps, fmt=pyvirtualcam.PixelFormat.BGR)
                    self.stats["vcam"] = self._vcam.device
                self._vcam.send(frame)
            except Exception as e:  # noqa: BLE001
                self._vcam = None
                self.stats["vcam"] = f"unavailable: {e}"
                self.s.virtual_cam = False
        elif self._vcam is not None:
            self._close_vcam()
        self._publish(frame)

    def _publish(self, frame):
        with self._out_cond:
            self._out_frame, self._out_time = frame, time.perf_counter()
            self._out_seq += 1
            self._out_cond.notify_all()

    def _idle_frame(self):
        w, h = RESOLUTIONS[self.s.resolution]
        img = np.full((h // 2, w // 2, 3), 18, np.uint8)
        cv2.putText(img, "Camera stopped", (40, h // 4), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                    (120, 120, 120), 2, cv2.LINE_AA)
        return img

    def jpeg(self, full=False):
        fresh = self._out_frame is not None and time.perf_counter() - self._out_time < 2.0
        frame = self._out_frame if fresh else self._idle_frame()
        pw = self.s.preview_width
        if not full and frame.shape[1] > pw:
            frame = cv2.resize(frame, (pw, int(frame.shape[0] * pw / frame.shape[1])),
                               interpolation=cv2.INTER_AREA)
        return codec.encode(frame, 92 if full else self.s.preview_quality)

    def mjpeg(self, full=False):
        seen = -1
        while True:
            with self._out_cond:
                self._out_cond.wait_for(lambda: self._out_seq != seen, timeout=1.0)
                seen = self._out_seq
            data = self.jpeg(full)
            yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                   + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")

    def probe_cameras(self, max_index=6):
        found = []
        for i in range(max_index):
            if self.running and i == self.s.camera:
                found.append({"index": i, "label": f"Camera {i} (in use)"})
                continue
            cap = cv2.VideoCapture(i, self._backend())
            if cap.isOpened():
                found.append({"index": i, "label": f"Camera {i}"})
            cap.release()
        return found
