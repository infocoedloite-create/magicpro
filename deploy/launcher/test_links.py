"""Credits and studio links (no sign-in), fully offline (fake Google, fake Razorpay, simulated Vast).
Run: python deploy/launcher/test_links.py"""
import hashlib
import hmac
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastapi.testclient import TestClient  # noqa: E402

import webauth  # noqa: E402
from test_admin import build, clients, free_node  # noqa: E402
from test_web import SECRET, SITE, node_beat, usage  # noqa: E402


def mk(app):
    return TestClient(app, base_url=SITE)


def claims_of(r):
    assert r.status_code == 200 and "url" in r.json(), r.text
    return webauth.jwt_decode(r.json()["url"].split("t=", 1)[1], SECRET, aud="magicpro-gpu")


def test_credits_package_and_balance():
    app, db, pool, _ = build()
    owner, user = clients(app)
    assert owner.get("/api/admin/limits").json()["limits"]["credits_per_hour"] == 200
    # the package the user asked for: 200 credits (60 minutes) for ₹2,500, the only one on sale
    owner.post("/api/admin/packages", json={"name": "200 credits", "hours": 1, "price_inr": 2500, "enabled": True, "popular": True})
    for pid in ("h3", "h5", "h10"):
        owner.post("/api/admin/packages", json={"id": pid, "enabled": False})
    home = mk(app).get("/").text
    assert "Credit packs" in home and "200 credits · 60 minutes of streaming" in home and "₹2,500" in home
    assert "Credits from ₹2,500" in home and "Buy credits" in home and "3 hours" not in home
    packs = user.get("/api/me").json()["packs"]
    assert [(p["name"], p["credits"], p["price_inr"]) for p in packs] == [("200 credits", 200, 2500)]
    o = user.post("/api/pay/order", json={"pack": packs[0]["id"]}).json()
    assert o["amount"] == 250000
    sig = hmac.new(b"rsecret", f"{o['order_id']}|p1".encode(), hashlib.sha256).hexdigest()
    v = user.post("/api/pay/verify", json={"razorpay_order_id": o["order_id"], "razorpay_payment_id": "p1", "razorpay_signature": sig}).json()
    assert v["balance"] == "200 credits"
    me = user.get("/api/me").json()
    assert me["credits"] == 200 and me["balance_time"] == "1 h 00 min" and me["ledger"][0]["credits"] == 200
    assert "200 credits" in user.get("/app").text
    sid = claims_of(user.post("/api/start"))["sid"]
    usage(user, sid, "u1", 1800)                                        # 30 minutes streamed
    assert user.get("/api/me").json()["balance"] == "100 credits"
    assert "100 credits · 0 h 30 min" in [u["balance"] for u in owner.get("/api/admin/users").json()["users"] if u["sub"] == "u1"][0]
    owner.post("/api/admin/limits", json={"credits_per_hour": 0})       # back to hours
    assert user.get("/api/me").json()["balance"] == "0 h 30 min" and "Hour packs" in mk(app).get("/").text


def test_duration_link_one_browser_and_grace():
    app, db, pool, _ = build()
    owner, user = clients(app)
    assert user.post("/api/admin/pass", json={"mode": "duration", "hours": 2}).status_code == 403
    x = owner.post("/api/admin/pass", json={"mode": "duration", "hours": 2, "grace_minutes": 10, "label": "Demo for Ravi"}).json()
    assert x["link"] == f"{SITE}/s/{x['id']}" and x["state"] == "unused"
    a, b = mk(app), mk(app)                                             # two browsers, nobody signed in
    page = b.get(f"/s/{x['id']}")                                        # a chat app previewing the link...
    assert page.status_code == 200 and "Demo for Ravi" in page.text and "2 hours of studio time" in page.text
    t0 = time.time()
    c = claims_of(a.post(f"/api/pass/{x['id']}/start", json={"accept": True}))                 # ...doesn't use it up: browser A starts first
    assert c["sub"] == f"pass:{x['id']}" and c["name"] == "Demo for Ravi" and c["email"] == ""
    assert abs(c["exp"] - (t0 + 2 * 3600 + 600)) < 5                     # 2 h from first use + 10 min grace
    assert c["web_url"] == f"{SITE}/s/{x['id']}"
    r = b.post(f"/api/pass/{x['id']}/start", json={"accept": True})
    assert r.status_code == 403 and "another device" in r.json()["detail"]
    assert "already used on another device" in b.get(f"/s/{x['id']}").text
    free_node(pool)
    claims_of(a.post(f"/api/pass/{x['id']}/start", json={"accept": True}))                     # the same browser can start again
    # usage on a link charges nobody, and stops at the end + grace
    rep = usage(a, c["sid"], c["sub"], 600).json()
    assert rep["stop"] is False and rep["remaining"] > 2 * 3600
    store = db.b.data["passes"][x["id"]]
    store["end"] = time.time() - 60                                     # time is up, grace (10 min) still running
    rep = usage(a, c["sid"], c["sub"], 700).json()
    assert rep["stop"] is False and 500 < rep["remaining"] <= 540
    assert owner.get("/api/admin/passes").json()["passes"][0]["state"] == "grace"
    store["end"] = time.time() - 601                                    # grace over
    rep = usage(a, c["sid"], c["sub"], 800).json()
    assert rep == {"ok": True, "remaining": 0, "stop": True, "reason": "time_up"}
    r = a.post(f"/api/pass/{x['id']}/start", json={"accept": True})
    assert r.status_code == 410
    assert db.stats_days([__import__("store").day_key()])[0].get("pass_used_s") == 800


def test_window_link():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    now = time.time()
    x = owner.post("/api/admin/pass", json={"mode": "window", "start": now + 3600, "end": now + 3 * 3600, "grace_minutes": 5}).json()
    assert x["state"] == "upcoming"
    g = mk(app)
    page = g.get(f"/s/{x['id']}").text
    assert "opens at" in page and "plus 5 minutes of grace time" in page
    r = g.post(f"/api/pass/{x['id']}/start", json={"accept": True})
    assert r.status_code == 409 and "opens at" in r.json()["detail"]
    assert db.get_pass(x["id"])["device"] is None                       # trying early doesn't use the link
    db.b.data["passes"][x["id"]]["start"] = now - 60                    # 4 pm has come
    c = claims_of(g.post(f"/api/pass/{x['id']}/start", json={"accept": True}))
    assert abs(c["exp"] - (now + 3 * 3600 + 300)) < 5                    # ends at the window's end + 5 min grace
    assert mk(app).post(f"/api/pass/{x['id']}/start", json={"accept": True}).status_code == 403   # one-time: another browser can't
    bad = owner.post("/api/admin/pass", json={"mode": "window", "start": now + 100, "end": now + 50})
    assert bad.status_code == 400
    assert owner.post("/api/admin/pass", json={"mode": "window", "start": now - 7200, "end": now - 3600}).status_code == 400


def test_link_expiry_withdraw_maintenance_reconnect():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    x = owner.post("/api/admin/pass", json={"mode": "duration", "hours": 1, "open_within_hours": 1}).json()
    db.b.data["passes"][x["id"]]["open_by"] = time.time() - 1          # never opened in time
    assert mk(app).post(f"/api/pass/{x['id']}/start", json={"accept": True}).status_code == 410
    assert "expired" in mk(app).get(f"/s/{x['id']}").text
    y = owner.post("/api/admin/pass", json={"mode": "duration", "hours": 1}).json()
    g = mk(app)
    c = claims_of(g.post(f"/api/pass/{y['id']}/start", json={"accept": True}))
    usage(g, c["sid"], c["sub"], 30)
    r = owner.post("/api/admin/pass/revoke", json={"id": y["id"]}).json()
    assert r["ended"] == 1
    assert usage(g, c["sid"], c["sub"], 60).json()["reason"] == "ended"
    assert "withdrawn" in g.get(f"/s/{y['id']}").text and g.post(f"/api/pass/{y['id']}/start", json={"accept": True}).status_code == 403
    actions = [a["action"] for a in owner.get("/api/admin/audit").json()["audit"]]
    assert actions.count("create_link") == 2 and "revoke_link" in actions
    # a guest whose GPU died comes back to their link, not to the sign-in page
    z = owner.post("/api/admin/pass", json={"mode": "duration", "hours": 1}).json()
    g2 = mk(app)
    free_node(pool)
    claims_of(g2.post(f"/api/pass/{z['id']}/start", json={"accept": True}))
    assert g2.get("/?reconnect=1&exclude=7", follow_redirects=False).headers["location"] == f"/s/{z['id']}?reconnect=1&exclude=7"
    owner.post("/api/admin/limits", json={"maintenance": True})
    r = g2.post(f"/api/pass/{z['id']}/start", json={"accept": True})
    assert r.status_code == 503 and "paused" in r.json()["detail"]
    assert mk(app).get("/s/nope").status_code == 404


def test_link_waits_for_gpu():
    app, db, pool, vast = build()
    owner, _ = clients(app)
    x = owner.post("/api/admin/pass", json={"mode": "duration", "hours": 1}).json()
    owner.post("/api/admin/gpu/off", json={"id": "7"})
    pool.last_refresh = 0                                                # Vast reports it stopped (the page polls every 3 s)
    g = mk(app)
    r = g.post(f"/api/pass/{x['id']}/start", json={"accept": True}).json()
    assert r.get("wait") and ("state", "7", "running") in vast.calls      # a link starts a stopped GPU like Start does
    vast.boot(7)
    node_beat(mk(app), 7, "n1", "https://n7.trycloudflare.com")
    claims_of(g.post(f"/api/pass/{x['id']}/start", json={"accept": True}))



def test_refund_policy_pages():
    app, _, _, _ = build()
    c = mk(app)
    r = c.get("/refunds")
    assert r.status_code == 200 and "All purchases are final" in r.text and "Charged twice" in r.text
    assert "200 credits = 60 minutes" in r.text
    home = c.get("/").text
    assert 'href="/refunds"' in home and "Can I get a refund?" in home
    terms = c.get("/terms").text
    assert "All purchases are final" in terms and "refund rules" not in terms and "Credits and payment" in terms
    _, user = clients(app)
    assert "All purchases are final: no refunds or cancellations once paid." in user.get("/app").text


def test_demo_links_in_minutes():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    for minutes in (5, 10):
        x = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": minutes, "grace_minutes": 0}).json()
        assert x["length"] == f"{minutes} minutes" and x["price_inr"] == 0
        assert f"{minutes} minutes of studio time" in mk(app).get(f"/s/{x['id']}").text
        g = mk(app)
        free_node(pool)
        t0 = time.time()
        c = claims_of(g.post(f"/api/pass/{x['id']}/start", json={"accept": True}))
        assert abs(c["exp"] - (t0 + minutes * 60)) < 5
    assert owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 0.5}).status_code == 400


def _sig(order_id, pay_id):
    return hmac.new(b"rsecret", f"{order_id}|{pay_id}".encode(), hashlib.sha256).hexdigest()


def _hook(client, event, order_id, pay_id, amount):
    raw = json.dumps({"event": event, "payload": {"payment": {"entity": {"id": pay_id, "order_id": order_id, "amount": amount}}}}).encode()
    return client.post("/api/pay/webhook", content=raw,
                       headers={"X-Razorpay-Signature": hmac.new(b"whsecret", raw, hashlib.sha256).hexdigest()})


def test_paid_link_pay_then_start():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    assert owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 10, "price_inr": 0.5}).status_code == 400
    x = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 10, "price_inr": 99, "label": "Paid demo"}).json()
    assert x["price_inr"] == 99 and x["paid"] is False
    a, b = mk(app), mk(app)
    page = a.get(f"/s/{x['id']}").text
    assert "Pay ₹99 and unlock" in page and "checkout.razorpay.com" in page
    r = a.post(f"/api/pass/{x['id']}/start", json={"accept": True})
    assert r.status_code == 402 and "Pay" in r.json()["detail"]                 # no studio before paying
    o = a.post(f"/api/pass/{x['id']}/order", json={"accept": True}).json()
    assert o["amount"] == 9900 and o["key"] == "rzp_test_abc"
    assert a.post(f"/api/pass/{x['id']}/verify", json={"razorpay_order_id": o["order_id"], "razorpay_payment_id": "pay_L1",
                                                       "razorpay_signature": "00"}).status_code == 400
    ok = a.post(f"/api/pass/{x['id']}/verify", json={"razorpay_order_id": o["order_id"], "razorpay_payment_id": "pay_L1",
                                                     "razorpay_signature": _sig(o["order_id"], "pay_L1")})
    assert ok.status_code == 200
    assert _hook(owner, "payment.captured", o["order_id"], "pay_L1", 9900).json()["credited"] is False   # counted once
    assert "Paid. Your studio is unlocked" in a.get(f"/s/{x['id']}").text
    # paying bound the link to browser A: B can neither pay nor start
    assert "already used on another device" in b.get(f"/s/{x['id']}").text
    assert b.post(f"/api/pass/{x['id']}/order", json={"accept": True}).status_code in (403, 409)
    assert b.post(f"/api/pass/{x['id']}/start", json={"accept": True}).status_code == 403
    t0 = time.time()
    c = claims_of(a.post(f"/api/pass/{x['id']}/start", json={"accept": True}))
    assert abs(c["exp"] - (t0 + 600 + 600)) < 5                                 # 10 min from first Start + 10 min grace
    assert a.post(f"/api/pass/{x['id']}/order", json={"accept": True}).status_code == 409              # can't pay twice
    row = [p for p in owner.get("/api/admin/passes").json()["passes"] if p["id"] == x["id"]][0]
    assert row["paid"] is True
    assert db.stats_days([__import__("store").day_key()])[0]["revenue_test_paise"] == 9900
    orders = owner.get("/api/admin/invites").json()["orders"]
    assert orders[0]["pack_label"] == "Studio link: Paid demo (10 minutes)" and orders[0]["status"] == "paid"


def test_paid_link_webhook_only_and_double_payment():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    x = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 5, "price_inr": 2}).json()
    a, b = mk(app), mk(app)
    oa = a.post(f"/api/pass/{x['id']}/order", json={"accept": True}).json()
    ob = b.post(f"/api/pass/{x['id']}/order", json={"accept": True}).json()                            # two browsers opened the payment window
    # A closed the tab after paying: only Razorpay's webhook arrives, and it still unlocks A's browser
    assert _hook(owner, "payment.captured", oa["order_id"], "pay_A", 200).json()["credited"] is True
    claims_of(a.post(f"/api/pass/{x['id']}/start", json={"accept": True}))
    # B pays too: kept on record as a duplicate to refund, and B gets no access
    assert _hook(owner, "payment.captured", ob["order_id"], "pay_B", 200).json()["credited"] is False
    assert db.get_order(ob["order_id"])["duplicate"] is True
    statuses = {o["order_id"]: o["status"] for o in owner.get("/api/admin/invites").json()["orders"]}
    assert statuses[ob["order_id"]] == "paid twice: refund this one" and statuses[oa["order_id"]] == "paid"
    assert b.post(f"/api/pass/{x['id']}/start", json={"accept": True}).status_code == 403


def test_free_link_needs_no_payment():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    x = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 10}).json()
    assert x["price_inr"] == 0
    g = mk(app)
    assert "unlock" not in g.get(f"/s/{x['id']}").text and "checkout.razorpay.com" not in g.get(f"/s/{x['id']}").text
    assert g.post(f"/api/pass/{x['id']}/order", json={"accept": True}).status_code == 400
    claims_of(g.post(f"/api/pass/{x['id']}/start", json={"accept": True}))


def test_terms_must_be_accepted_before_start():
    import main
    from test_web import sign_in
    app, db, pool, _ = build()
    u = sign_in(mk(app), "t1", "terms@example.com", accept=False)
    db.credit("t1", 3600, "grant", "g-t1")
    r = u.post("/api/start")
    assert r.status_code == 428 and "accept the terms" in r.json()["detail"]
    assert "I accept the" in u.get("/app").text and u.get("/api/me").json()["terms_ok"] is False
    assert u.post("/api/accept-terms", json={"version": "1999-01-01"}).status_code == 409   # an old page
    assert u.post("/api/accept-terms", json={"version": main.TERMS_VERSION}).status_code == 200
    assert u.get("/api/me").json()["terms_ok"] is True
    owner, _ = clients(app)
    prof = owner.get("/api/admin/user/t1").json()
    assert prof["terms"]["current"] is True and prof["terms"]["version"] == main.TERMS_VERSION and prof["terms"]["at"]
    claims_of(u.post("/api/start"))


def test_link_guests_accept_terms():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    x = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 10}).json()
    g = mk(app)
    assert "I accept the" in g.get(f"/s/{x['id']}").text
    r = g.post(f"/api/pass/{x['id']}/start", json={})
    assert r.status_code == 428 and db.get_pass(x["id"]).get("used_at") is None          # nothing used up
    claims_of(g.post(f"/api/pass/{x['id']}/start", json={"accept": True}))
    assert db.get_pass(x["id"])["terms_v"] and db.get_pass(x["id"])["terms_at"]
    free_node(pool)
    claims_of(g.post(f"/api/pass/{x['id']}/start", json={}))                          # a reconnect doesn't ask again
    y = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 10, "price_inr": 50}).json()
    assert mk(app).post(f"/api/pass/{y['id']}/order", json={}).status_code == 428       # no payment before accepting


def test_legal_pages_put_responsibility_on_the_user():
    import main
    app, _, _, _ = build()
    c = mk(app)
    terms = c.get("/terms").text
    for phrase in ("You are fully responsible for what you do", "provided \"as is\"", "Limitation of liability",
                   "You protect us from claims about your use", "indemnify", "laws of India", main.TERMS_VERSION):
        assert phrase.replace('"', "&#34;") in terms or phrase in terms, phrase
    aup = c.get("/acceptable-use").text
    for phrase in ("misusing a face swap is a crime", "66C and 66D", "66E", "67 and 67A", "Bharatiya Nyaya Sanhita"):
        assert phrase in aup, phrase
    for path in ("/terms", "/privacy", "/acceptable-use", "/refunds"):
        assert "Draft" not in c.get(path).text, path
    # who runs the service appears once it is set
    app.state.settings.operator_name = "Example Media Pvt Ltd"
    app.state.settings.grievance_officer = "A. Officer, grievance@example.com"
    t2 = c.get("/terms").text
    assert "operated by Example Media Pvt Ltd" in t2 and "Grievance officer: A. Officer" in t2


def test_obs_link_follows_the_live_session():
    import hmac as _h
    from urllib.parse import parse_qs, urlparse
    from test_web import sign_in
    app, db, pool, _ = build()
    u = sign_in(mk(app), "o1x", "obs@example.com")
    db.credit("o1x", 3600, "grant", "g-obs")
    url = u.get("/api/obs-link").json()["url"]
    assert url.startswith(f"{SITE}/obs/") and u.get("/api/obs-link").json()["url"] == url      # stable
    key = url.rsplit("/", 1)[1]
    page = mk(app).get(f"/obs/{key}")
    assert page.status_code == 200 and "VideoDecoder" in page.text and "background: transparent" in page.text
    assert mk(app).get(f"/api/obs/{key}/where").json() == {"live": False}                  # nobody streaming
    c = claims_of(u.post("/api/start"))
    w = mk(app).get(f"/api/obs/{key}/where").json()
    assert w["live"] is True and w["ws"].startswith("wss://n7.trycloudflare.com/ws/view?"), w
    q = {k: v[0] for k, v in parse_qs(urlparse(w["ws"]).query).items()}
    assert q["sid"] == c["sid"] and int(q["exp"]) <= c["exp"]
    want = _h.new(SECRET.encode(), f"view|{q['sid']}|{q['exp']}".encode(), hashlib.sha256).hexdigest()
    assert q["t"] == want                                                                    # what the GPU checks
    # the session ends (e.g. an admin turned the GPU off): the link waits again
    db.end_sessions_of("o1x", "admin")
    assert mk(app).get(f"/api/obs/{key}/where").json() == {"live": False}
    # a new link replaces the old one
    new = u.post("/api/obs-link/new").json()["url"]
    assert new != url and mk(app).get(f"/obs/{key}").status_code == 404
    assert mk(app).get(f"/api/obs/{key}/where").status_code == 404
    assert mk(app).get("/api/obs-link").status_code == 401                                  # signed-in users only


def test_studio_link_obs_only_in_its_browser():
    app, db, pool, _ = build()
    owner, _ = clients(app)
    x = owner.post("/api/admin/pass", json={"mode": "duration", "minutes": 30}).json()
    g, other = mk(app), mk(app)
    assert g.get(f"/api/pass/{x['id']}/obs").status_code == 403                             # not started yet
    claims_of(g.post(f"/api/pass/{x['id']}/start", json={"accept": True}))
    url = g.get(f"/api/pass/{x['id']}/obs").json()["url"]
    assert other.get(f"/api/pass/{x['id']}/obs").status_code == 403
    assert "OBS Studio" in g.get(f"/s/{x['id']}").text and "OBS Studio" not in other.get(f"/s/{x['id']}").text
    key = url.rsplit("/", 1)[1]
    assert mk(app).get(f"/api/obs/{key}/where").json()["live"] is True


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
    print("links: all ok")
