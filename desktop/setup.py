"""Setup on the user's PC: the GPU runtime and the face models, then an NVIDIA check.

The installer stays small (~17 MB): it carries Python and the web server only. While installing
(desktop/install.py, run by the setup EXE) this downloads, once:

1. the GPU runtime (ONNX Runtime GPU with its CUDA / cuDNN libraries, OpenCV, NumPy, PyAV...),
   exactly the versions in desktop/runtime.lock, from PyPI into python\\Lib\\site-packages. A release
   with a different lock installs the new runtime during its (silent) update; the old one stays
   until the new one is complete. If the installer couldn't finish, the program does it on start.
2. the public models (same list as download_models.py) into models\\.
3. on RTX cards, the GPU speed-up: TensorRT (only this GPU's files, desktop/tensorrt.py), the
   FP16-safe Face clarity model, then the TensorRT engines are built once for this GPU. Optional: if
   it fails, Magic Pro runs without it (as before) and tries again a day later.

Run from the repository (development) the runtime is whatever the current Python has.
"""
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import paths

LOCK = paths.ROOT / "desktop" / "runtime.lock"
MARK = ".magicpro-runtime"


def min_driver(gpu_name=""):
    """CUDA 13 libraries (what the lock pins today) need an R580 driver; CUDA 12.8 needs R570 for
    RTX 50 series (Blackwell) cards and R525 for older ones."""
    try:
        cuda13 = bool(re.search(r"^nvidia-cuda-runtime(-cu13)?==13\.", LOCK.read_text(), re.M))
    except OSError:
        cuda13 = False
    if cuda13:
        return 580.0
    return 570.0 if re.search(r"RTX\s*50\d\d", gpu_name) else 525.0


def runtime_id():
    """Same id the build writes into _build.json: a hash of the lock file."""
    try:
        return "rt-" + hashlib.sha256(LOCK.read_bytes()).hexdigest()[:12]
    except OSError:
        return "dev"


def runtime_installed():
    if not paths.INSTALLED:
        return True
    try:
        return (paths.SITE_PACKAGES / MARK).read_text().strip() == runtime_id()
    except OSError:
        return False


def models_missing():
    import download_models as dm
    need = [dm.ROOT / n for n in ("det_10g.onnx", "w600k_r50.onnx", "2d106det.onnx")] + list(dm.FILES)
    return [p for p in need if not p.exists()]


TRT_DIR = paths.ROOT / "models" / "tensorrt"              # = app.config.TRT_LIBS
ENGINES_MARK = paths.ROOT / "models" / ".trt_cache" / ".built"
SPEEDUP_FAILED = paths.CACHE / "speedup-failed"
_gpu_cache = {}


def _gpu():
    if "gpu" not in _gpu_cache:
        _gpu_cache["gpu"] = gpu_info()
    return _gpu_cache["gpu"]


def engines_key(gpu):
    from . import tensorrt as trt
    return f"{trt.VERSION} {gpu.get('name', '')} {gpu.get('driver', '')}"


def speedup_pending():
    """TensorRT wanted on this GPU and not ready yet (files, the FP16-safe model, the engines).
    False for a day after a failed attempt, and in development runs (no installed runtime)."""
    if not paths.INSTALLED and os.environ.get("MAGIC_SPEEDUP_DEV") != "1":
        return False
    try:
        if time.time() - float(SPEEDUP_FAILED.read_text().split()[0]) < 86400:
            return False
    except (OSError, ValueError, IndexError):
        pass
    gpu = _gpu()
    from . import tensorrt as trt
    if not gpu.get("ok") or not trt.wanted(gpu.get("name"), gpu.get("compute_cap")):
        return False
    try:
        import download_models as dm
        models = all(p.exists() for p in dm.SPEEDUP_FILES) and all(p.exists() for p in fast_swap_files())
    except Exception:  # noqa: BLE001
        models = False
    try:
        built = ENGINES_MARK.read_text() == engines_key(gpu)
    except OSError:
        built = False
    return not (trt.installed(TRT_DIR, gpu["compute_cap"]) and models and built)


# HD Live / HD on TensorRT: the full-precision InSwapper with any batch size (all pixel-boost tiles in
# one call), and its sidecar: convolutions in TensorRT FP16, the identity (AdaIN) layers left to CUDA
# in full precision (app/swapper.py). Measured on an RTX 5070: the HD Live swap 30.6 -> 17 ms, output
# as close to full precision as the FP16 model's (mean 0.23 / max 4 levels of 255).
FAST_SWAP_SIDECAR = '{"tensorrt": true, "trt_exclude": "ReduceMean,Sqrt,Div,Gemm,Sub,Mul,Add"}'


def fast_swap_files():
    import download_models as dm
    return [dm.ROOT / "batched" / "inswapper_128.onnx", dm.ROOT / "swappers" / "inswapper_128.json"]


def make_fast_swapper():
    """models/batched/inswapper_128.onnx (batch dim made symbolic, as tools/make_batchable.py does)
    and the TensorRT sidecar. Nothing to do when the full-precision model isn't there."""
    import download_models as dm
    src = dm.ROOT / "swappers" / "inswapper_128.onnx"
    batched, side = fast_swap_files()
    if not src.exists():
        return False
    if not batched.exists():
        import onnx
        m = onnx.load(str(src))
        names = {i.name for i in m.graph.initializer}
        for v in list(m.graph.input) + list(m.graph.output):
            d = v.type.tensor_type.shape.dim
            if v.name not in names and len(d):
                d[0].ClearField("dim_value")
                d[0].dim_param = "N"
        del m.graph.value_info[:]
        batched.parent.mkdir(parents=True, exist_ok=True)
        tmp = batched.with_suffix(".part")
        onnx.save(m, str(tmp))
        tmp.replace(batched)
    if not side.exists():
        side.write_text(FAST_SWAP_SIDECAR)
    return True


def pending_phases():
    return [x for x, todo in (("runtime", not runtime_installed()), ("models", bool(models_missing())),
                              ("speedup", speedup_pending())) if todo]


def gpu_info():
    """-> {"name", "driver", "memory_mb", "ok", "note"} from nvidia-smi (no Python packages needed)."""
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    try:
        out = subprocess.run([exe, "--query-gpu=name,driver_version,memory.total,compute_cap", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError):
        out = []
    if not out:
        return {"name": "", "driver": "", "memory_mb": 0, "ok": False,
                "note": "No NVIDIA graphics card found (or its driver isn't installed). Magic Pro needs an NVIDIA RTX card."}
    parts = [x.strip() for x in out[0].split(",")]
    name, driver, mem = parts[:3]
    cc = parts[3] if len(parts) > 3 else ""
    info = {"name": name, "driver": driver, "memory_mb": int(float(mem or 0)), "ok": True, "note": "", "compute_cap": cc}
    try:
        drv = float(".".join(driver.split(".")[:2]))
    except ValueError:
        drv = 0.0
    need = min_driver(name)
    if drv < need:
        info.update(ok=False, note=f"Your NVIDIA driver ({driver}) is too old: Magic Pro needs {need:.0f} or newer. Install "
                                   f"the latest Game Ready or Studio driver from nvidia.com, then restart Magic Pro.")
    elif info["memory_mb"] and info["memory_mb"] < 6000:
        info["note"] = "This card has less than 6 GB of video memory: use InSwapper 128 and 720p for smooth video."
    return info


class Setup:
    def __init__(self):
        self.lock = threading.Lock()
        self.s = {"state": "idle", "step": "", "progress": 0.0, "detail": "", "error": "", "log": []}
        self.thread = None
        self._gpu = None

    def needed(self):
        return not runtime_installed() or bool(models_missing()) or speedup_pending()

    def status(self):
        """What the app page may see: a stage and a percentage only, never file, model or package
        names (those stay in the on-disk log). The installer reads self.s directly, not this."""
        with self.lock:
            st = dict(self.s)
        if self._gpu is None:
            self._gpu = gpu_info()
        try:
            pending = len(models_missing())
        except Exception:  # noqa: BLE001  (download_models not importable)
            pending = 0
        return {"state": st.get("state", "idle"), "phase": st.get("phase", ""),
                "overall": st.get("overall", 0.0), "progress": st.get("progress", 0.0),
                "error": bool(st.get("error")), "runtime_ok": runtime_installed(),
                "models_pending": pending, "gpu": self._gpu}

    def _set(self, **kw):
        with self.lock:
            line = kw.pop("line", None)
            self.s.update(kw)
            if line:
                self.s["log"] = (self.s["log"] + [line])[-200:]
            # one overall 0..1 for the whole setup, so the customer sees only a stage and a percentage
            # (never a file name, package name, size or speed); phases "runtime", "models", "speedup",
            # weighted by how long each takes, counting only those this run has to do
            phase, p = self.s.get("phase", ""), float(self.s.get("progress") or 0)
            if phase == "models":
                i, n = int(self.s.get("m_i", 1)), max(1, int(self.s.get("m_n", 1)))
                p = ((i - 1) + p) / n
            plan = self.s.get("plan") or ["runtime", "models", "speedup"]
            w = {"runtime": 3.0, "models": 3.0, "speedup": 4.0}
            total = sum(w[x] for x in plan) or 1.0
            if self.s.get("state") == "done":
                self.s["overall"] = 1.0
            elif phase in plan:
                before = sum(w[x] for x in plan[:plan.index(phase)])
                self.s["overall"] = (before + w[phase] * min(1.0, p)) / total

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, name="setup", daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self._set(state="running", error="", plan=pending_phases())
            if not runtime_installed():
                self._install_runtime()
            self._download_models()
            self.speedup()                          # optional: never fails the setup
            self._set(state="done", step="Ready", progress=1.0, detail="")
        except Exception as e:  # noqa: BLE001
            self._set(state="error", error=str(e), line=f"error: {e}")

    # ----- 3. GPU speed-up (TensorRT) -----
    def speedup(self):
        """TensorRT files, the FP16-safe Face clarity model, then the engines for this GPU. Never
        fails the setup: on any error Magic Pro runs as before, and tries again after a day."""
        if not speedup_pending():
            return True
        gpu = _gpu()
        self._set(phase="speedup", step="Making Magic Pro faster on this graphics card", progress=0.0, detail="")
        try:
            from . import tensorrt as trt
            self._set(line=f"speed-up: TensorRT {trt.VERSION} for {gpu['name']} (compute {gpu['compute_cap']})")
            if not trt.installed(TRT_DIR, gpu["compute_cap"]):
                trt.install(TRT_DIR, gpu["compute_cap"],
                            lambda d, t, n: self._set(progress=0.6 * d / max(t, 1),
                                                      detail=f"{n}: {d / 2**20:.0f} of {t / 2**20:.0f} MB"))
            self._speedup_models()
            self._build_engines(gpu)
            SPEEDUP_FAILED.unlink(missing_ok=True)
            self._set(progress=1.0, detail="GPU speed-up ready.", line="speed-up ready")
            return True
        except Exception as e:  # noqa: BLE001
            SPEEDUP_FAILED.parent.mkdir(parents=True, exist_ok=True)
            SPEEDUP_FAILED.write_text(f"{time.time():.0f} {e}")
            self._set(line=f"speed-up skipped: {e}")
            return False

    def _speedup_models(self):
        import download_models as dm
        for dest, urls in dm.SPEEDUP_FILES.items():
            if dest.exists():
                continue
            for url in urls:
                try:
                    data = self._fetch(url, "Making Magic Pro faster on this graphics card", dest.name,
                                       lambda f: self._set(progress=0.6 + 0.15 * f))
                    dm.check(dest, data)
                    break
                except Exception as e:  # noqa: BLE001
                    self._set(line=f"{url} -> {e}")
            else:
                raise RuntimeError(f"couldn't download {dest.name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(dest)
        side = dm.ROOT / "batched" / "gfpgan_1.4.json"
        if not side.exists():
            side.write_text('{"tensorrt_fp16": true}')       # TensorRT FP16 verified for this export
        self._set(line="speed-up: HD swap on TensorRT")
        if not make_fast_swapper():
            raise RuntimeError("inswapper_128.onnx is missing")

    def _build_engines(self, gpu):
        """desktop/engines.py in its own process (the same model classes and options as the studio,
        so the studio reuses these engines): a few minutes, once per GPU."""
        py = paths.PYTHON_DIR / "python.exe"
        cmd = [str(py) if paths.INSTALLED else sys.executable, "-m", "desktop.engines"]
        env = {**os.environ, "PYTHONUTF8": "1"}
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="replace", env=env, cwd=str(paths.ROOT),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        done = 0
        for line in p.stdout:
            line = line.rstrip()
            if line:
                self._set(line=f"engines: {line}")
            if line.startswith(("ok ", "FAIL ")):
                done += 1
                self._set(progress=min(0.99, 0.75 + 0.04 * done))
        if p.wait() != 0:
            raise RuntimeError("building the TensorRT engines failed")
        ENGINES_MARK.parent.mkdir(parents=True, exist_ok=True)
        ENGINES_MARK.write_text(engines_key(gpu))

    # ----- 1. runtime -----
    def _install_runtime(self):
        self._set(phase="runtime", step="Installing the GPU runtime", progress=0.0, detail="Getting the list of packages…")
        pkgs = [ln for ln in LOCK.read_text().splitlines() if ln.strip() and not ln.startswith(("#", "-"))]
        target = paths.SITE_PACKAGES.with_name("site-packages.new")
        shutil.rmtree(target, ignore_errors=True)
        cmd = [str(paths.PYTHON_DIR / "python.exe"), "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
               "--no-warn-script-location", "--only-binary=:all:", "--no-deps", "--target", str(target), "-r", str(LOCK)]
        env = {**os.environ, "PYTHONUTF8": "1", "PIP_PROGRESS_BAR": "off"}
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="replace", env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        seen = 0
        for line in p.stdout:
            line = line.rstrip()
            if not line:
                continue
            self._set(line=line)
            m = re.match(r"\s*(Collecting|Downloading|Using cached)\s+(\S+)", line)
            if m and m.group(1) == "Collecting":
                seen += 1
                self._set(progress=min(0.95, seen / max(1, len(pkgs)) * 0.9), detail=f"{seen} of {len(pkgs)}: {m.group(2)}")
            elif m:
                size = re.search(r"\(([\d.]+\s*[kMG]B)\)", line)
                self._set(detail=f"Downloading {m.group(2).split('/')[-1][:60]}{' (' + size.group(1) + ')' if size else ''}")
            elif line.startswith("Installing collected packages"):
                self._set(progress=0.95, detail="Unpacking (this takes a minute)…")
        if p.wait() != 0:
            raise RuntimeError("Installing the GPU runtime failed. Check your internet connection and press Try again.")
        (target / MARK).write_text(runtime_id())
        old = paths.SITE_PACKAGES.with_name("site-packages.old")
        shutil.rmtree(old, ignore_errors=True)
        if paths.SITE_PACKAGES.exists():
            paths.SITE_PACKAGES.rename(old)
        target.rename(paths.SITE_PACKAGES)
        shutil.rmtree(old, ignore_errors=True)
        import importlib
        import site
        importlib.invalidate_caches()
        site.addsitedir(str(paths.SITE_PACKAGES))
        self._set(progress=1.0, detail="GPU runtime installed.", line="runtime installed")

    # ----- 2. models -----
    def _download_models(self):
        import download_models as dm
        for sub in ("swappers", "enhancers"):
            (dm.ROOT / sub).mkdir(parents=True, exist_ok=True)
        jobs = []
        if not all((dm.ROOT / n).exists() for n in ("det_10g.onnx", "w600k_r50.onnx", "2d106det.onnx")):
            jobs.append(("buffalo_l.zip", [dm.BUFFALO], None))
        jobs += [(dest.name, urls, dest) for dest, urls in dm.FILES.items() if not dest.exists()]
        for i, (name, urls, dest) in enumerate(jobs, 1):
            self._set(phase="models", step="Downloading the face models", m_i=i, m_n=len(jobs), progress=0.0)
            step = f"Downloading face models ({i} of {len(jobs)})"
            for url in urls:
                try:
                    data = self._fetch(url, step, name)
                    if dest is not None:
                        dm.check(dest, data)                 # our own hosted files carry a SHA-256
                    break
                except Exception as e:  # noqa: BLE001
                    self._set(line=f"{url} -> {e}")
            else:
                raise RuntimeError(f"Couldn't download {name}. Check your internet connection and press Try again.")
            if dest is None:
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    for member in z.namelist():
                        n = Path(member).name
                        if n in ("det_10g.onnx", "w600k_r50.onnx", "2d106det.onnx"):
                            (dm.ROOT / n).write_bytes(z.read(member))
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)     # e.g. models/occluder
                tmp = dest.with_suffix(".part")
                tmp.write_bytes(data)
                tmp.replace(dest)

    def _fetch(self, url, step, name, on_progress=None):
        req = urllib.request.Request(url, headers={"User-Agent": "MagicProDesktop"})
        with urllib.request.urlopen(req, timeout=60) as r:
            total = int(r.headers.get("Content-Length") or 0)
            buf, done, t0 = io.BytesIO(), 0, time.time()
            while chunk := r.read(1 << 20):
                buf.write(chunk)
                done += len(chunk)
                rate = done / max(0.1, time.time() - t0) / 2**20
                if on_progress:
                    on_progress(done / total if total else 0.0)
                    self._set(detail=f"{name}: {done / 2**20:.0f} of {total / 2**20:.0f} MB · {rate:.1f} MB/s")
                else:
                    self._set(step=step, progress=done / total if total else 0.0,
                              detail=f"{name}: {done / 2**20:.0f} of {total / 2**20:.0f} MB · {rate:.1f} MB/s")
            return buf.getvalue()
