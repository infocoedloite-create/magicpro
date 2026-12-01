"""Paste the swapped / restored face back into the frame on the GPU.

paste_back (app/blending.py) was the largest CPU cost per frame: a bicubic warp of the face crop
over the whole face area (~800x800 at 1080p), a bilinear warp of the mask, the edge-detail pass
(two 11-tap blurs) and the blend, twice per frame (swap + Face clarity). On a host with a slow
CPU that alone took ~20 ms per frame. Here the same steps run as one small ONNX graph on the
GPU (CUDA execution provider, no extra libraries): only the face area goes up and comes back.

Same maths as the CPU path: GridSample cubic (A = -0.75, OpenCV's INTER_CUBIC) with edge
replication for the face, bilinear with zeros outside for the mask, OpenCV's Gaussian kernel and
reflect-101 border for the detail blur, convertScaleAbs-style rounding and blendLinear's
(a*w1 + b*w2) / (w1 + w2 + 1e-5). OpenCV snaps sample positions to 1/32 pixel, this doesn't, so
results differ by at most a level or two in a few edge pixels (checked by the tests).
MAGIC_GPU_PASTE=0 turns it off.
"""
import os
import threading

import cv2
import numpy as np

from .blending import DETAIL_SIGMA     # the same fine-texture scale as the CPU path
_lock = threading.Lock()
_inst = None


def _gauss_taps(sigma):
    k = int(round(sigma * 4 * 2 + 1)) | 1          # OpenCV's kernel size for float images
    return cv2.getGaussianKernel(k, sigma, cv2.CV_32F).reshape(-1).astype(np.float32)


def build_model(detail: bool):
    """-> serialized ONNX model. Inputs: crop f32 [S,S,3], mask f32 [S,S], roi u8 [H,W,3],
    theta f32 [6] (ROI pixel -> normalized crop position), detail f32 [1], and with detail the
    texture map f32 [S,S] (blending.paste_back texture=, zeros for none). Output u8 [H,W,3]."""
    import onnx
    from onnx import TensorProto, helper as h

    nodes, inits = [], []

    def const(name, arr):
        inits.append(onnx.numpy_helper.from_array(np.asarray(arr), name))
        return name

    def n(op, ins, out, **kw):
        nodes.append(h.make_node(op, ins, [out], **kw))
        return out

    # face crop and mask to NCHW
    n("Transpose", ["crop"], "crop_t", perm=[2, 0, 1])
    n("Unsqueeze", ["crop_t", const("ax0", np.array([0], np.int64))], "crop4")
    n("Unsqueeze", ["mask", const("ax01", np.array([0, 1], np.int64))], "mask4")
    n("Cast", ["roi"], "roi_f", to=TensorProto.FLOAT)
    n("Transpose", ["roi_f"], "roi_t", perm=[2, 0, 1])
    n("Unsqueeze", ["roi_t", "ax0"], "roi4")

    # sampling grid: for ROI pixel (x, y), the crop position theta . (x, y, 1)
    n("Shape", ["roi"], "shp")
    n("Gather", ["shp", const("i0", np.array(0, np.int64))], "H", axis=0)
    n("Gather", ["shp", const("i1", np.array(1, np.int64))], "W", axis=0)
    zero, one = const("z64", np.array(0, np.int64)), const("o64", np.array(1, np.int64))
    n("Range", [zero, "W", one], "xs_i")
    n("Range", [zero, "H", one], "ys_i")
    n("Cast", ["xs_i"], "xs", to=TensorProto.FLOAT)
    n("Cast", ["ys_i"], "ys", to=TensorProto.FLOAT)
    n("Unsqueeze", ["xs", "ax0"], "X")                                   # [1, W]
    n("Unsqueeze", ["ys", const("ax1", np.array([1], np.int64))], "Y")   # [H, 1]
    for i in range(6):
        n("Gather", ["theta", const(f"t{i}i", np.array(i, np.int64))], f"t{i}", axis=0)
    for name, (a, b, c) in (("gx", ("t0", "t1", "t2")), ("gy", ("t3", "t4", "t5"))):
        n("Mul", ["X", a], f"{name}_x")
        n("Mul", ["Y", b], f"{name}_y")
        n("Add", [f"{name}_x", f"{name}_y"], f"{name}_xy")
        n("Add", [f"{name}_xy", c], name)
        n("Unsqueeze", [name, const(f"{name}_ax", np.array([2], np.int64))], f"{name}3")
    n("Concat", ["gx3", "gy3"], "grid3", axis=2)
    n("Unsqueeze", ["grid3", "ax0"], "grid")

    n("GridSample", ["crop4", "grid"], "warped", mode="cubic", padding_mode="border", align_corners=1)
    n("GridSample", ["mask4", "grid"], "m", mode="linear", padding_mode="zeros", align_corners=1)
    f_one = const("f1", np.array(1.0, np.float32))
    n("Sub", [f_one, "m"], "inv")

    if detail:
        taps = _gauss_taps(DETAIL_SIGMA)
        r = len(taps) // 2
        wh = const("wh", np.tile(taps.reshape(1, 1, 1, -1), (3, 1, 1, 1)))
        wv = const("wv", np.tile(taps.reshape(1, 1, -1, 1), (3, 1, 1, 1)))
        ph = const("ph", np.array([0, 0, 0, r, 0, 0, 0, r], np.int64))
        pv = const("pv", np.array([0, 0, r, 0, 0, 0, r, 0], np.int64))

        def blur(x, tag):
            n("Pad", [x, ph], f"{tag}_ph", mode="reflect")
            n("Conv", [f"{tag}_ph", wh], f"{tag}_h", group=3)
            n("Pad", [f"{tag}_h", pv], f"{tag}_pv", mode="reflect")
            return n("Conv", [f"{tag}_pv", wv], f"{tag}_b", group=3)

        n("Sub", ["roi4", blur("roi4", "br")], "hf_real")
        n("Sub", ["warped", blur("warped", "bw")], "hf_swap")
        n("Sub", ["hf_real", "hf_swap"], "hf")
        n("Mul", ["m", "inv"], "mi")
        n("Mul", ["detail", const("f4", np.array(4.0, np.float32))], "d4")
        n("Mul", ["mi", "d4"], "band_e")
        # real texture over the face: band = min(1, 4m(1-m)*detail + m*texture)
        n("Unsqueeze", ["tmap", "ax01"], "tmap4")
        n("GridSample", ["tmap4", "grid"], "tw", mode="linear", padding_mode="zeros", align_corners=1)
        n("Mul", ["m", "tw"], "mt")
        n("Add", ["band_e", "mt"], "band_t")
        n("Min", ["band_t", f_one], "band")
        n("Mul", ["hf", "band"], "hfb")
        n("Add", ["warped", "hfb"], "w2")
    else:
        n("Identity", ["warped"], "w2")

    f0, f255 = const("f0", np.array(0.0, np.float32)), const("f255", np.array(255.0, np.float32))
    n("Max", ["w2", f0], "w_pos")                      # convertScaleAbs(max(w, 0)) -> uint8
    n("Round", ["w_pos"], "w_r")
    n("Clip", ["w_r", f0, f255], "w8")
    n("Mul", ["w8", "m"], "a")                         # blendLinear(w8, roi, m, 1 - m)
    n("Mul", ["roi4", "inv"], "b")
    n("Add", ["a", "b"], "ab")
    n("Add", ["m", "inv"], "ws")
    n("Add", ["ws", const("eps", np.array(1e-5, np.float32))], "ws_e")
    n("Div", ["ab", "ws_e"], "bl")
    n("Round", ["bl"], "bl_r")
    n("Clip", ["bl_r", f0, f255], "bl_c")
    n("Squeeze", ["bl_c", "ax0"], "bl3")
    n("Transpose", ["bl3"], "bl_hwc", perm=[1, 2, 0])
    n("Cast", ["bl_hwc"], "out", to=TensorProto.UINT8)

    graph = h.make_graph(
        nodes, "paste_back",
        [h.make_tensor_value_info("crop", TensorProto.FLOAT, ["S", "S", 3]),
         h.make_tensor_value_info("mask", TensorProto.FLOAT, ["S", "S"]),
         h.make_tensor_value_info("roi", TensorProto.UINT8, ["H", "W", 3]),
         h.make_tensor_value_info("theta", TensorProto.FLOAT, [6]),
         h.make_tensor_value_info("detail", TensorProto.FLOAT, [1])]
        + ([h.make_tensor_value_info("tmap", TensorProto.FLOAT, ["S", "S"])] if detail else []),
        [h.make_tensor_value_info("out", TensorProto.UINT8, ["H", "W", 3])],
        initializer=inits)
    model = h.make_model(graph, opset_imports=[h.make_opsetid("", 20)])
    model.ir_version = 9
    onnx.checker.check_model(model)
    return model.SerializeToString()


class GpuPaste:
    def __init__(self, providers=None):
        import onnxruntime as ort
        from . import config
        if providers is None:
            providers = [("CUDAExecutionProvider", {"device_id": config.GPU_ID,
                                                    # face areas change size every frame: no per-shape benchmark
                                                    "cudnn_conv_algo_search": "HEURISTIC"})]
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 1
        self.sessions = {d: ort.InferenceSession(build_model(d), sess_options=so, providers=providers)
                         for d in (False, True)}
        self.provider = self.sessions[True].get_providers()[0]

    def paste(self, frame, crop, IMr, mask, detail, x0, y0, x1, y1, texture=None):
        """Blend the crop into frame[y0:y1, x0:x1] in place. IMr maps crop pixels to ROI pixels, as
        cv2.warpAffine takes it (it samples with the inverse, so do we)."""
        s = crop.shape[0]
        A = cv2.invertAffineTransform(np.asarray(IMr, np.float64))   # ROI pixel -> crop pixel
        k = 2.0 / (s - 1)                                  # align_corners=1: pixel 0 -> -1, s-1 -> +1
        theta = np.array([A[0, 0] * k, A[0, 1] * k, A[0, 2] * k - 1.0,
                          A[1, 0] * k, A[1, 1] * k, A[1, 2] * k - 1.0], np.float32)
        roi = np.ascontiguousarray(frame[y0:y1, x0:x1])
        full = detail > 0 or texture is not None
        feeds = {"crop": np.ascontiguousarray(crop, dtype=np.float32),
                 "mask": np.ascontiguousarray(mask, dtype=np.float32),
                 "roi": roi, "theta": theta, "detail": np.array([detail], np.float32)}
        if full:
            feeds["tmap"] = (np.zeros((s, s), np.float32) if texture is None
                             else np.ascontiguousarray(texture, dtype=np.float32))
        out = self.sessions[full].run(None, feeds)[0]
        frame[y0:y1, x0:x1] = out


def get():
    """The shared GPU paster, or None (no CUDA, or MAGIC_GPU_PASTE=0): callers use the CPU path."""
    global _inst
    if _inst is None:
        with _lock:
            if _inst is None:
                _inst = False
                if os.environ.get("MAGIC_GPU_PASTE", "1") != "0":
                    try:
                        import onnxruntime as ort
                        if "CUDAExecutionProvider" in ort.get_available_providers():
                            g = GpuPaste()
                            if g.provider == "CUDAExecutionProvider":
                                _inst = g
                    except Exception as e:  # noqa: BLE001  never break the swap over this
                        print(f"[gpu paste] off: {e}", flush=True)
    return _inst or None
