"""Make models/occluder/faceocc.onnx (hands and objects in front of the face stay real, app/occluder.py).

FaceOcc: U-Net with a ResNet18 encoder, MIT licence, https://huggingface.co/mertakin/FaceOcc
(based on FaceOcc by Xiangnan Yin and Liming Chen). Only the weights are published, so this builds
the network, loads them and exports ONNX once. Needs its own throwaway venv (CPU torch is enough):

    uv venv occ-venv --python 3.12
    uv pip install --python occ-venv/bin/python --index-url https://download.pytorch.org/whl/cpu torch torchvision
    uv pip install --python occ-venv/bin/python segmentation-models-pytorch safetensors onnx onnxscript onnxruntime
    occ-venv/bin/python tools/export_faceocc.py

The studio runs without the file (the occlusion switch then does nothing).
"""
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "models" / "occluder"
REPO = "https://huggingface.co/mertakin/FaceOcc/resolve/main/"


def fetch(name, dest):
    if not dest.exists():
        print("downloading", name)
        with urllib.request.urlopen(REPO + name) as r, open(dest.with_suffix(".part"), "wb") as f:
            shutil.copyfileobj(r, f)
        dest.with_suffix(".part").rename(dest)
    return dest


def main():
    import numpy as np
    import onnxruntime as ort
    import segmentation_models_pytorch as smp
    import torch
    from safetensors.torch import load_file

    OUT.mkdir(parents=True, exist_ok=True)
    weights = fetch("model.safetensors", OUT / "faceocc.safetensors")
    fetch("LICENSE", OUT / "FaceOcc-LICENSE.txt")

    m = smp.Unet(encoder_name="resnet18", encoder_weights=None, in_channels=3, classes=1)
    m.load_state_dict(load_file(str(weights)), strict=True)
    m.eval()
    x = torch.rand(2, 3, 256, 256)
    onnx_path = OUT / "faceocc.onnx"
    torch.onnx.export(m, x, str(onnx_path), input_names=["input"], output_names=["logits"],
                      dynamic_axes={"input": {0: "n"}, "logits": {0: "n"}}, opset_version=17, dynamo=False)
    ref = m(x).detach().numpy()
    out = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"]).run(None, {"input": x.numpy()})[0]
    diff = float(np.abs(out - ref).max())
    weights.unlink()                                  # only the ONNX file is used
    print("wrote", onnx_path, "| max diff vs torch", diff)
    return 0 if diff < 1e-2 else 1


if __name__ == "__main__":
    sys.exit(main())
