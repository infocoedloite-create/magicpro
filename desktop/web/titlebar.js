// The custom window title bar, shown only inside the native WebView2 host (MagicPro.exe). It renders
// the app name + version, the "new version / Update" area, and the window buttons (minimise,
// minimise-to-tray, maximise/restore, close). The buttons send a string to the host, which does the
// real window action. In a normal browser (dev / fallback) this does nothing; the OS title bar is used.
(() => {
  const host = window.chrome && window.chrome.webview;
  if (!host) return;                                  // native window only
  const send = (a) => { try { host.postMessage(a); } catch { /* ignore */ } };

  const bar = document.createElement("div");
  bar.className = "dk-titlebar";
  bar.innerHTML =
    '<img class="dk-tb-icon" src="/desktop/static/icon.png" alt="" draggable="false">' +
    '<span class="dk-tb-name">Magic Pro</span>' +
    '<span class="dk-tb-ver" id="dk-tb-ver"></span>' +
    '<span class="dk-tb-update" id="dk-tb-update" hidden><span id="dk-tb-upmsg"></span>' +
      '<button class="dk-tb-btn-update" id="dk-tb-upbtn" type="button">Update</button></span>' +
    '<span class="dk-tb-spacer"></span>' +
    '<div class="dk-tb-win">' +
      '<button class="dk-tb-win-btn" id="dk-tb-tray" title="Minimise to the tray (keep running in the background)" aria-label="Minimise to tray">' +
        '<svg viewBox="0 0 12 12"><path d="M2 8.5h8M3.5 4.5 6 7l2.5-2.5" fill="none" stroke="currentColor" stroke-width="1.1"/></svg></button>' +
      '<button class="dk-tb-win-btn" id="dk-tb-min" title="Minimise" aria-label="Minimise"><svg viewBox="0 0 12 12"><path d="M2 6h8" stroke="currentColor" stroke-width="1.1"/></svg></button>' +
      '<button class="dk-tb-win-btn" id="dk-tb-max" title="Maximise" aria-label="Maximise"><svg viewBox="0 0 12 12"><rect x="2.5" y="2.5" width="7" height="7" fill="none" stroke="currentColor" stroke-width="1.1"/></svg></button>' +
      '<button class="dk-tb-win-btn dk-tb-close" id="dk-tb-close" title="Close" aria-label="Close"><svg viewBox="0 0 12 12"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" stroke-width="1.1"/></svg></button>' +
    '</div>';
  document.body.prepend(bar);
  document.body.classList.add("dk-has-titlebar");

  // drag the window from the bar; double-click toggles maximise; buttons don't drag
  bar.addEventListener("mousedown", (e) => { if (!e.target.closest("button")) send("drag"); });
  bar.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) send("maximize"); });
  const on = (id, a) => document.getElementById(id).addEventListener("click", () => send(a));
  on("dk-tb-tray", "tray"); on("dk-tb-min", "minimize"); on("dk-tb-max", "maximize"); on("dk-tb-close", "close");

  const maxGlyph = (maximized) => {
    document.getElementById("dk-tb-max").innerHTML = maximized
      ? '<svg viewBox="0 0 12 12"><rect x="2.5" y="3.5" width="6" height="6" fill="none" stroke="currentColor" stroke-width="1.1"/><path d="M4.5 3.5V2h6v6H9" fill="none" stroke="currentColor" stroke-width="1.1"/></svg>'
      : '<svg viewBox="0 0 12 12"><rect x="2.5" y="2.5" width="7" height="7" fill="none" stroke="currentColor" stroke-width="1.1"/></svg>';
  };
  host.addEventListener("message", (e) => {
    if (e.data === "state:maximized") maxGlyph(true);
    else if (e.data === "state:normal") maxGlyph(false);
  });

  // version + update, from the app's own status
  const upd = document.getElementById("dk-tb-update");
  document.getElementById("dk-tb-upbtn").addEventListener("click", async () => {
    document.getElementById("dk-tb-upbtn").disabled = true;
    document.getElementById("dk-tb-upmsg").textContent = "Downloading the update…";
    try { await fetch("/desktop/api/update/install", { method: "POST", headers: { "Content-Type": "application/json", "X-Magic-Desktop": "1" }, body: "{}" }); }
    catch { /* ignore */ }
  });
  async function refresh() {
    try {
      const r = await fetch("/desktop/api/status", { cache: "no-store" });
      const s = await r.json();
      const gpu = s.setup && s.setup.gpu && s.setup.gpu.name;
      document.getElementById("dk-tb-ver").textContent = "v" + s.version + (gpu ? " · " + gpu : "");
      const u = s.update || {};
      if (["available", "downloading", "installing"].includes(u.state)) {
        upd.hidden = false;
        document.getElementById("dk-tb-upmsg").textContent =
          u.state === "available" ? `New version ${u.latest} is available` :
          u.state === "downloading" ? `Downloading ${Math.round((u.progress || 0) * 100)}%…` : "Installing…";
        document.getElementById("dk-tb-upbtn").hidden = u.state !== "available";
      } else { upd.hidden = true; }
    } catch { /* app restarting */ }
  }
  refresh();
  setInterval(refresh, 30000);
})();
