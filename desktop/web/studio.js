// Injected into the studio page by desktop/gate.py (desktop app only). Adjusts the shared studio UI
// for the local desktop app without touching the face-swap code: hides the cloud GPU-pool controls
// (the desktop app runs on this PC's own GPU only), and adds the OBS Studio panel: a fixed Browser
// Source link (desktop/obs.py) and the virtual camera switch.
(() => {
  // this is a local app: hide the hosted service's GPU-pool controls (Stop GPU now, grace note)
  const style = document.createElement("style");
  style.textContent = ".gpu-admin{display:none !important}";
  document.head.appendChild(style);

  const $ = (s) => document.querySelector(s);
  const size = () => (typeof state !== "undefined" && state?.settings?.resolution === "1080p" ? [1920, 1080] : [1280, 720]);

  function addObsPanel() {
    if ($("#dk-obs")) return true;
    const controls = $("#controls");
    if (!controls) return false;
    const box = document.createElement("section");
    box.id = "dk-obs";
    box.className = "group dk-obs";
    box.setAttribute("aria-labelledby", "dk-obs-h");
    box.innerHTML = `
      <div class="group-head">
        <h2 id="dk-obs-h">OBS Studio</h2>
        <span class="hint">Send the swapped video to OBS, Zoom or Meet. It runs on this PC's graphics card; nothing goes to the cloud.</span>
      </div>
      <div class="field">
        <span>Browser Source link (best quality, lowest delay)</span>
        <div class="dk-obs-row">
          <input type="text" id="dk-obs-url" readonly value="Starting…" aria-label="OBS Browser Source link">
          <button class="btn ghost" type="button" id="dk-obs-copy">Copy</button>
        </div>
      </div>
      <p class="hint" id="dk-obs-how">In OBS: <b>Sources</b> → <b>+</b> → <b>Browser</b> → paste the link →
        Width <b id="dk-obs-w">1280</b>, Height <b id="dk-obs-h2">720</b> → OK. The link stays the same every time
        you open Magic Pro. Keep the studio's camera running while OBS shows it.</p>
      <label class="switch"><input type="checkbox" id="dk-vcam"><span>Virtual camera (appears as “OBS Virtual Camera”)</span></label>
      <p class="hint" id="dk-vcam-note">For Zoom, Meet or OBS's Video Capture Device. Uses this PC's camera directly;
        install OBS Studio once so the virtual camera exists.</p>`;
    controls.insertBefore(box, controls.firstChild);

    const url = $("#dk-obs-url"), copy = $("#dk-obs-copy"), vcam = $("#dk-vcam"), note = $("#dk-vcam-note");
    fetch("/desktop/api/obs", { cache: "no-store" }).then((r) => r.json()).then((o) => {
      url.value = o.url || "Not available: another program uses the OBS ports (47860-47870).";
      copy.disabled = !o.url;
    }).catch(() => { url.value = "Not available right now."; copy.disabled = true; });
    copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(url.value); } catch { url.select(); document.execCommand("copy"); }
      copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1500);
    });
    url.addEventListener("focus", () => url.select());

    // the virtual camera needs the PC's own camera in the studio (not the page's webcam)
    vcam.addEventListener("change", async () => {
      vcam.disabled = true;
      try {
        if (vcam.checked) {
          if (state?.settings?.input_source !== "server") {
            await setSetting("input_source", "server");
            applySettings(state.settings);
            switchSource();
          }
          await setSetting("virtual_cam", true);
          applySettings(state.settings);
          if (!isRunning(state)) note.textContent = "Now press Start camera: Magic Pro then appears as “OBS Virtual Camera”.";
        } else {
          await setSetting("virtual_cam", false);
          applySettings(state.settings);
        }
      } catch (e) { showError(e.message); }
      finally { vcam.disabled = false; }
    });

    // live state: the switch and the camera device the studio reports
    setInterval(async () => {
      const [w, h] = size();
      $("#dk-obs-w").textContent = w; $("#dk-obs-h2").textContent = h;
      if (typeof state === "undefined" || !state?.settings) return;
      vcam.checked = state.settings.input_source === "server" && !!state.settings.virtual_cam;
      if (!vcam.checked) return;
      try {
        const s = await (await fetch("/api/stats", { cache: "no-store" })).json();
        if (s.vcam && s.vcam !== "off") {
          note.textContent = s.vcam.startsWith("unavailable")
            ? `The virtual camera isn't available (${s.vcam.replace("unavailable: ", "")}). Install OBS Studio and open it once, then try again.`
            : `On: Magic Pro is the camera “${s.vcam}” in Zoom, Meet and OBS.`;
        } else if (!isRunning(state)) {
          note.textContent = "Press Start camera: Magic Pro then appears as “OBS Virtual Camera”.";
        }
      } catch { /* studio restarting */ }
    }, 2000);
    return true;
  }
  if (!addObsPanel()) {
    const mo = new MutationObserver(() => { if (addObsPanel()) mo.disconnect(); });
    mo.observe(document.body, { childList: true, subtree: true });
  }
})();
