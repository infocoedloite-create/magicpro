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
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ exclude, accept: !!$("#accept")?.checked }),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(b.detail || r.statusText);
      if (b.url) { $("#start-text").textContent = "Opening your studio…"; location.href = b.url; return; }
      $("#start-text").textContent = b.text || "Starting your studio…";
    } catch (e) { stop(); show($("#start-error"), e.message); return; }
    timer = setTimeout(tryStart, 3000);
  }
  function stop() { waiting = false; exclude = ""; clearTimeout(timer); $("#start-status").hidden = true; $("#cancel").hidden = true; btn.disabled = false; }
  btn.addEventListener("click", () => {
    waiting = true; show($("#start-error"), "");
    btn.disabled = true; $("#cancel").hidden = false; $("#start-status").hidden = false;
    $("#start-text").textContent = "Starting your studio…";
    tryStart();
  });
  $("#cancel").addEventListener("click", stop);

  // ---- a paid link: pay once with Razorpay, then Start ----
  const pay = $("#pay");
  if (pay) pay.addEventListener("click", async () => {
    const msg = $("#pay-msg");
    show(msg, "");
    if (!window.Razorpay) { show(msg, "The payment window didn't load. Check your connection and try again."); return; }
    pay.disabled = true;
    const post = async (path, body) => {
      const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(b.detail || r.statusText);
      return b;
    };
    try {
      if (!$("#accept")?.checked) { show(msg, "Tick the box to accept the terms first."); pay.disabled = false; return; }
      const o = await post(`/api/pass/${encodeURIComponent(pid)}/order`, { accept: true });
      const rzp = new window.Razorpay({
        key: o.key, order_id: o.order_id, amount: o.amount, currency: o.currency, name: o.name, description: o.description,
        theme: { color: "#f2a93b" },
        handler: async (resp) => {
          try { await post(`/api/pass/${encodeURIComponent(pid)}/verify`, resp); location.reload(); }
          catch (e) { show(msg, e.message); }
        },
        modal: { ondismiss: () => { pay.disabled = false; } },
      });
      rzp.on("payment.failed", (r) => show(msg, `The payment didn't go through: ${r.error && r.error.description || "try again"}.`));
      rzp.open();
    } catch (e) { show(msg, e.message); pay.disabled = false; }
  });
  // ---- OBS Studio link (only in the browser this link belongs to) ----
  if ($("#obs-url")) {
    fetch(`/api/pass/${encodeURIComponent(pid)}/obs`).then((r) => r.json()).then((r) => { if (r.url) $("#obs-url").value = r.url; }).catch(() => {});
    $("#obs-copy").addEventListener("click", async () => {
      $("#obs-url").select();
      try { await navigator.clipboard.writeText($("#obs-url").value); $("#obs-copy").textContent = "Copied"; } catch { document.execCommand("copy"); }
      setTimeout(() => { $("#obs-copy").textContent = "Copy the link"; }, 1500);
    });
  }
  if (qs.has("reconnect")) {
    history.replaceState(null, "", location.pathname);
    btn.click();
    $("#start-text").textContent = "The connection dropped. Reconnecting you…";
  }
})();
