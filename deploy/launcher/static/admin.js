(() => {
  const $ = (s, el = document) => el.querySelector(s);
  async function call(path, body) {
    const r = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const b = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(b.detail || r.statusText);
    return b;
  }
  const msg = (t, kind = "good") => { const m = $("#msg"); m.hidden = !t; m.textContent = t || ""; m.className = `notice ${kind}`; if (t) m.scrollIntoView({ block: "nearest" }); };
  const when = (t) => (t ? new Date(t * 1000).toLocaleString(undefined, { day: "numeric", month: "short", year: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");
  const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter((k) => k !== null && k !== undefined)); return e; };
  const td = (...kids) => el("td", {}, ...kids.map((k) => (k instanceof Node ? k : String(k ?? ""))));
  const btn = (label, cls, fn) => { const b = el("button", { type: "button", className: `btn ${cls}`, textContent: label }); b.addEventListener("click", () => fn().catch((e) => msg(e.message, "bad"))); return b; };
  let cph = 0;   // credits for 60 minutes (from Limits); 0 = hours
  const inr = (n) => `₹${Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

  // ---- overview ----
  async function loadOverview() {
    const o = await call("/api/admin/overview");
    $("#mode").hidden = !o.test_mode;
    $("#mode").textContent = "Payments are in TEST mode: revenue below is test money.";
    const kpi = (label, value, sub) => el("div", { className: "kpi" }, el("span", { className: "muted small", textContent: label }), el("b", { textContent: value }), sub ? el("span", { className: "muted small", textContent: sub }) : null);
    $("#kpis").replaceChildren(
      kpi("Streaming now", o.online_users, "people"),
      kpi("GPUs running", o.gpus_running, `$${o.gpu_usd_per_hour}/h now`),
      kpi("GPU cost today", `$${o.gpu_usd_today}`, `this month $${o.gpu_usd_month}`),
      kpi("Hours sold today", o.hours_sold_today, `this month ${o.hours_sold_month}`),
      kpi("Hours used today", o.hours_used_today, `this month ${o.hours_used_month}`),
      kpi(o.test_mode ? "Revenue today (test)" : "Revenue today", inr(o.test_mode ? o.revenue_test_today : o.revenue_live_today),
        `this month ${inr(o.test_mode ? o.revenue_test_month : o.revenue_live_month)}`),
    );
    $("#ov-note").textContent = [o.pay_problem && `Payments: ${o.pay_problem}`, o.pool_note && `GPUs: ${o.pool_note}`,
      "Days are India time. GPU cost counts while this website is in contact with the GPUs."].filter(Boolean).join(" · ");
  }

  // ---- users ----
  async function loadUsers() {
    const { users } = await call(`/api/admin/users?search=${encodeURIComponent($("#q").value)}`);
    $("#user-rows").replaceChildren(...users.map((u) => {
      const who = el("div", {}, el("b", { textContent: u.name }), el("br"), el("span", { className: "muted small", textContent: u.email }));
      const state = [u.blocked && "blocked", u.owner ? "owner" : u.admin && "admin"].filter(Boolean).join(", ") || "active";
      return el("tr", {}, td(who), td(u.balance), td(u.used), td(when(u.created)), td(when(u.last_seen)), td(state),
        td(btn("Open the profile", "ghost", () => openProfile(u.sub))));
    }));
    if (!users.length) $("#user-rows").replaceChildren(el("tr", {}, el("td", { colSpan: 7, className: "muted", textContent: "No users match." })));
  }
  $("#user-search").addEventListener("submit", (e) => { e.preventDefault(); loadUsers().catch((err) => msg(err.message, "bad")); });

  async function openProfile(sub) {
    const p = await call(`/api/admin/user/${encodeURIComponent(sub)}`);
    const box = $("#profile");
    box.hidden = false;
    const kinds = { purchase: "Package", grant: "Added by admin", invite: "Invite code", trial: "Free trial" };
    const table = (heads, rows) => el("div", { className: "table-scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { textContent: h })))),
      el("tbody", {}, ...(rows.length ? rows : [el("tr", {}, el("td", { colSpan: heads.length, className: "muted", textContent: "Nothing yet." }))]))));

    const grant = el("form", { className: "form-row" });
    grant.innerHTML = '<label>Hours (minus takes away)<input name="hours" type="number" step="0.25" min="-1000" max="1000" value="1" required></label><label>Note for the audit log<input name="note" required maxlength="200"></label><button class="btn primary" type="submit">Change the balance</button>';
    grant.addEventListener("submit", async (e) => {
      e.preventDefault();
      try { await call("/api/admin/grant", { sub, hours: parseFloat(grant.hours.value), note: grant.note.value }); msg(`Balance of ${p.email} changed.`); openProfile(sub); loadUsers(); }
      catch (err) { msg(err.message, "bad"); }
    });

    const ov = p.overrides || {};
    const lim = el("form", { className: "form-row" });
    lim.innerHTML = `<label>Longest session (h)<input name="max_session_hours" type="number" step="0.25" min="0.25" max="24" placeholder="global"></label>
      <label>Hours per day (0 = none)<input name="daily_hours" type="number" step="0.5" min="0" placeholder="global"></label>
      <label>One session at a time<select name="single_session"><option value="">global</option><option value="true">yes</option><option value="false">no</option></select></label>
      <button class="btn" type="submit">Save this user's limits</button>`;
    lim.max_session_hours.value = ov.max_session_hours ?? ""; lim.daily_hours.value = ov.daily_hours ?? "";
    lim.single_session.value = ov.single_session === undefined ? "" : String(ov.single_session);
    lim.addEventListener("submit", async (e) => {
      e.preventDefault();
      const limits = { max_session_hours: lim.max_session_hours.value || null, daily_hours: lim.daily_hours.value === "" ? null : lim.daily_hours.value,
        single_session: lim.single_session.value === "" ? null : lim.single_session.value === "true" };
      try { await call("/api/admin/user", { sub, limits }); msg(`Limits of ${p.email} saved.`); openProfile(sub); } catch (err) { msg(err.message, "bad"); }
    });

    const actions = el("div", { className: "actions" },
      p.owner ? null : btn(p.blocked ? "Unblock the user" : "Block the user", p.blocked ? "" : "danger", async () => {
        if (!p.blocked && !confirm(`Block ${p.email}? A live session ends within about 30 seconds.`)) return;
        await call("/api/admin/user", { sub, disabled: !p.blocked }); msg(`${p.email} ${p.blocked ? "unblocked" : "blocked"}.`); openProfile(sub); loadUsers();
      }),
      p.owner ? null : btn(p.admin ? "Remove admin role" : "Make admin", "ghost", async () => {
        if (!confirm(p.admin ? `Remove ${p.email}'s admin role?` : `Give ${p.email} full admin access?`)) return;
        await call("/api/admin/user", { sub, admin: !p.admin }); msg(`${p.email} is ${p.admin ? "no longer" : "now"} an admin.`); openProfile(sub); loadUsers();
      }),
      p.owner ? null : btn("Delete all data", "danger", async () => {
        if (!confirm(`Delete ${p.email}'s account, balance and history? Payment records stay, without the e-mail. This can't be undone.`)) return;
        await call("/api/admin/user", { sub, delete: true }); msg(`Deleted ${p.email}.`); box.hidden = true; loadUsers();
      }),
    );

    box.replaceChildren(...[
      el("h3", { textContent: `${p.name} · ${p.email}` }),
      el("p", { className: "muted small", textContent: `Joined ${when(p.created)} · last seen ${when(p.last_seen)} · ${p.blocked ? "BLOCKED · " : ""}${p.owner ? "owner" : p.admin ? "admin" : "user"}` }),
      el("div", { className: "kpis" },
        ...[["Balance", p.balance], ["Used in total", p.used], ["Used today", p.day_used],
          ["Session limit", `${p.limits.max_session_hours} h`], ["Daily limit", p.limits.daily_hours ? `${p.limits.daily_hours} h` : "none"]]
          .map(([k, v]) => el("div", { className: "kpi" }, el("span", { className: "muted small", textContent: k }), el("b", { textContent: v })))),
      p.expiring.length ? el("p", { className: "small muted", textContent: "Expiring: " + p.expiring.map((x) => `${x.hours} h on ${when(x.expires)}`).join(", ") }) : null,
      el("h4", { textContent: "Give or take hours" }), grant,
      el("h4", { textContent: "This user's limits" }), lim,
      actions,
      el("h4", { textContent: "Hours added and removed" }),
      table(["When", "What", "Hours", "Note"], p.ledger.map((l) => el("tr", {}, td(when(l.t)), td(kinds[l.kind] || l.kind), td((l.seconds > 0 ? "+" : "") + (l.seconds / 3600).toFixed(2)), td(l.note || "")))),
      el("h4", { textContent: "Payments" }),
      table(["When", "Package", "Amount", "State"], p.orders.map((o) => el("tr", {}, td(when(o.t)), td(o.pack_label), td(inr(o.amount / 100)), td(o.status + (o.live ? "" : " (test)"))))),
      el("h4", { textContent: "Sessions" }),
      table(["Started", "Streamed", "GPU", ""], p.sessions.map((s) => el("tr", {}, td(when(s.started)), td(s.used), td(s.node || ""), td(s.live ? "live now" : "")))),
      el("h4", { textContent: "Admin actions on this user" }),
      table(["When", "Admin", "Action", "Details"], p.audit.map((a) => el("tr", {}, td(when(a.t)), td(a.admin), td(a.action), td(a.detail)))),
    ].filter(Boolean));
    box.scrollIntoView({ block: "start" });
  }

  // ---- packages ----
  let packages = [];
  async function loadPackages() {
    packages = (await call("/api/admin/packages")).packages;
    $("#pkg-rows").replaceChildren(...packages.map((p, i) => pkgRow(p, i)));
  }
  function pkgRow(p, i) {
    const inp = (name, attrs) => Object.assign(el("input", { name, ...attrs }), { value: p[name] ?? "" });
    const name = inp("name", { maxLength: 40, "aria-label": "Name" });
    const hours = inp("hours", { type: "number", step: "0.25", min: "0.25", "aria-label": "Hours" });
    const cr = el("input", { type: "number", step: "1", min: "1", "aria-label": "Credits", value: cph ? Math.round(Number(p.hours || 0) * cph) : "", disabled: !cph, title: cph ? "" : "Set credits for 60 minutes under Limits" });
    hours.addEventListener("input", () => { if (cph) cr.value = Math.round(Number(hours.value || 0) * cph); });
    cr.addEventListener("input", () => { if (cph) hours.value = +(Number(cr.value || 0) / cph).toFixed(4); });
    const price = inp("price_inr", { type: "number", step: "1", min: "1", "aria-label": "Price in rupees" });
    const valid = inp("validity_days", { type: "number", step: "1", min: "1", placeholder: "no expiry", "aria-label": "Use within days" });
    const popular = el("input", { type: "checkbox", checked: !!p.popular, "aria-label": "Popular badge" });
    const adminOnly = el("input", { type: "checkbox", checked: !!p.admin_only, "aria-label": "Admins only", title: "Only admins see and can buy it (for test purchases)" });
    const enabled = el("input", { type: "checkbox", checked: p.enabled !== false, "aria-label": "On sale" });
    const move = (d) => btn(d < 0 ? "↑" : "↓", "ghost", async () => {
      const ids = packages.map((x) => x.id); const j = i + d;
      if (!p.id || j < 0 || j >= ids.length) return;
      [ids[i], ids[j]] = [ids[j], ids[i]];
      await call("/api/admin/packages/order", { ids }); loadPackages();
    });
    const up = move(-1); up.setAttribute("aria-label", "Move up"); const down = move(1); down.setAttribute("aria-label", "Move down");
    const save = btn(p.id ? "Save" : "Create", "primary", async () => {
      await call("/api/admin/packages", { ...(p.id ? { id: p.id } : {}), name: name.value, hours: hours.value, price_inr: price.value,
        validity_days: valid.value || null, popular: popular.checked, admin_only: adminOnly.checked, enabled: enabled.checked });
      msg(`Package "${name.value}" saved.`); loadPackages();
    });
    return el("tr", {}, td(el("div", { className: "move" }, up, down)), td(name), td(hours), td(cr), td(price), td(valid), td(popular), td(adminOnly), td(enabled), td(save));
  }
  $("#pkg-add").addEventListener("click", () => {
    const p = { name: "", hours: 1, price_inr: "", enabled: false };
    packages.push(p);
    $("#pkg-rows").append(pkgRow(p, packages.length - 1));
  });

  // ---- limits ----
  async function loadLimits() {
    const { limits } = await call("/api/admin/limits");
    $("#grace-min").textContent = limits.idle_grace_minutes;
    cph = Number(limits.credits_per_hour) || 0;
    const f = $("#limits-form");
    for (const [k, v] of Object.entries(limits)) {
      const input = f.elements[k];
      if (!input) continue;
      if (input.type === "checkbox") input.checked = !!v; else input.value = v;
    }
  }
  $("#limits-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, body = {};
    for (const input of f.querySelectorAll("input")) body[input.name] = input.type === "checkbox" ? input.checked : input.value;
    try { await call("/api/admin/limits", body); msg("Limits saved. GPUs pick up the new idle time at their next check-in."); loadLimits(); }
    catch (err) { msg(err.message, "bad"); }
  });

  // ---- studio links ----
  const linkMode = () => $("#lk-mode").value;
  function showLinkFields() {
    const m = linkMode(), kind = m === "window" ? "window" : "duration";
    document.querySelectorAll("#link-form [data-for]").forEach((l) => {
      l.hidden = !(l.dataset.for === kind || (l.dataset.for === "custom" && m === "custom"));
    });
  }
  $("#lk-mode").addEventListener("change", showLinkFields);
  async function loadLinks() {
    const { passes } = await call("/api/admin/passes");
    const states = { unused: "not opened yet", upcoming: "waiting for its start", active: "running", grace: "in grace time", expired: "finished", revoked: "withdrawn" };
    $("#link-rows").replaceChildren(...passes.map((x) => {
      const copy = btn("Copy", "ghost", async () => { await navigator.clipboard.writeText(x.link); msg("Link copied."); });
      const time = x.mode === "window" ? `${x.start_ist} – ${x.end_ist}` : `${x.length} from first use` + (x.used ? ` (ends ${x.end_ist})` : ` · open by ${x.open_by_ist}`);
      const live = ["unused", "upcoming", "active", "grace"].includes(x.state);
      return el("tr", {}, td(el("a", { href: x.link, textContent: x.id, target: "_blank", rel: "noopener" })), td(x.label), td(time),
        td(`${x.grace_min} min`), td(x.price_inr ? `${inr(x.price_inr)} · ${x.paid ? "paid" : "not paid yet"}` : "free"), td(states[x.state] || x.state),
        td(el("div", { className: "row-actions" }, copy, live ? btn("Withdraw", "danger", async () => {
          if (!confirm("Withdraw this link? Anyone streaming on it is stopped within about 30 seconds.")) return;
          await call("/api/admin/pass/revoke", { id: x.id }); msg("Link withdrawn."); loadLinks();
        }) : null)));
    }));
    if (!passes.length) $("#link-rows").replaceChildren(el("tr", {}, el("td", { colSpan: 7, className: "muted", textContent: "No studio links yet." })));
  }
  $("#link-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const m = linkMode();
    const body = { label: $("#lk-label").value, grace_minutes: Number($("#lk-grace").value || 0), price_inr: Number($("#lk-price").value || 0) };
    if (m === "window") {
      const from = new Date($("#lk-from").value).getTime(), to = new Date($("#lk-to").value).getTime();
      if (!from || !to) { msg("Pick both the start and the end time.", "bad"); return; }
      Object.assign(body, { mode: "window", start: from / 1000, end: to / 1000 });
    } else {
      Object.assign(body, { mode: "duration", minutes: m === "custom" ? Number($("#lk-minutes").value) : Number(m), open_within_hours: Number($("#lk-within").value || 7) * 24 });
    }
    try {
      const x = await call("/api/admin/pass", body);
      const n = $("#lk-new"); n.hidden = false; n.textContent = `New studio link: ${x.link}`;
      try { await navigator.clipboard.writeText(x.link); n.textContent += " (copied)"; } catch { /* clipboard not allowed */ }
      loadLinks(); loadAudit();
    } catch (err) { msg(err.message, "bad"); }
  });
  showLinkFields();

  // ---- invites and payments ----
  async function loadInvites() {
    const d = await call("/api/admin/invites");
    $("#invite-rows").replaceChildren(...d.invites.map((i) => el("tr", {},
      td(el("a", { href: i.link, textContent: i.code })), td(i.hours), td(`${i.uses} / ${i.max_uses}`), td(when(i.expires)),
      td(i.revoked ? "withdrawn" : i.active ? "active" : "closed"),
      td(i.active ? btn("Withdraw", "danger", async () => { await call("/api/admin/invite/revoke", { code: i.code }); loadInvites(); }) : ""))));
    $("#order-rows").replaceChildren(...d.orders.map((o) => el("tr", {},
      td(when(o.t)), td(o.email), td(o.pack_label), td(inr(o.amount / 100)), td(o.status + (o.live ? "" : " (test)")))));
  }
  $("#invite").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await call("/api/admin/invite", { hours: parseFloat($("#inv-hours").value), valid_hours: parseFloat($("#inv-valid").value), max_uses: parseInt($("#inv-uses").value, 10) });
      const n = $("#inv-new"); n.hidden = false; n.textContent = `New code ${r.code}: ${r.link}`; loadInvites();
    } catch (err) { msg(err.message, "bad"); }
  });

  // ---- GPUs and audit ----
  const dur = (sec) => (sec ? `${Math.floor(sec / 3600)} h ${String(Math.floor((sec % 3600) / 60)).padStart(2, "0")} min` : "");
  async function gpuOff(body, label) {
    if (!confirm(`${label}?`)) return;
    try {
      const r = await call("/api/admin/gpu/off", body);
      msg(`Turned off: ${r.stopped.join(", ") || "none"}.`);
    } catch (e) {
      if (!/streaming/.test(e.message)) throw e;
      if (!confirm(`${e.message} Turn off anyway?`)) return;
      const r = await call("/api/admin/gpu/off", { ...body, confirm: true });
      msg(`Turned off: ${r.stopped.join(", ") || "none"}. ${r.users_cut_off} streaming user(s) were cut off and are no longer charged.`);
    }
    loadPool(); loadAudit();
  }
  async function loadPool() {
    try {
      const s = await call("/api/pool");
      $("#pool-note").textContent = `GPU cost right now: $${s.billing_per_hour}/h · at most ${s.limits.max_nodes} GPUs` + (s.note ? ` · ${s.note}` : "");
      $("#maint").checked = !!s.paused;
      $("#nodes").replaceChildren(...s.nodes.map((n) => {
        const on = ["running", "starting"].includes(n.status);
        const action = n.status === "stopping" ? "" : on
          ? btn("Turn off now", "danger", () => gpuOff({ id: n.id }, `Turn GPU ${n.id} off now`))
          : btn("Turn on now", "", async () => {
              await call("/api/admin/gpu/on", { id: n.id });
              msg(`Turning GPU ${n.id} on. It is ready in 1-2 minutes.`); loadPool(); loadAudit();
            });
        return el("tr", {}, td(`${n.id}${n.gpu ? " · " + n.gpu : ""}`), td(n.status + (n.dry_run ? " (test)" : "")), td(n.users),
          td(dur(n.uptime_s)), td(n.uptime_s ? `$${n.cost_usd}` : ""), td(n.price_per_hour), td(action));
      }));
      if (!s.nodes.length) $("#nodes").replaceChildren(el("tr", {}, el("td", { colSpan: 7, className: "muted", textContent: "No GPUs in the pool yet." })));
    } catch (e) { $("#pool-note").textContent = e.message; }
  }
  $("#off-all").addEventListener("click", () => gpuOff({ all: true }, "Turn every GPU off now").catch((e) => msg(e.message, "bad")));
  $("#maint").addEventListener("change", async (e) => {
    const on = e.target.checked;
    const ask = 'Pause the service? Start will show "Service is paused, try again later" and no GPU starts by itself. Running GPUs keep running until you turn them off.';
    if (on && !confirm(ask)) { e.target.checked = false; return; }
    try {
      await call("/api/admin/limits", { maintenance: on });
      msg(on ? "Service paused." : "Service open again."); loadPool(); loadAudit();
    } catch (err) { msg(err.message, "bad"); e.target.checked = !on; }
  });
  // ---- desktop keys ----
  async function loadDesktop() {
    const { keys, ready, mail_ready, offline_hours } = await call(`/api/admin/desktop/keys?search=${encodeURIComponent($("#dk-q").value)}`);
    if (!ready) $("#dk-note").textContent = "Desktop licences are not set up: add the DESKTOP_LICENSE_KEY secret (tools/desktop_keys.py) and redeploy.";
    else if (!mail_ready) $("#dk-note").textContent = "Sign-in e-mails are not set up, so customers can't activate: set SMTP_HOST, MAIL_FROM (and SMTP_USER, the smtp-password secret) and redeploy.";
    const act = (k, action, label, ask, cls = "ghost") => btn(label, cls, async () => {
      let days = 0;
      if (action === "extend") { days = Number(prompt("Add how many days? (minus takes days away)", "30")); if (!days) return; }
      else if (ask && !confirm(ask)) return;
      await call("/api/admin/desktop/key", { key: k.key, action, days });
      msg(`${k.key}: done.`); loadDesktop();
    });
    $("#dk-rows").replaceChildren(...keys.map((k) => el("tr", {},
      td(el("code", { textContent: k.key }), k.note ? el("div", { className: "muted small", textContent: k.note }) : null),
      td(k.plan), td(k.email || (k.email_lock ? `for ${k.email_lock}` : "–")),
      td(k.pc ? `${k.pc}${k.pc_gpu ? " · " + k.pc_gpu : ""}${k.app_version ? " · v" + k.app_version : ""}` : "–"),
      td(k.state + (k.moves ? ` · moved ${k.moves}×` : "")), td(k.expires ? `${when(k.expires)} (${k.days_left} d)` : `${k.days} d from activation`),
      td(when(k.last_seen)),
      td(el("div", { className: "form-row" },
        (!k.activated && k.state !== "revoked") ? act(k, "start", "Start now", `Start ${k.key}'s subscription today (${k.days} days from now)? It then counts down even before it's installed on a PC.`) : null,
        act(k, "extend", "Add days"),
        k.pc ? act(k, "move", "Move to new PC", `Free ${k.key} from ${k.pc}? The same e-mail address can then activate it on another PC.`) : null,
        k.state === "revoked"
          ? act(k, "unrevoke", "Activate")
          : act(k, "revoke", "Deactivate", `Deactivate ${k.key}? The PC using it locks within 30 minutes (at most ${offline_hours} h offline). You can activate it again later.`, "danger"),
        k.email ? act(k, "release", "Free from account", `Free ${k.key} from ${k.email} and its PC, so it can be given to someone else?`) : null,
        ((k.email_lock || k.email) && k.state !== "revoked") ? btn(k.mailed ? "E-mail again" : "Send by e-mail", "ghost", async () => {
          const to = k.email_lock || k.email;
          if (!confirm(`E-mail ${k.key} to ${to}, with the download link and how to activate it?`)) return;
          try {
            const r = await call("/api/admin/desktop/key/mail", { key: k.key });
            msg(`${k.key} e-mailed to ${r.sent_to}.`); loadDesktop();
          } catch (err) { msg(err.message, "bad"); }
        }) : null,
        k.mailed ? el("span", { className: "muted small", textContent: `e-mailed ${when(k.mailed)}` }) : null)))));
    if (!keys.length) $("#dk-rows").replaceChildren(el("tr", {}, el("td", { colSpan: 8, className: "muted", textContent: "No keys yet." })));
    const rel = await call("/api/admin/desktop/release");
    $("#dk-release").textContent = ["stable", "beta"].map((c) => `${c}: ${rel[c] ? "v" + rel[c].version : "none"}`).join(" · ")
      + (rel.pubkey_set ? "" : " · DESKTOP_RELEASE_PUBKEY isn't set, so signatures aren't checked here (the app always checks them).");
  }
  $("#dk-search").addEventListener("submit", (e) => { e.preventDefault(); loadDesktop().catch((err) => msg(err.message, "bad")); });

  // ---- desktop subscription plans (sold on /desktop/subscribe and the activation page) ----
  const planRow = (p = { name: "", days: 30, price_usd: 300, popular: false, on_sale: false }) => {
    const input = (name, type, value, attrs = {}) => Object.assign(el("input", { name, type }), type === "checkbox" ? { checked: !!value } : { value }, attrs);
    const tr = el("tr", {},
      td(input("name", "text", p.name, { maxLength: 40, required: true })),
      td(input("days", "number", p.days, { min: 1, max: 3660, step: 1 })),
      td(input("price_usd", "number", p.price_usd, { min: 1, step: 1 })),
      td(input("popular", "checkbox", p.popular)),
      td(input("on_sale", "checkbox", p.on_sale)),
      td(btn("Remove", "ghost", async () => tr.remove())));
    tr.dataset.id = p.id || "";
    return tr;
  };

  // ---- installs: every PC that has the app, subscribed or not ----
  async function loadInstalls() {
    const r = await call("/api/admin/desktop/installs");
    $("#di-count").textContent = `· ${r.total} install${r.total === 1 ? "" : "s"} · ${r.subscribed} subscribed, ${r.not_subscribed} not`;
    const only = $("#di-only").checked;
    const rows = (only ? r.installs.filter((i) => !i.subscribed) : r.installs);
    $("#di-rows").replaceChildren(...rows.map((i) => {
      const sub = i.subscribed
        ? el("span", { textContent: `${i.state}${i.days_left != null ? " · " + i.days_left + " d" : ""}` })
        : el("b", { className: "bad", textContent: "not subscribed" });
      return el("tr", {},
        td(i.name || "PC", i.gpu ? el("div", { className: "muted small", textContent: i.gpu }) : null),
        td(i.app_version ? "v" + i.app_version : "", i.channel && i.channel !== "stable" ? " (" + i.channel + ")" : ""),
        td(sub), td(i.subscribed ? (i.email || i.key) : "–"),
        td(when(i.first_seen)), td(when(i.last_seen)));
    }));
    if (!rows.length) $("#di-rows").replaceChildren(el("tr", {}, el("td", { colSpan: 6, className: "muted", textContent: only ? "No not-subscribed installs." : "No installs reported yet. They appear here when the desktop app is opened." })));
  }
  $("#di-only").addEventListener("change", () => loadInstalls().catch((e) => msg(e.message, "bad")));

  async function loadPlans() {
    const { plans, pay_problem } = await call("/api/admin/desktop/plans");
    $("#dp-rows").replaceChildren(...plans.map((p) => planRow(p)));
    if (pay_problem) $("#dp-note").textContent += ` Payments: ${pay_problem}`;
  }
  $("#dp-add").addEventListener("click", () => $("#dp-rows").append(planRow()));
  $("#dp-save").addEventListener("click", async () => {
    const plans = [...$("#dp-rows").children].map((tr) => {
      const v = (n) => tr.querySelector(`[name="${n}"]`);
      return { id: tr.dataset.id || undefined, name: v("name").value, days: Number(v("days").value),
               price_usd: Number(v("price_usd").value), popular: v("popular").checked, on_sale: v("on_sale").checked };
    });
    try {
      const r = await call("/api/admin/desktop/plans", { plans });
      $("#dp-rows").replaceChildren(...r.plans.map((p) => planRow(p)));
      msg(`Saved ${r.plans.length} plan(s); ${r.plans.filter((p) => p.on_sale).length} on sale.`);
      loadAudit();
    } catch (e) { msg(e.message, "bad"); }
  });
  $("#dk-make").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    const f = Object.fromEntries(new FormData(form));
    try {
      const body = { ...f, count: Number(f.count), days: Number(f.days), start_now: form.start_now.checked, send: form.send.checked };
      const r = await call("/api/admin/desktop/keys", body);
      $("#dk-new").hidden = false;
      $("#dk-new").textContent = r.keys.join("\n");
      const sent = r.mailed && r.mailed.length ? ` E-mailed to ${r.mailed[0]} with the download link and activation steps.` : "";
      if (r.started) {
        const L = r.license;
        msg(`Key ${r.keys[0]} created and started for ${L.email_lock}: ${L.days}-day subscription, ${L.days_left} days left, ends ${when(L.expires)}.${sent || " Give the customer this key; it is already counting down."}`);
      } else {
        msg(`${r.keys.length} key(s) created.${sent || " Copy them from the box under the form."}`);
      }
      if (r.mail_error) msg(`Key created, but the e-mail wasn't sent: ${r.mail_error} Send it again from the list.`, "bad");
      loadDesktop();
    } catch (err) { msg(err.message, "bad"); }
  });
  $("#dk-rel").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await call("/api/admin/desktop/release", { manifest: JSON.parse(e.target.manifest.value) });
      msg(`Version ${r.version} is now the latest on ${r.channel}. Apps offer it within 6 hours or at their next start.`); loadDesktop();
    } catch (err) { msg(err.message, "bad"); }
  });

  async function loadAudit() {
    const { audit } = await call("/api/admin/audit");
    $("#audit-rows").replaceChildren(...audit.map((a) => el("tr", {}, td(when(a.t)), td(a.admin), td(a.action), td(a.target), td(a.detail))));
  }

  // ---- page-wise sections: the nav switches one box in at a time ----
  function setupTabs() {
    const nav = $(".admin-nav");
    if (!nav) return;
    const links = [...nav.querySelectorAll('a[href^="#"]')];
    const ids = links.map((a) => a.getAttribute("href").slice(1));
    const sections = ids.map((id) => document.getElementById(id)).filter(Boolean);
    const show = (id) => {
      if (!ids.includes(id)) id = ids[0];
      sections.forEach((s) => { s.hidden = s.id !== id; });
      links.forEach((a) => a.classList.toggle("active", a.getAttribute("href") === "#" + id));
      try { history.replaceState(null, "", "#" + id); } catch { /* ignore */ }
    };
    links.forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); show(a.getAttribute("href").slice(1)); }));
    show(location.hash.slice(1) || ids[0]);
  }
  setupTabs();

  const all = [loadOverview, loadUsers, loadPackages, loadLinks, loadInvites, loadPool, loadDesktop, loadInstalls, loadPlans, loadAudit];
  loadLimits().catch((e) => msg(e.message, "bad"))                   // the credits rate first: packages show credits
    .finally(() => Promise.all(all.map((f) => f().catch((e) => msg(e.message, "bad")))));
  setInterval(() => { loadOverview().catch(() => {}); loadPool(); }, 15000);
  document.addEventListener("click", (e) => { if (e.target.closest("button")) setTimeout(loadAudit, 400); });
})();
