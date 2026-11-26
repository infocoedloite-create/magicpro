"""Low-delay live defaults (app/pipeline.py LIVE_PROFILE): python deploy/vast/watchdog/test_live_profile.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from app.pipeline import LIVE_PROFILE, NEW_USER_SETTINGS, Settings, Space  # noqa: E402

tools = lambda: (None, None)  # noqa: E731
d = Path(tempfile.mkdtemp())

# a user saved 1080p + Face clarity before: moved once to 720p, Face clarity off, and saved
f = d / "old" / "settings.json"
f.parent.mkdir()
f.write_text(json.dumps({"resolution": "1080p", "enhancer": "gfpgan_1.4", "fps": 30, "mirror": True}))
sp = Space(f, d / "old" / "lib", tools)
assert sp.s.resolution == "720p" and sp.s.enhancer == "" and sp.s.live_profile == LIVE_PROFILE
assert sp.s.mirror is True                                   # their other choices are untouched
saved = json.loads(f.read_text())
assert saved["resolution"] == "720p" and saved["live_profile"] == LIVE_PROFILE

# afterwards they choose 1080p again: it stays (the move happens only once)
sp.update({"resolution": "1080p"})
sp2 = Space(f, d / "old" / "lib", tools)
assert sp2.s.resolution == "1080p", sp2.s.resolution

# a brand-new user starts low-delay
sp3 = Space(d / "new" / "settings.json", d / "new" / "lib", tools, defaults=NEW_USER_SETTINGS)
assert sp3.s.resolution == "720p" and sp3.s.enhancer == "" and sp3.s.live_profile == LIVE_PROFILE
assert Settings().resolution == "720p"

# keyframes only when needed, both ways
root = Path(__file__).resolve().parents[3]
assert "c.gop_size = fps * 60" in (root / "app" / "h264stream.py").read_text(encoding="utf-8")
assert "id % (fps * 60) === 0" in (root / "static" / "app.js").read_text(encoding="utf-8")
print("live profile: all ok")
