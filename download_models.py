"""Download the public models. InSwapper 512 / 512 Live / Studio are not public: copy those
.onnx files into models/swappers yourself."""
import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "models"
FF = "https://github.com/facefusion/facefusion-assets/releases/download"

FILES = {
    ROOT / "swappers" / "inswapper_128.onnx": [f"{FF}/models-3.0.0/inswapper_128.onnx", f"{FF}/models/inswapper_128.onnx"],
    ROOT / "swappers" / "inswapper_128_fp16.onnx": [f"{FF}/models-3.0.0/inswapper_128_fp16.onnx", f"{FF}/models/inswapper_128_fp16.onnx"],
    ROOT / "enhancers" / "gfpgan_1.4.onnx": [f"{FF}/models-3.0.0/gfpgan_1.4.onnx", f"{FF}/models/gfpgan_1.4.onnx"],
    ROOT / "enhancers" / "gpen_bfr_512.onnx": [f"{FF}/models-3.0.0/gpen_bfr_512.onnx", f"{FF}/models/GPEN-BFR-512.onnx"],
}
# Hands and objects in front of the face stay real (app/occluder.py). FaceOcc (MIT licence,
# huggingface.co/mertakin/FaceOcc) exported once by tools/export_faceocc.py; served next to the
# desktop installer from deploy/launcher/downloads/models/ (copy it there before a website deploy).
SITES = ("https://magicpro-desk.nacgenai.in", "https://magicpro.nacgenai.in")
FILES[ROOT / "occluder" / "faceocc.onnx"] = [f"{s}/dl/models/faceocc.onnx" for s in SITES]
# Desktop GPU speed-up only (RTX cards, desktop/setup.py): GFPGAN 1.4 re-exported to stay correct in
# TensorRT FP16 (tools/export_gfpgan_batched.py; 48 dB PSNR against full precision). The app uses it
# instead of enhancers/gfpgan_1.4.onnx when it is there (app/enhancer.py).
SPEEDUP_FILES = {ROOT / "batched" / "gfpgan_1.4.onnx": [f"{s}/dl/models/gfpgan_1.4_trt.onnx" for s in SITES]}
# Files we host ourselves are checked against their SHA-256, so a broken or altered download is refused.
SHA256 = {ROOT / "occluder" / "faceocc.onnx": "a8817f768a5762211686c1a2ad1d7ca5cfda5a235967805f8f8f7c63e37c30c7",
          ROOT / "batched" / "gfpgan_1.4.onnx": "04ecea60a008875326f775630278c35e02e4e83c0ca6d5d2f0914d8526ad0160"}
BUFFALO = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"


def check(dest, data):
    """Raise when a file with a known SHA-256 doesn't match (a cut-off or altered download)."""
    want = SHA256.get(dest)
    if want and hashlib.sha256(data).hexdigest() != want:
        raise ValueError(f"{dest.name}: checksum mismatch")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "model-downloader"})
    with urllib.request.urlopen(req, timeout=60) as r:
        total = int(r.headers.get("Content-Length") or 0)
        buf, done = io.BytesIO(), 0
        while chunk := r.read(1 << 20):
            buf.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done / 2**20:7.1f} / {total / 2**20:.1f} MB", end="", flush=True)
        print()
        return buf.getvalue()


def main():
    for sub in ("swappers", "enhancers"):
        (ROOT / sub).mkdir(parents=True, exist_ok=True)

    if not all((ROOT / n).exists() for n in ("det_10g.onnx", "w600k_r50.onnx", "2d106det.onnx")):
        print("buffalo_l (SCRFD detector + ArcFace + 106 landmarks)")
        with zipfile.ZipFile(io.BytesIO(fetch(BUFFALO))) as z:
            for member in z.namelist():
                name = Path(member).name
                if name in ("det_10g.onnx", "w600k_r50.onnx", "2d106det.onnx"):
                    (ROOT / name).write_bytes(z.read(member))

    failed = []
    for dest, urls in FILES.items():
        if dest.exists():
            continue
        print(dest.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        for url in urls:
            try:
                data = fetch(url)
                check(dest, data)
                dest.write_bytes(data)
                break
            except Exception as e:  # noqa: BLE001
                print(f"  {url} -> {e}")
        else:
            failed.append(dest.name)

    print("\nDone." if not failed else f"\nCould not download: {', '.join(failed)}")
    print("Put InSwapper 512 / 512 Live / Studio .onnx files in models/swappers to use them.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
