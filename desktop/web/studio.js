// Injected into the studio page by desktop/gate.py (desktop app only). Adjusts the shared studio UI
// for the local desktop app without touching the face-swap code: hides the cloud GPU-pool controls,
// and shows how to send the output to OBS / Zoom as a virtual camera. The studio itself is unchanged.
(() => {
  // this is a local app — hide the hosted service's GPU-pool controls (Stop GPU now, grace note)
  const style = document.createElement("style");
  style.textContent = ".gpu-admin{display:none !important}";
  document.head.appendChild(style);

  // one clear note on how to appear as a camera in OBS / Zoom / Meet
  function addObsHint() {
    if (document.getElementById("dk-obs-hint")) return true;
    const controls = document.getElementById("controls");
    if (!controls) return false;
    const box = document.createElement("div");
    box.id = "dk-obs-hint";
    box.className = "dk-obs-hint";
    box.innerHTML = "<b>Use in OBS, Zoom or Meet:</b> under <b>Webcam input</b> below, pick your camera "
      + "(not “This browser’s webcam”), then turn on <b>Send to virtual camera</b>. Magic Pro then shows up as "
      + "<b>OBS Virtual Camera</b> in those apps. Install OBS Studio once so the virtual camera exists.";
    controls.insertBefore(box, controls.firstChild);
    return true;
  }
  if (!addObsHint()) {
    const obs = new MutationObserver(() => { if (addObsHint()) obs.disconnect(); });
    obs.observe(document.body, { childList: true, subtree: true });
  }
})();
