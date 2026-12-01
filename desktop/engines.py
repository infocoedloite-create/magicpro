"""Builds the TensorRT engines once for this GPU: python -m desktop.engines

Run by the setup (desktop/setup.py, GPU speed-up) after TensorRT is downloaded. It loads every model
through the same classes and options as the studio, so the studio finds the engines in
models\\.trt_cache and starts in seconds. One line per model: "ok <name> <seconds>" or
"FAIL <name> <error>"; exit code 1 if any failed. (tools/warmup.py does the same on servers; it is
not shipped with the desktop app.)
"""
import sys
import time

from . import paths


def main():
    paths.setup_env()
    import numpy as np

    from app import config
    from app.enhancer import FaceEnhancer
    from app.pipeline import Engine
    from app.swapper import FaceSwapper

    failed = 0

    def timed(label, fn):
        nonlocal failed
        t = time.perf_counter()
        try:
            fn()
            print(f"ok    {label:34} {time.perf_counter() - t:6.1f}s", flush=True)
        except Exception as e:  # noqa: BLE001  report and go on with the other models
            failed += 1
            print(f"FAIL  {label:34} {e}", flush=True)

    e = Engine()
    frame = np.zeros((720, 1280, 3), np.uint8)
    kps = np.array([[580, 300], [700, 300], [640, 370], [590, 430], [690, 430]], np.float32)
    timed("detector", lambda: (e.detector.detect(frame), e.detector.detect(frame, 320)))
    timed("landmarks", lambda: e.landmarks and e.landmarks.detect(frame, np.array([520, 200, 760, 500], np.float32)))
    timed("occluder", lambda: e.occluder and e.occluder.visible(frame, kps))
    for name in sorted(p.stem for p in config.SWAPPERS.glob("*.onnx")):
        timed(f"swapper {name}", lambda n=name: e._get(e._swappers, config.SWAPPERS, FaceSwapper, n))
    for name in sorted(p.stem for p in config.ENHANCERS.glob("*.onnx")):
        timed(f"enhancer {name}", lambda n=name: e._get(e._enhancers, config.ENHANCERS, FaceEnhancer, n)._run(
            np.zeros((512, 512, 3), np.uint8), 0.7))
    print("engines done" if not failed else f"engines done, {failed} failed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
