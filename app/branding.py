"""Public names for what the studio runs on.

Customers see product names ("Standard", "HD", "Face clarity") and neutral ids; the real model
files and engines stay inside the server. The browser sends the neutral ids back, and
`internal_patch` maps them to the real ones before the engine sees them. Stats drop the runtime
and encoder details. Static script and style files are served without developer comments.

Swap names follow quality, not technology. Unknown model files get "Custom N" / "Face enhance N".
"""
import re

# internal id -> (public id, name, detail)
_SWAP = {
    "inswapper_128_fp16": ("standard", "Standard", "quick and light"),
    "inswapper_128": ("standard-plus", "Standard Plus", "full precision"),
    "inswapper_512_live": ("hd-live", "HD Live", "sharper, still fast"),
    "inswapper_512": ("hd", "HD", "sharpest detail"),
    "inswapper_studio": ("studio", "Studio", "sharpest, with skin tone match"),
}
_ENH = {
    "gfpgan_1.4": ("clarity", "Face clarity", "sharper skin and eyes"),
    "gpen_bfr_512": ("clarity-hd", "Face clarity HD", "more fine detail"),
}
_HIDDEN_STATS = ("swap_provider", "encoder", "batch", "workers", "pid")


def _table(items, known, prefix, label):
    """-> (public list, {public id: internal id}, {internal id: public id})"""
    pub, to_int, to_pub, n = [], {}, {}, 0
    for m in items:
        iid = m["id"]
        if iid in known:
            pid, name, detail = known[iid]
        else:
            n += 1
            pid, name, detail = f"{prefix}-{n}", f"{label} {n}", ""
        to_int[pid], to_pub[iid] = iid, pid
        pub.append({"id": pid, "name": name, **({"detail": detail} if detail else {})})
    return pub, to_int, to_pub


def swappers(items):
    return _table(items, _SWAP, "custom", "Custom")


def enhancers(items):
    return _table(items, _ENH, "enhance", "Face enhance")


def public_settings(settings, swap_items, enh_items):
    s = dict(settings)
    _, _, sw = swappers(swap_items)
    _, _, en = enhancers(enh_items)
    if s.get("swapper"):
        s["swapper"] = sw.get(s["swapper"], s["swapper"])
    if s.get("enhancer"):
        s["enhancer"] = en.get(s["enhancer"], s["enhancer"])
    return s


def internal_patch(patch, swap_items, enh_items):
    """Neutral ids from the browser -> the real ones. A real id passes through (the owner's local use)."""
    p = dict(patch)
    _, sw, _ = swappers(swap_items)
    _, en, _ = enhancers(enh_items)
    if p.get("swapper"):
        p["swapper"] = sw.get(p["swapper"], p["swapper"])
    if p.get("enhancer"):
        p["enhancer"] = en.get(p["enhancer"], p["enhancer"])
    return p


_TECH_ERROR = re.compile(r"onnx|model|encoder|decoder|cuda|tensorrt|provider|setup\.ps1|\.py\b|nvenc|h\.?264|scrfd|"
                         r"inswapper|gfpgan|codeformer|gpen|embedding", re.I)
GENERIC_ERROR = "The studio hit a problem. Try again in a minute."


def public_stats(stats):
    """No runtime or encoder details; an error that names internals becomes a plain message
    (the full text stays in the server log)."""
    s = {k: v for k, v in stats.items() if k not in _HIDDEN_STATS}
    if s.get("error") and _TECH_ERROR.search(str(s["error"])):
        s["error"] = GENERIC_ERROR
    return s


_LINE_COMMENT = re.compile(r"^[ \t]*//[^\n]*\n", re.M)
_BLOCK_AT_LINE = re.compile(r"^[ \t]*/\*.*?\*/[ \t]*\n", re.M | re.S)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def strip_comments(text, kind):
    """Remove developer comments that sit on their own lines. Conservative on purpose: comments
    after code on the same line stay, so strings and regular expressions are never touched."""
    if kind == "html":
        return _HTML_COMMENT.sub("", text)
    out = _BLOCK_AT_LINE.sub("", text)
    return _LINE_COMMENT.sub("", out) if kind == "js" else out
