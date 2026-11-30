"""Regenerate the icon assets from desktop/build/logo.png (the app logo):

    py -3.12 desktop/build/make_icon.py [out.ico]

Writes the multi-size Windows .ico (MagicPro.exe, installer, shortcuts, uninstall) and the PNG
favicons for the app window and the website. Needs Pillow (pip install pillow). To change the logo,
replace logo.png and run this again.
"""
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
LOGO = HERE / "logo.png"
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def main():
    if not LOGO.exists():
        sys.exit(f"{LOGO} is missing (the source logo).")
    img = Image.open(LOGO).convert("RGBA")
    w, h = img.size
    side = min(w, h)
    img = img.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side)).resize((1024, 1024), Image.LANCZOS)
    ico = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "magicpro.ico"
    img.save(ico, sizes=SIZES)
    (HERE / "magicpro.ico").write_bytes(ico.read_bytes()) if ico != HERE / "magicpro.ico" else None
    (ROOT / "desktop" / "web" / "magicpro.ico").write_bytes((HERE / "magicpro.ico").read_bytes())
    for rel in (("desktop", "web", "icon.png"), ("deploy", "launcher", "static", "icon.png")):
        img.resize((256, 256), Image.LANCZOS).save(ROOT.joinpath(*rel))
    print(f"wrote {ico} and the png favicons")
    return 0


if __name__ == "__main__":
    sys.exit(main())
