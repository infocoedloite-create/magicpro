"""ONNX Runtime session creation: TensorRT FP16 -> CUDA -> CPU.

TensorRT is used when its libraries are installed (pip package tensorrt-cu12-libs) unless
MAGIC_TRT=0. Engines are built on first load (up to a minute or two per model) and cached in
models/.trt_cache, so later starts are fast. Run tools/warmup.py after install to build them all.
"""
import ctypes
import glob
import os
import re
import shutil
import subprocess
import threading

import numpy as np
import onnxruntime as ort

from . import config

_preloaded = False
_trt_ok = False
_dll_dirs = []
_fp16 = None
_fp16_lock = threading.Lock()


def fp16_reliable():
    """False on GPUs where half precision gives black/NaN output and is slower than full precision:
    GeForce GTX 16xx (Turing without tensor cores, the same reason other AI apps need "full precision"
    there) and anything older than compute capability 7.0. Measured on a GTX 1650 Ti: the FP16 swap
    model returned non-finite values (a black face) and took 522 ms against 149 ms in FP32.
    MAGIC_FP16=0/1 overrides the check."""
    global _fp16
    if _fp16 is not None:
        return _fp16
    # several stream workers ask at once on the first frames: decide once, then publish the answer
    # (setting a placeholder first let a second thread load the FP16 model while nvidia-smi ran)
    with _fp16_lock:
        if _fp16 is not None:
            return _fp16
        env = os.environ.get("MAGIC_FP16", "")
        if env in ("0", "1"):
            _fp16 = env == "1"
            return _fp16
        ok = True
        exe = shutil.which("nvidia-smi") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        try:
            out = subprocess.run([exe, "--query-gpu=name,compute_cap", "--format=csv,noheader"], capture_output=True,
                                 text=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        line = (out.strip().splitlines() or [""])[0]
        name, _, cap = line.rpartition(",")
        try:
            cc = float(cap)
        except ValueError:
            cc = 99.0
        if re.search(r"GTX\s*16\d\d", name, re.I) or cc < 7.0:
            ok = False
            print(f"[gpu] {name.strip() or 'GPU'} (compute {cap.strip() or '?'}): half precision is unreliable here, "
                  "using full-precision models", flush=True)
        _fp16 = ok
        return _fp16


def _preload():
    """Load CUDA/cuDNN (from the nvidia-* wheels) and TensorRT libraries once."""
    global _preloaded, _trt_ok
    if _preloaded:
        return
    _preloaded = True
    ort.set_default_logger_severity(3)       # TensorRT prints hundreds of harmless warnings otherwise
    if hasattr(ort, "preload_dlls"):
        try:
            ort.preload_dlls()
        except Exception as e:  # noqa: BLE001
            print(f"[onnx] preload_dlls failed: {e}")
    if config.USE_TENSORRT == "0":
        return
    dirs = [str(config.TRT_LIBS)] + [os.path.join(s, "tensorrt_libs") for s in __import__("site").getsitepackages()]
    for libdir in dirs:
        if not os.path.isdir(libdir):
            continue
        try:
            if os.name == "nt":
                # TensorRT loads its builder data DLL from its own folder by name
                _dll_dirs.append(os.add_dll_directory(libdir))
                os.environ["PATH"] = libdir + os.pathsep + os.environ.get("PATH", "")
            loaded = set()
            for name in ("libnvinfer.so.10", "libnvinfer_plugin.so.10", "libnvonnxparser.so.10",
                         "nvinfer_10.dll", "nvinfer_plugin_10.dll", "nvonnxparser_10.dll"):
                hits = glob.glob(os.path.join(libdir, name))
                if hits:
                    ctypes.CDLL(hits[0], mode=getattr(ctypes, "RTLD_GLOBAL", 0))
                    loaded.add(name.replace("lib", "").split(".")[0].split("_10")[0])
            _trt_ok = {"nvinfer", "nvonnxparser"} <= loaded
        except OSError as e:
            print(f"[onnx] TensorRT libraries found but could not load: {e}")
            _trt_ok = False
        if _trt_ok:
            break


def tensorrt_available():
    _preload()
    return _trt_ok and "TensorrtExecutionProvider" in ort.get_available_providers()


def providers(trt_profile=None, use_trt=True, fp16=True, trt_exclude=None):
    """trt_exclude: comma-separated op types TensorRT leaves to CUDA (in the model's own precision),
    e.g. the identity layers of InSwapper, which FP16 TensorRT would ruin (see swapper.py)."""
    _preload()
    out = []
    if use_trt and tensorrt_available():
        config.TRT_CACHE.mkdir(parents=True, exist_ok=True)
        opts = {
            "device_id": config.GPU_ID,
            "trt_fp16_enable": bool(fp16 and fp16_reliable()),
            "trt_engine_cache_enable": True,
            "trt_engine_cache_path": str(config.TRT_CACHE),
            "trt_timing_cache_enable": True,
            "trt_timing_cache_path": str(config.TRT_CACHE),
            "trt_builder_optimization_level": 3,
        }
        if trt_profile:
            opts.update(trt_profile)
        if trt_exclude:
            opts["trt_op_types_to_exclude"] = trt_exclude
        out.append(("TensorrtExecutionProvider", opts))
    if "CUDAExecutionProvider" in ort.get_available_providers():
        out.append(("CUDAExecutionProvider", {
            "device_id": config.GPU_ID,
            "cudnn_conv_algo_search": "EXHAUSTIVE",
        }))
    out.append("CPUExecutionProvider")
    return out


def trt_profile(shapes):
    """shapes: {input_name: (min, opt, max)} with each a tuple of dims -> TensorRT profile options."""
    fmt = lambda i: ",".join(f"{n}:{'x'.join(str(d) for d in s[i])}" for n, s in shapes.items())  # noqa: E731
    return {"trt_profile_min_shapes": fmt(0), "trt_profile_opt_shapes": fmt(1), "trt_profile_max_shapes": fmt(2)}


def _trt_failed_file():
    return config.TRT_CACHE / "trt_failed.txt"


def _trt_failed():
    try:
        return set(_trt_failed_file().read_text(encoding="utf-8").split())
    except OSError:
        return set()


class TrtFallback:
    """A TensorRT session that turns into a plain CUDA one if TensorRT can't build its engine (seen
    with Face clarity HD on a 4 GB card: "failed to create engine"). The model is remembered in
    models/.trt_cache/trt_failed.txt, so later starts go straight to CUDA. Same run() interface."""

    def __init__(self, session, rebuild, name):
        self.session, self._rebuild, self.name = session, rebuild, name
        self._lock = threading.Lock()

    def __getattr__(self, item):
        return getattr(self.session, item)

    def fail(self, e):
        """TensorRT failed for this model: remember it, and from now on a plain CUDA session."""
        print(f"[onnx] {self.name}: TensorRT couldn't build it ({str(e)[:120]}); using CUDA", flush=True)
        try:
            f = _trt_failed_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(self.name + "\n")
        except OSError:
            pass
        self.session = self._rebuild()
        return self.session

    def run(self, *args, **kw):
        try:
            return self.session.run(*args, **kw)
        except Exception as e:  # noqa: BLE001
            with self._lock:
                if self.session.get_providers()[0] != "TensorrtExecutionProvider":
                    raise
                self.fail(e)
            return self.session.run(*args, **kw)


def create_session(path, trt_shapes=None, use_trt=True, fp16=True, trt_exclude=None):
    """fp16=False keeps TensorRT in FP32: required for InSwapper, whose identity (style) layers
    lose the source identity in FP16 (measured: similarity to source 0.06 instead of 0.63), unless
    those layers are excluded from TensorRT (trt_exclude, see swapper.py).
    With TensorRT, a model whose engine can't be built falls back to CUDA (TrtFallback)."""
    name = os.path.splitext(os.path.basename(str(path)))[0]
    use_trt = use_trt and name not in _trt_failed() and tensorrt_available()
    if not use_trt:
        return _session(path, trt_shapes, False, fp16)
    try:
        session = _session(path, trt_shapes, True, fp16, trt_exclude)   # fixed-size models build their engine here
    except Exception as e:  # noqa: BLE001
        return TrtFallback(None, lambda: _session(path, trt_shapes, False, fp16), name).fail(e)
    if session.get_providers()[0] == "TensorrtExecutionProvider":
        return TrtFallback(session, lambda: _session(path, trt_shapes, False, fp16), name)
    return session


def _session(path, trt_shapes=None, use_trt=True, fp16=True, trt_exclude=None):
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    so.log_severity_level = 3
    # the GPU does the work; idle CPU worker threads spinning in every session only steal cores
    # from the streams' own threads
    so.intra_op_num_threads = 1
    so.inter_op_num_threads = 1
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    prof = trt_profile(trt_shapes) if trt_shapes else None
    return ort.InferenceSession(str(path), sess_options=so, providers=providers(prof, use_trt, fp16, trt_exclude))


def input_dtype(node):
    return np.float16 if node.type == "tensor(float16)" else np.float32


def runtime_info():
    _preload()
    return {
        "onnxruntime": ort.__version__,
        "device": ort.get_device(),
        "available_providers": ort.get_available_providers(),
        "tensorrt": tensorrt_available(),
    }
