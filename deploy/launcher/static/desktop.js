// Magic Pro Desktop pages (templates/desktop_activate.html): activate this PC, buy or renew a subscription.
(() => {
  const root = document.getElementById("desk");
  if (!root) return;
  const link = root.dataset.link, mode = root.dataset.mode;
  const $ = (s) => document.querySelector(s);
  const show = (el, t, kind = "") => { if (!el) return; el.hidden = !t; el.textContent = t || ""; el.className = `notice ${kind}`; };
  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const b = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(b.detail || r.statusText);
    return b;
  }

  // ---- activate this PC (the page the app opened) ----
  const go = $("#go"), deny = $("#deny");
  async function approve(key) {
    const r = await post("/api/desktop/approve", { link_id: link, key });
    show($("#msg"), r.message, "good");
    if (go) go.hidden = true;
    if (deny) deny.hidden = true;
    return r;
  }
  go?.addEventListener("click", async () => {
    const own = document.querySelector('input[name="own"]:checked');
    const key = (own && own.value) || $("#key")?.value || "";
    if (go.dataset.needsKey && !key.trim()) {
      show($("#msg"), "Choose a plan below, or open \"I have a subscription key\" and enter your key.", "bad");
      return;
    }
    go.disabled = true;
    try { await approve(key); } catch (e) { show($("#msg"), e.message, "bad"); go.disabled = false; }
  });
  deny?.addEventListener("click", async () => {
    await post("/api/desktop/deny", { link_id: link }).catch(() => {});
    show($("#msg"), "Cancelled. Nothing was activated.", "good");
    go.hidden = deny.hidden = true;
  });

  // ---- free trial (new users): make the key, then activate this PC if the app sent us ----
  const trialBtn = $("#b-trial");
  if (trialBtn) trialBtn.addEventListener("click", async () => {
    trialBtn.disabled = true;
    show($("#trial-msg"), "");
    try {
      const r = await post("/api/desktop/trial", {});
      if (mode === "activate" && link) {
        show($("#trial-msg"), `Free trial ready (${r.key}). Activating this PC…`, "good");
        await approve(r.key);
      } else {
        show($("#trial-msg"), `Your free trial is ready: ${r.key}. Open Magic Pro on your PC and press Sign in with Google.`, "good");
      }
      $("#trial").querySelector("#b-trial").hidden = true;
    } catch (e) { show($("#trial-msg"), e.message, "bad"); trialBtn.disabled = false; }
  });

  // ---- renew: pick a key, then a plan ----
  let renewKey = "";
  document.querySelectorAll(".renew").forEach((b) => b.addEventListener("click", () => {
    renewKey = b.dataset.key;
    show($("#renewing"), `Renewing ${renewKey}. Choose a plan: its days are added to this key.`);
    $("#buy").scrollIntoView({ behavior: "smooth", block: "start" });
  }));

  // ---- buy with Razorpay Checkout (the same gateway as the rest of the site) ----
  document.querySelectorAll(".buy").forEach((b) => b.addEventListener("click", async () => {
    const msg = $("#pay-msg");
    show(msg, "");
    if (!window.Razorpay) { show(msg, "The payment window didn't load. Check your connection and try again.", "bad"); return; }
    b.disabled = true;
    try {
      const o = await post("/api/desktop/order", { plan: b.dataset.plan, renew_key: renewKey, link_id: link });
      const rzp = new window.Razorpay({
        key: o.key, order_id: o.order_id, amount: o.amount, currency: o.currency, name: o.name, description: o.description,
        prefill: { email: o.email, name: o.user_name }, theme: { color: "#f2a93b" },
        handler: async (resp) => {
          try {
            const v = await post("/api/desktop/pay/verify", resp);
            if (v.renewed) {
              show(msg, `Payment received. ${v.key} now has ${v.license.days_left ?? v.license.days} days.`, "good");
              setTimeout(() => location.reload(), 2500);
            } else if (mode === "activate" && link) {
              show(msg, `Payment received. Your key is ${v.key}. Activating this PC…`, "good");
              try { await approve(v.key); } catch (e) { show($("#msg"), e.message, "bad"); }
            } else {
              show(msg, `Payment received. Your key is ${v.key}. Open Magic Pro on your PC and press Sign in with Google.`, "good");
            }
          } catch (e) { show(msg, e.message, "bad"); }
        },
        modal: { ondismiss: () => { b.disabled = false; } },
      });
      rzp.on("payment.failed", (r) => show(msg, `The payment didn't go through: ${(r.error && r.error.description) || "try again"}.`, "bad"));
      rzp.open();
    } catch (e) { show(msg, e.message, "bad"); }
    finally { b.disabled = false; }
  }));
})();
