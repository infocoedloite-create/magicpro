(() => {
  const $ = (s) => document.querySelector(s);
  const box = $(".pass-box"), btn = $("#start");
  if (!box || !btn) return;
  const pid = box.dataset.pass;
  const qs = new URLSearchParams(location.search);
  let waiting = false, timer = null, exclude = qs.get("exclude") || "";
  const show = (el, t) => { el.hidden = !t; el.textContent = t || ""; };

  async function tryStart() {
    if (!waiting) return;
    try {
      const r = await fetch(`/api/pass/${encodeURIComponent(pid)}/start`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ exclude }),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(b.detail || r.statusText);
      if (b.url) { $("#start-text").textContent = "Opening your studio…"; location.href = b.url; return; }
      $("#start-text").textContent = b.text || "Starting GPU…";
    } catch (e) { stop(); show($("#start-error"), e.message); return; }
    timer = setTimeout(tryStart, 3000);
  }
  function stop() { waiting = false; exclude = ""; clearTimeout(timer); $("#start-status").hidden = true; $("#cancel").hidden = true; btn.disabled = false; }
  btn.addEventListener("click", () => {
    waiting = true; show($("#start-error"), "");
    btn.disabled = true; $("#cancel").hidden = false; $("#start-status").hidden = false;
    $("#start-text").textContent = "Starting GPU…";
    tryStart();
  });
  $("#cancel").addEventListener("click", stop);
  if (qs.has("reconnect")) {
    history.replaceState(null, "", location.pathname);
    btn.click();
    $("#start-text").textContent = "Your GPU stopped answering. Moving you to another one…";
  }
})();
