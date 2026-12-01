"""TensorRT for the desktop app: the GPU speed-up for Face clarity and the face detector.

ONNX Runtime 1.32 (desktop/runtime.lock) loads TensorRT 10 (nvinfer_10.dll, nvonnxparser_10.dll).
NVIDIA's Windows wheel for it, tensorrt-cu13-libs 10.16.1.11, is 1.9 GB: mostly engine-builder data
for every GPU generation. This fetches only what this PC uses (300-450 MB) straight from NVIDIA's
package index with HTTP range requests: the runtime, the ONNX parser, the plugins and the builder data
for this GPU's generation, each checked (size and CRC from the wheel, and the SHA-256 pinned below)
before it is used. They go to models\\tensorrt, which updates keep (like the models).

Only for GPUs where it pays: RTX 20 and newer (compute capability 7.5+), not GeForce GTX 16xx, which
run full precision (app/onnx_utils.fp16_reliable) where TensorRT gains nothing. Standard library only.
"""
import hashlib
import os
import struct
import urllib.request
import zlib
from pathlib import Path

VERSION = "10.16.1.11"
WHEEL = f"https://pypi.nvidia.com/tensorrt-cu13-libs/tensorrt_cu13_libs-{VERSION}-py3-none-win_amd64.whl"
WHEEL_SIZE = 1911173812
PREFIX = "tensorrt_libs/"
# SHA-256 of each file as it comes out of the wheel (computed from NVIDIA's wheel; the wheel's own
# RECORD doesn't match its signed DLLs, so it can't be used)
SHA256 = {
    "nvinfer_10.dll": "73fd99ba7448ebe7b75f3a97bca5fd996f166fa75760f616c0b0eda5c2f7005b",
    "nvonnxparser_10.dll": "4474757aac9e6abe12b3086fa2ed95f97e93e7b26cc5e89dbada2670842f471e",
    "nvinfer_plugin_10.dll": "f0e70dc33c157c939465a76a328c7fec0c72be005b7cac6639134ec8502f7a42",
    "nvinfer_builder_resource_sm75_10.dll": "ac67f4219db18e5e24bb2022f746d6b61804cd4278b57f7908734317f0bb05d2",
    "nvinfer_builder_resource_sm80_10.dll": "edd5cea62a070fdabe6826aa4e51cbd123e045324758ee54f7254e2d63bd1afd",
    "nvinfer_builder_resource_sm86_10.dll": "35331ca0164b785b85a9f3d48bb7be1195af9d5ccb760033c0854e133f53b621",
    "nvinfer_builder_resource_sm89_10.dll": "5126cb3feb13ef2f5841fb30085cf304fa0dfacb7645078dd77c7fc8eeb125ad",
    "nvinfer_builder_resource_sm90_10.dll": "2fb60ef2998a876027fc4b99366af82d3c23fbfa5d4b5dbc8c82325d8ca66dc3",
    "nvinfer_builder_resource_sm100_10.dll": "c88d5abfccc601194b2a32c9e43956eb0c3435ee07114493d862e7c12640c17d",
    "nvinfer_builder_resource_sm120_10.dll": "3aa2d721ffa793cd5dc1088f4c1b98c29155aa64ad2fc1d5c12daa03f2a0e023",
    "nvinfer_builder_resource_ptx_10.dll": "29fcebf04f2bf6ac6a99b805953d02d0442eeafe0f45fe9fa162e43537e4285b",
}
# compute capability -> builder data; anything else (a GPU newer than this TensorRT) -> PTX
ARCH = {(7, 5): "sm75", (8, 0): "sm80", (8, 6): "sm86", (8, 9): "sm89", (9, 0): "sm90", (10, 0): "sm100", (12, 0): "sm120"}


def wanted(gpu_name, compute_cap):
    """TensorRT for this GPU? compute_cap like "12.0"."""
    if os.environ.get("MAGIC_TRT") == "0":
        return False
    try:
        cc = float(compute_cap)
    except (TypeError, ValueError):
        return False
    import re
    return cc >= 7.5 and not re.search(r"GTX\s*16\d\d", gpu_name or "", re.I)


def files_for(compute_cap):
    major, _, minor = str(compute_cap).partition(".")
    arch = ARCH.get((int(major), int(minor or 0)), "ptx")
    return ["nvinfer_10.dll", "nvonnxparser_10.dll", "nvinfer_plugin_10.dll", f"nvinfer_builder_resource_{arch}_10.dll"]


def marker(dest):
    return Path(dest) / ".installed"


def installed(dest, compute_cap):
    """All of this GPU's files there, from this TensorRT version (checked by size and a marker)."""
    dest = Path(dest)
    try:
        lines = marker(dest).read_text().split()
    except OSError:
        return False
    if not lines or lines[0] != VERSION:
        return False
    sizes = dict(x.split("=", 1) for x in lines[1:] if "=" in x)
    return all((dest / f).is_file() and str((dest / f).stat().st_size) == sizes.get(f) for f in files_for(compute_cap))


def _range(url, a, b, timeout=60):
    req = urllib.request.Request(url, headers={"Range": f"bytes={a}-{b}", "User-Agent": "MagicProDesktop"})
    return urllib.request.urlopen(req, timeout=timeout)


def members(url=WHEEL, size=WHEEL_SIZE):
    """The wheel's directory (zip central directory) without downloading it:
    {name: (method, compressed size, size, crc32, local header offset)}."""
    with _range(url, size - 65536, size - 1) as r:
        if r.status != 206:
            raise RuntimeError("NVIDIA's server didn't allow a partial download.")
        tail = r.read()
    i = tail.rfind(b"PK\x05\x06")
    if i < 0:
        raise RuntimeError("TensorRT package: no zip directory found.")
    cd_size, cd_off = struct.unpack("<II", tail[i + 12:i + 20])
    if cd_off == 0xFFFFFFFF:
        j = tail.rfind(b"PK\x06\x06")
        cd_size, cd_off = struct.unpack("<QQ", tail[j + 40:j + 56])
    with _range(url, cd_off, cd_off + cd_size - 1) as r:
        cd = r.read()
    out, p = {}, 0
    while cd[p:p + 4] == b"PK\x01\x02":
        method = struct.unpack("<H", cd[p + 10:p + 12])[0]
        crc, comp, usize = struct.unpack("<III", cd[p + 16:p + 28])
        nl, el, cl = struct.unpack("<HHH", cd[p + 28:p + 34])
        off = struct.unpack("<I", cd[p + 42:p + 46])[0]
        name = cd[p + 46:p + 46 + nl].decode()
        extra, k = cd[p + 46 + nl:p + 46 + nl + el], 0
        while k + 4 <= len(extra):                      # zip64 sizes and offset
            hid, hl = struct.unpack("<HH", extra[k:k + 4])
            if hid == 1:
                vals = [struct.unpack("<Q", extra[k + 4 + 8 * n:k + 12 + 8 * n])[0] for n in range(hl // 8)]
                if usize == 0xFFFFFFFF:
                    usize = vals.pop(0)
                if comp == 0xFFFFFFFF:
                    comp = vals.pop(0)
                if off == 0xFFFFFFFF:
                    off = vals.pop(0)
            k += 4 + hl
        out[name] = (method, comp, usize, crc, off)
        p += 46 + nl + el + cl
    return out


def fetch(name, info, dest, url=WHEEL, progress=None, sha256=None):
    """One member of the wheel into dest/<file name>: streamed, inflated, checked, then renamed."""
    method, comp, usize, crc, off = info
    with _range(url, off, off + 29) as r:
        h = r.read()
    nl, el = struct.unpack("<HH", h[26:30])
    start = off + 30 + nl + el
    target = Path(dest) / name.rsplit("/", 1)[-1]
    part = target.with_suffix(target.suffix + ".part")
    inflate = zlib.decompressobj(-15) if method == 8 else None
    sha, c, got, done = hashlib.sha256(), 0, 0, 0
    try:
        with _range(url, start, start + comp - 1, timeout=120) as r, open(part, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                done += len(chunk)
                data = inflate.decompress(chunk) if inflate else chunk
                f.write(data)
                sha.update(data)
                c = zlib.crc32(data, c)
                got += len(data)
                if progress:
                    progress(done, comp)
            if inflate:
                data = inflate.flush()
                f.write(data)
                sha.update(data)
                c = zlib.crc32(data, c)
                got += len(data)
    except (zlib.error, OSError) as e:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{target.name}: the download was incomplete or damaged ({e}).") from e
    if done != comp or got != usize or (c & 0xFFFFFFFF) != crc:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{target.name}: the download was incomplete or damaged.")
    want = sha256 if sha256 is not None else SHA256.get(target.name)
    if want and sha.hexdigest() != want:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{target.name}: not the file Magic Pro expects (checksum).")
    os.replace(part, target)
    return target, sha.hexdigest()


def install(dest, compute_cap, progress=None, url=WHEEL, size=WHEEL_SIZE):
    """Fetch this GPU's TensorRT files into dest. progress(done_bytes, total_bytes, file name)."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    marker(dest).unlink(missing_ok=True)
    index = members(url, size)
    names = files_for(compute_cap)
    infos = []
    for n in names:
        info = index.get(PREFIX + n)
        if info is None:
            raise RuntimeError(f"TensorRT package has no {n}.")
        infos.append((n, info))
    total = sum(i[1] for _, i in infos)
    base = 0
    sizes = []
    for n, info in infos:
        t = dest / n
        if not (t.is_file() and t.stat().st_size == info[2] and SHA256.get(n) and _sha(t) == SHA256[n]):
            fetch(PREFIX + n, info, dest, url, (lambda d, c, b=base, n=n: progress(b + d, total, n)) if progress else None)
        base += info[1]
        sizes.append(f"{n}={info[2]}")
    marker(dest).write_text(" ".join([VERSION] + sizes))
    return names


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
