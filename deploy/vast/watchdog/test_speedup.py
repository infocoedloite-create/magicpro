"""The GPU speed-up step of the desktop setup, without the internet: python deploy/vast/watchdog/test_speedup.py

A small wheel-like zip is served locally with HTTP range support (like NVIDIA's index), so
desktop/tensorrt.py fetches single members from it; then the setup's decisions are checked."""
import hashlib
import http.server
import io
import os
import tempfile
import threading
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from desktop import paths, setup as S, tensorrt as trt  # noqa: E402,F401

TMP = Path(tempfile.mkdtemp(prefix="speedup-"))
# a fake TensorRT wheel: the four files an RTX 50 card needs, plus one it doesn't
CONTENT = {n: os.urandom(200_000) + n.encode() * 1000 for n in trt.files_for("12.0") + ["nvinfer_builder_resource_sm86_10.dll"]}
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for n, data in CONTENT.items():
        z.writestr(trt.PREFIX + n, data)
WHEEL = buf.getvalue()
requests = []


class Ranged(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        a, b = self.headers["Range"].split("=")[1].split("-")
        a, b = int(a), min(int(b), len(WHEEL) - 1)
        requests.append((a, b))
        body = WHEEL[a:b + 1]
        if self.path.endswith("broken.whl") and len(body) > 100_000:
            body = body[:50_000] + bytes(len(body) - 50_000)        # a damaged download
        self.send_response(206)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ranged)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/tensorrt.whl"

# pinned checksums: the real ones are NVIDIA's; for the fake wheel, its own
real = dict(trt.SHA256)
trt.SHA256.clear()
trt.SHA256.update({n: hashlib.sha256(d).hexdigest() for n, d in CONTENT.items()})

# 1. only this GPU's files, checked, then marked; a second run downloads nothing
dest = TMP / "tensorrt"
idx = trt.members(URL, len(WHEEL))
assert set(idx) == {trt.PREFIX + n for n in CONTENT}, idx
assert not trt.installed(dest, "12.0")
seen = []
names = trt.install(dest, "12.0", lambda d, t, n: seen.append((d, t)), url=URL, size=len(WHEEL))
assert names == trt.files_for("12.0") and trt.installed(dest, "12.0")
assert sorted(p.name for p in dest.glob("*.dll")) == sorted(trt.files_for("12.0")), "not the other generations' files"
assert all((dest / n).read_bytes() == CONTENT[n] for n in names)
assert seen and seen[-1][0] == seen[-1][1], "progress reaches 100 %"
n_req = len(requests)
trt.install(dest, "12.0", url=URL, size=len(WHEEL))
assert len(requests) - n_req <= 3, "already there: only the zip directory is read again"
assert not trt.installed(dest, "8.6"), "another GPU generation needs its own builder file"

# 2. a damaged or unexpected file is refused, and nothing half-written stays
bad = TMP / "bad"
try:
    trt.install(bad, "12.0", url=URL.replace("tensorrt.whl", "broken.whl"), size=len(WHEEL))
    raise AssertionError("damaged download accepted")
except RuntimeError as e:
    assert "damaged" in str(e) or "incomplete" in str(e), e
assert not list(bad.glob("*.part")) and not trt.installed(bad, "12.0")
trt.SHA256["nvonnxparser_10.dll"] = "0" * 64
try:
    trt.install(TMP / "other", "12.0", url=URL, size=len(WHEEL))
    raise AssertionError("wrong checksum accepted")
except RuntimeError as e:
    assert "checksum" in str(e), e
trt.SHA256.clear()
trt.SHA256.update(real)
assert len(trt.SHA256) == 11 and all(len(v) == 64 for v in trt.SHA256.values())

# 3. which GPUs get it
assert trt.wanted("NVIDIA GeForce RTX 5070", "12.0") and trt.wanted("NVIDIA GeForce RTX 2060", "7.5")
assert not trt.wanted("NVIDIA GeForce GTX 1650 Ti", "7.5"), "GTX 16xx runs full precision: no gain"
assert not trt.wanted("NVIDIA GeForce GTX 1080", "6.1") and not trt.wanted("", "")
assert trt.files_for("12.0")[-1].endswith("sm120_10.dll") and trt.files_for("8.9")[-1].endswith("sm89_10.dll")
assert trt.files_for("12.1")[-1].endswith("ptx_10.dll"), "a GPU newer than this TensorRT: PTX"

# 4. the setup: pending only on such GPUs, never fails, waits a day after a failure
S.paths.INSTALLED = True
S.TRT_DIR, S.ENGINES_MARK, S.SPEEDUP_FAILED = TMP / "t", TMP / "cache" / ".built", TMP / "failed"
S._gpu_cache["gpu"] = {"ok": True, "name": "NVIDIA GeForce GTX 1650 Ti", "compute_cap": "7.5", "driver": "590.0"}
assert not S.speedup_pending()
S._gpu_cache["gpu"] = {"ok": True, "name": "NVIDIA GeForce RTX 5070", "compute_cap": "12.0", "driver": "590.0"}
assert S.speedup_pending()
st = S.Setup()
trt.WHEEL, trt.WHEEL_SIZE = URL.replace("tensorrt.whl", "broken.whl"), len(WHEEL)
assert st.speedup() is False, "a failed speed-up returns False, never raises"
assert S.SPEEDUP_FAILED.exists() and not S.speedup_pending(), "and waits a day before trying again"
assert any("speed-up skipped" in x for x in st.s["log"])
S.SPEEDUP_FAILED.unlink()
assert S.speedup_pending()
# progress: the stage weights only count what this run does
st._set(plan=["speedup"], phase="speedup", progress=0.5)
assert abs(st.s["overall"] - 0.5) < 1e-6, st.s["overall"]
st._set(plan=["runtime", "models", "speedup"], phase="runtime", progress=1.0)
assert abs(st.s["overall"] - 0.3) < 1e-6, st.s["overall"]
srv.shutdown()
print("speed-up: all ok")
