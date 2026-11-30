"""Public names in the studio (app/branding.py): python deploy/vast/watchdog/test_branding.py
Needs node on PATH for the script check."""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
sys.path.insert(0, ROOT)
from app import branding as b  # noqa: E402

SWAPS = [{"id": "inswapper_128", "name": "InSwapper 128", "size_mb": 530},
         {"id": "inswapper_128_fp16", "name": "InSwapper 128 FP16", "size_mb": 265},
         {"id": "inswapper_512_live", "name": "InSwapper 512 Live", "detail": "256 px swap, fast"},
         {"id": "inswapper_512", "name": "InSwapper 512", "detail": "512 px swap"},
         {"id": "inswapper_studio", "name": "InSwapper Studio", "detail": "512 px, full precision + skin tone match"},
         {"id": "simswap_256", "name": "Simswap 256", "size_mb": 300}]
ENHS = [{"id": "gfpgan_1.4", "name": "GFPGAN 1.4", "size_mb": 330}, {"id": "codeformer", "name": "CodeFormer", "size_mb": 360}]
SECRET_WORDS = re.compile(r"inswapper|gfpgan|codeformer|simswap|onnx|fp16|\bmb\b|\d+ px", re.I)

pub, _, _ = b.swappers(SWAPS)
assert [p["name"] for p in pub] == ["Standard Plus", "Standard", "HD Live", "HD", "Studio", "Custom 1"]
assert not SECRET_WORDS.search(repr(pub)), pub
epub, _, _ = b.enhancers(ENHS)
assert [p["name"] for p in epub] == ["Face clarity", "Face enhance 1"] and not SECRET_WORDS.search(repr(epub))

# settings go out with neutral ids and come back mapped to the real ones
out = b.public_settings({"swapper": "inswapper_512_live", "enhancer": "gfpgan_1.4", "fps": 30}, SWAPS, ENHS)
assert out == {"swapper": "hd-live", "enhancer": "clarity", "fps": 30}
back = b.internal_patch({"swapper": "studio", "enhancer": "enhance-1", "mask_blur": 0.3}, SWAPS, ENHS)
assert back == {"swapper": "inswapper_studio", "enhancer": "codeformer", "mask_blur": 0.3}
assert b.internal_patch({"enhancer": ""}, SWAPS, ENHS) == {"enhancer": ""}            # "Off" stays off
assert b.internal_patch({"swapper": "inswapper_128"}, SWAPS, ENHS)["swapper"] == "inswapper_128"   # owner's own use

# stats: no runtime or encoder, and no internals in error messages
s = b.public_stats({"fps": 30, "swap_provider": "TensorrtExecutionProvider", "encoder": "h264_nvenc", "batch": {"swap": 2},
                    "error": "Missing models/det_10g.onnx. Run setup.ps1."})
assert s == {"fps": 30, "error": b.GENERIC_ERROR}
assert b.public_stats({"error": "No face found. Use a clear photo."})["error"] == "No face found. Use a clear photo."

# the studio's own files go out without comment lines, and the script still runs
for name, kind in (("app.js", "js"), ("style.css", "css"), ("index.html", "html"), ("output.html", "html")):
    path = os.path.join(ROOT, "static", name)
    if not os.path.exists(path):
        continue
    src = open(path, encoding="utf-8").read()
    out = b.strip_comments(src, kind)
    assert len(out) < len(src) or kind == "html", name
    for word in ("Vast", "watchdog", "WebCodecs", "deploy/"):
        hits = [ln for ln in out.splitlines() if word in ln and (ln.strip().startswith("//") or ln.strip().startswith("/*"))]
        assert not hits, (name, word, hits[:2])
    if kind == "js":
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(out)
        r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True, shell=os.name == "nt")
        os.unlink(f.name)
        assert r.returncode == 0, r.stderr
print("branding: all ok")
