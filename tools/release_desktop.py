"""Ship a face-swap / studio change to every installed Magic Pro Desktop in one command.

The desktop app runs the SAME app/ and static/ face-swap code as the web studio, so a change there
is already in the desktop build. This packages it and publishes a signed release; installed apps
check for it (every 6 hours and at launch) and update themselves.

    py -3.12 tools/release_desktop.py --build --notes "Faster enhancer"

Steps it runs:
  1. --build  : build the installer (desktop/build/build.ps1); otherwise use the newest dist/MagicPro-Setup-*.exe
  2. upload   : copy the installer to your public bucket  (--bucket gs://... , or set DESKTOP_RELEASE_BUCKET)
  3. sign     : make the signed release manifest with keys/release.key
  4. publish  : with --publish, write it to the live release config (needs gcloud auth); else it prints the
                JSON for you to paste on the admin page (Desktop keys > Latest release)

One-time setup (you, once): create the public bucket and the two keys. See docs/desktop.md.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.desktop_release import sign_manifest  # noqa: E402


def sh(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def main():
    from desktop.version import VERSION
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="build the installer first (build.ps1)")
    ap.add_argument("--bucket", default="", help="gs://your-bucket (or env DESKTOP_RELEASE_BUCKET)")
    ap.add_argument("--channel", default="stable", choices=["stable", "beta"])
    ap.add_argument("--notes", default="")
    ap.add_argument("--min-version", default="0.0.0", help="force versions below this to update before use")
    ap.add_argument("--publish", action="store_true", help="also write it live (gcloud auth); else print to paste in admin")
    ap.add_argument("--project", default="magicprov2")
    ap.add_argument("--key", type=Path, default=ROOT / "keys" / "release.key")
    a = ap.parse_args()
    import os
    bucket = (a.bucket or os.environ.get("DESKTOP_RELEASE_BUCKET", "")).rstrip("/")
    if not bucket.startswith("gs://"):
        sys.exit("Give --bucket gs://your-bucket (create it once; see docs/desktop.md).")
    if not a.key.exists():
        sys.exit(f"{a.key} missing (the release signing key; run tools/desktop_keys.py once).")

    if a.build:
        ps = "powershell.exe" if sys.platform == "win32" else "pwsh"
        sh([ps, "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "desktop" / "build" / "build.ps1")])

    installer = ROOT / "dist" / f"MagicPro-Setup-{VERSION}.exe"
    if not installer.exists():
        cands = sorted((ROOT / "dist").glob("MagicPro-Setup-*.exe"), key=lambda p: p.stat().st_mtime)
        if not cands:
            sys.exit("No installer in dist/. Run with --build.")
        installer = cands[-1]
    print(f"installer: {installer.name} ({installer.stat().st_size // 2**20} MB)")

    obj = f"{bucket}/{installer.name}"
    url = "https://storage.googleapis.com/" + bucket[len("gs://"):] + "/" + installer.name
    sh(["gcloud", "storage", "cp", str(installer), obj, "--cache-control=public, max-age=60", f"--project={a.project}"])

    import hashlib
    data = installer.read_bytes()
    m = {"channel": a.channel, "version": VERSION, "min_version": a.min_version, "notes": a.notes[:300],
         "published": int(time.time()),
         "full": {"url": url, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}
    signed = sign_manifest(m, a.key.read_text(encoding="utf-8"))
    out = json.dumps(signed, indent=2)
    (installer.with_suffix(".manifest.json")).write_text(out + "\n", encoding="utf-8")

    if a.publish:
        token = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True).stdout.strip()
        if not token:
            sys.exit("gcloud isn't signed in; run `gcloud auth login` or publish by pasting the JSON in the admin page.")
        import urllib.request
        doc = {"fields": {"manifest": _fs(signed), "t": {"doubleValue": time.time()}}}
        uri = (f"https://firestore.googleapis.com/v1/projects/{a.project}/databases/(default)/documents/"
               f"config/desktop_release_{a.channel}")
        req = urllib.request.Request(uri, json.dumps(doc).encode(), method="PATCH",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
        print(f"\nPublished v{VERSION} on {a.channel}. Installed apps update within 6 hours or at their next start.")
    else:
        print("\nSigned manifest (paste it on the admin page -> Desktop keys -> Latest release -> Publish):\n")
        print(out)
    return 0


def _fs(v):
    """A Python value as a Firestore typed value (for the manifest map)."""
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {k: _fs(x) for k, x in v.items()}}}
    if isinstance(v, list):
        return {"arrayValue": {"values": [_fs(x) for x in v]}}
    return {"nullValue": None}


if __name__ == "__main__":
    sys.exit(main())
