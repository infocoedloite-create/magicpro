"""Low-delay live without touching face quality: python deploy/vast/watchdog/test_live_profile.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from app import config  # noqa: E402
from app.pipeline import NEW_USER_SETTINGS, Settings, Space  # noqa: E402

# without the model file on this machine the app drops an enhancer it can't load (pick_default_models)
HAVE_GFPGAN = (config.ENHANCERS / "gfpgan_1.4.onnx").exists()

tools = lambda: (None, None)  # noqa: E731
d = Path(tempfile.mkdtemp())

# a user's own choices (1080p, Face clarity) are never changed behind their back
f = d / "old" / "settings.json"
f.parent.mkdir()
f.write_text(json.dumps({"resolution": "1080p", "enhancer": "gfpgan_1.4"}))
sp = Space(f, d / "old" / "lib", tools)
assert sp.s.resolution == "1080p" and (sp.s.enhancer == "gfpgan_1.4" or not HAVE_GFPGAN)
assert json.loads(f.read_text())["enhancer"] == "gfpgan_1.4"          # the saved choice is not rewritten

# a brand-new user starts with Face clarity on, at 720p
sp3 = Space(d / "new" / "settings.json", d / "new" / "lib", tools, defaults=NEW_USER_SETTINGS)
assert sp3.s.resolution == "720p" and NEW_USER_SETTINGS["enhancer"] == "gfpgan_1.4"
assert Settings().resolution == "720p"

# keyframes only when needed, both ways (no periodic bursts)
root = Path(__file__).resolve().parents[3]
assert "c.gop_size = fps * 60" in (root / "app" / "h264stream.py").read_text(encoding="utf-8")
assert "id % (fps * 60) === 0" in (root / "static" / "app.js").read_text(encoding="utf-8")
print("live profile: all ok")
