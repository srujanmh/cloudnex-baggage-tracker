#!/usr/bin/env python3
"""Audit every endpoint of the live API: reads, auth on every write, validation
rules, simulator controls, each anomaly, gate close, resolve, CORS, caching
headers and response times. Standard library only.

  python scripts/api_audit.py --url https://... --admin-key ... --ingest-key ... [--summary file]

Leaves a freshly reset, running day behind.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

rows, timings = [], []


def check(name, cond, detail=""):
    rows.append(("PASS" if cond else "FAIL", name, str(detail)))
    print(f"{'PASS' if cond else 'FAIL'}  {name}{('  - ' + str(detail)) if detail else ''}", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--admin-key", required=True)
    p.add_argument("--ingest-key", required=True)
    p.add_argument("--summary", default="")
    p.add_argument("--expect-mode", default="aws")
    a = p.parse_args()
    base = a.url.rstrip("/")
    ADMIN, INGEST = {"X-Admin-Key": a.admin_key}, {"X-Api-Key": a.ingest_key}

    def req(path, method="GET", body=None, headers=None, raw=False):
        h = {"content-type": "application/json", **(headers or {})}
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(base + path, data=data, method=method, headers=h)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                code, text, hdrs = resp.status, resp.read().decode(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            code, text, hdrs = e.code, e.read().decode(), dict(e.headers)
        timings.append((path, method, (time.perf_counter() - t0) * 1000))
        if raw:
            return code, text, {k.lower(): v for k, v in hdrs.items()}
        try:
            return code, json.loads(text)
        except ValueError:
            return code, text

    now = int(time.time() * 1000)

    # ---------- Reads (public) ----------
    c, b = req("/api/health")
    stream = bool(b.get("stream")) if isinstance(b, dict) else False

    def got(resp, kind, tag, timeout=15):
        """Alerts of this kind for this tag. Direct mode: in the reply. Kinesis mode: they
        arrive through the stream Lambda a moment later, so read them back."""
        if not stream:
            return [x for x in (resp or {}).get("alerts", []) if x["type"] == kind]
        end = time.time() + timeout
        while time.time() < end:
            hits = [x for x in req("/api/alerts?limit=200", headers=ADMIN)[1] if x["type"] == kind and x.get("tag_id") == tag]
            if hits:
                return hits
            time.sleep(0.7)
        return []

    def bag_status(tag, want, timeout=15):
        end = time.time() + (timeout if stream else 0)
        while True:
            st = req(f"/api/bags/{tag}", headers=ADMIN)[1].get("status")
            if st == want or time.time() >= end:
                return st
            time.sleep(0.7)

    def until(fn, timeout=20):
        end = time.time() + (timeout if stream else 0)
        while True:
            v = fn()
            if v or time.time() >= end:
                return v
            time.sleep(0.7)

    check("GET /api/health", c == 200 and b.get("ok") and b.get("mode") == a.expect_mode and b.get("auth") is True, b)
    c, b = req("/api/layout")
    check("GET /api/layout", c == 200 and isinstance(b, dict) and b, list(b)[:6] if isinstance(b, dict) else b)
    c, text, h = req("/", raw=True)
    check("GET / serves the dashboard", c == 200 and 'id="root"' in text)
    check("dashboard HTML is not cached", "no-cache" in h.get("cache-control", "") or "no-store" in h.get("cache-control", ""),
          h.get("cache-control"))
    c, b = req("/api/sim/reset", "POST", headers=ADMIN)
    check("reset day (admin)", c == 200 and b.get("ok"), b)
    check("board refused without sign-in", req("/api/dashboard")[0] == 401)
    check("CloudWatch figures refused without sign-in", req("/api/cloudwatch")[0] == 401)
    check("alerts and bag lookups refused without sign-in", req("/api/alerts")[0] == 401 and req("/api/bags/X1")[0] == 401)
    c, b = req("/api/dashboard", headers=ADMIN)
    keys = {"now", "mode", "sim", "auth", "summary", "flights", "bags", "alerts"}
    check("GET /api/dashboard has every section", c == 200 and keys <= set(b), sorted(keys - set(b)) if c == 200 else c)
    flights = b["flights"]
    check("4 flights seeded", len(flights) == 4, [f["flight_id"] for f in flights])
    fid, chute = flights[0]["flight_id"], flights[0]["chute"]
    wrong_chute = next(f["chute"] for f in flights if f["chute"] != chute)
    c, b = req("/api/cloudwatch", headers=ADMIN)
    check("GET /api/cloudwatch connected, no permission problems", c == 200 and (a.expect_mode != "aws" or b.get("connected")) and not b.get("problems"),
          b.get("problems") if isinstance(b, dict) else b)
    c, b = req("/api/config")
    check("GET /api/config: Cognito sign-in + WebSocket", c == 200 and (a.expect_mode != "aws" or (b.get("cognito") and str(b.get("wsUrl")).startswith("wss://"))), b)
    check("GET /api/me without sign-in -> 401", req("/api/me")[0] == 401)
    check("GET /api/me with a forged token -> 401", req("/api/me", headers={"Authorization": "Bearer eyJhbGciOiJub25lIn0.e30."})[0] == 401)
    check("POST /api/me/trip without sign-in -> 401", req("/api/me/trip", "POST", {"flight_id": fid})[0] == 401)
    check("staff route with a forged token -> 401", req("/api/sim/step", "POST", headers={"Authorization": "Bearer x.y.z"})[0] == 401)
    check("GET /api/bags/{unknown} -> 404", req("/api/bags/NOPE123", headers=ADMIN)[0] == 404)
    check("GET /api/alerts?limit=0 -> 422", req("/api/alerts?limit=0", headers=ADMIN)[0] == 422)
    check("GET /api/alerts?limit=201 -> 422", req("/api/alerts?limit=201", headers=ADMIN)[0] == 422)
    check("unknown route -> 404", req("/api/does-not-exist")[0] == 404)

    # ---------- Auth on every write ----------
    writes = ["/api/events", "/api/admin/check", "/api/alerts/x/resolve", f"/api/flights/{fid}/close",
              "/api/sim/start", "/api/sim/stop", "/api/sim/reset", "/api/sim/step", "/api/sim/inject/misroute"]
    no_key = {w: req(w, "POST", body=[] if w == "/api/events" else None)[0] for w in writes}
    check(f"all {len(writes)} write routes refuse without a key (401)", all(v == 401 for v in no_key.values()), no_key)
    wrong = {w: req(w, "POST", body=[] if w == "/api/events" else None, headers={"X-Admin-Key": "wrong"})[0] for w in writes}
    check("all write routes refuse a wrong key (401)", all(v == 401 for v in wrong.values()), wrong)
    ingest_on_admin = {w: req(w, "POST", headers=INGEST)[0] for w in writes[1:]}
    check("ingest key cannot use admin routes (401)", all(v == 401 for v in ingest_on_admin.values()), ingest_on_admin)
    check("admin key check", req("/api/admin/check", "POST", headers=ADMIN)[0] == 200)

    # ---------- Validation ----------
    good = {"type": "BAG_CHECKED", "tag_id": "AUDIT01", "passenger_id": "PAUD1", "passenger_name": "Audit Passenger",
            "flight_id": fid, "reader_id": "CHK-1"}
    bad_cases = {
        "unknown field": {**good, "colour": "red"},
        "unknown type": {**good, "type": "TELEPORT"},
        "unknown reader": {"type": "SCAN", "tag_id": "AUDIT01", "reader_id": "MU-99"},
        "bad tag id": {**good, "tag_id": "bad tag!"},
        "missing field": {"type": "SCAN", "tag_id": "AUDIT01"},
        "check-in from a non-desk reader": {**good, "reader_id": "SORT-A"},
        "timestamp 2 days old": {**good, "ts": now - 2 * 86400000},
        "timestamp 1 hour ahead": {**good, "ts": now + 3600000},
    }
    res = {k: req("/api/events", "POST", v, INGEST)[0] for k, v in bad_cases.items()}
    check(f"{len(bad_cases)} invalid payloads rejected (422)", all(v == 422 for v in res.values()), res)
    check("empty batch rejected (422)", req("/api/events", "POST", [], INGEST)[0] == 422)
    big = [{"type": "SCAN", "tag_id": f"B{i}", "reader_id": "SORT-A"} for i in range(501)]
    check("batch of 501 rejected (422)", req("/api/events", "POST", big, INGEST)[0] == 422)

    # ---------- A bag's whole life through the API ----------
    c, b = req("/api/events", "POST", good, INGEST)
    check("check-in accepted (ingest key)", c == 200 and b.get("accepted") == 1, b)
    c, b = req("/api/events", "POST", good, INGEST)
    if stream:
        time.sleep(4)
    mine = [x for x in req("/api/alerts?limit=200", headers=ADMIN)[1] if x.get("tag_id") == "AUDIT01"]
    check("replayed check-in raises nothing", c == 200 and not b.get("alerts") and not mine, mine)
    c, b = req("/api/events", "POST", {**good, "passenger_id": "OTHER9"}, INGEST)
    check("same tag for another passenger -> DUPLICATE_TAG", got(b, "DUPLICATE_TAG", "AUDIT01"), b)
    c, b = req("/api/events", "POST", [{"type": "SCAN", "tag_id": "AUDIT01", "reader_id": "SORT-A"},
                                       {"type": "SCAN", "tag_id": "AUDIT01", "reader_id": wrong_chute}], INGEST)
    check("wrong chute -> MISROUTE with a reroute", got(b, "MISROUTE", "AUDIT01"), b.get("alerts"))
    bag_status("AUDIT01", "MISROUTED")
    c, b = req("/api/bags/AUDIT01", headers=ADMIN)
    check("bag shows MISROUTED with the reroute path", c == 200 and b.get("status") == "MISROUTED"
          and b.get("route", [])[-2:] == [chute, f"LOAD-{fid}"], b.get("route"))
    c, b = req("/api/events", "POST", [{"type": "SCAN", "tag_id": "AUDIT01", "reader_id": "SORT-A"},
                                       {"type": "SCAN", "tag_id": "AUDIT01", "reader_id": chute},
                                       {"type": "SCAN", "tag_id": "AUDIT01", "reader_id": f"LOAD-{fid}"}], INGEST)
    check("follow the reroute to the aircraft", bag_status("AUDIT01", "LOADED") == "LOADED")
    other = flights[1]["flight_id"]
    c, b = req("/api/events", "POST", {"type": "SCAN", "tag_id": "AUDIT01", "reader_id": f"LOAD-{other}"}, INGEST)
    check("loaded at another aircraft -> WRONG_AIRCRAFT", got(b, "WRONG_AIRCRAFT", "AUDIT01"),
          b.get("alerts"))
    c, b = req("/api/events", "POST", {"type": "SCAN", "tag_id": "GHOSTTAG9", "reader_id": "SORT-A"}, INGEST)
    check("unknown tag -> UNKNOWN_TAG", got(b, "UNKNOWN_TAG", "GHOSTTAG9"), b.get("alerts"))
    c, b = req("/api/events", "POST", [
        {"type": "BAG_CHECKED", "tag_id": "AUDIT02", "passenger_id": "PAUD2", "passenger_name": "Skip Read",
         "flight_id": fid, "reader_id": "CHK-2"},
        {"type": "SCAN", "tag_id": "AUDIT02", "reader_id": chute}], INGEST)
    check("skipped reader -> NO_READ", got(b, "NO_READ", "AUDIT02"), b.get("alerts"))
    c, b = req("/api/events", "POST", {"type": "BOARDED", "passenger_id": "PAUD2", "flight_id": fid}, INGEST)
    check("boarding accepted", c == 200, b)

    c, b = req("/api/events", "POST", [
        {"type": "BAG_CHECKED", "tag_id": "AUDIT04", "passenger_id": "PAUD4", "passenger_name": "No Show",
         "flight_id": fid, "reader_id": "CHK-3"},
        {"type": "SCAN", "tag_id": "AUDIT04", "reader_id": "SORT-A"},
        {"type": "SCAN", "tag_id": "AUDIT04", "reader_id": chute},
        {"type": "SCAN", "tag_id": "AUDIT04", "reader_id": f"LOAD-{fid}"}], INGEST)
    st = bag_status("AUDIT04", "LOADED")
    clean = not [x for x in req("/api/alerts?limit=200", headers=ADMIN)[1] if x.get("tag_id") == "AUDIT04"]
    check("clean journey raises no alerts and ends LOADED", c == 200 and not b.get("alerts") and clean and st == "LOADED", st)

    # ---------- Gate close and reconciliation ----------
    c, b = req(f"/api/flights/{fid}/close", "POST", headers=ADMIN)
    check("gate close (admin)", c == 200 and b.get("ok") is not False, b)
    until(lambda: next((f for f in req("/api/dashboard", headers=ADMIN)[1]["flights"] if f["flight_id"] == fid), {}).get("status") == "CLOSED")
    until(lambda: {"UNACCOMPANIED_BAG", "MISSED_FLIGHT"} <= {x["type"] for x in req("/api/dashboard", headers=ADMIN)[1]["alerts"]})
    c, d = req("/api/dashboard", headers=ADMIN)
    types = {x["type"] for x in d["alerts"]}
    check("no-board passenger's loaded bag -> UNACCOMPANIED_BAG", "UNACCOMPANIED_BAG" in types, sorted(types))
    check("bag on the wrong aircraft is held, not offloaded", bag_status("AUDIT01", "HELD") == "HELD",
          req("/api/bags/AUDIT01", headers=ADMIN)[1].get("status"))
    check("boarded passenger's unloaded bag -> MISSED_FLIGHT", "MISSED_FLIGHT" in types, sorted(types))
    c, b = req(f"/api/flights/{fid}/close", "POST", headers=ADMIN)
    check("closing twice refused politely", c == 200 and b.get("ok") is False, b)
    c, b = req("/api/events", "POST", {**good, "tag_id": "AUDIT03", "passenger_id": "PAUD3"}, INGEST)
    check("check-in after close -> LATE_CHECKIN", got(b, "LATE_CHECKIN", "AUDIT03"), b.get("alerts"))
    c, b = req("/api/flights/ZZ-0000/close", "POST", headers=ADMIN)
    check("closing an unknown flight refused", c == 200 and b.get("ok") is False, b)
    check("malformed flight id -> 422", req("/api/flights/bad%20id/close", "POST", headers=ADMIN)[0] == 422)

    # ---------- Alerts ----------
    alert_id = d["alerts"][0]["alert_id"]
    check("resolve an alert", req(f"/api/alerts/{alert_id}/resolve", "POST", headers=ADMIN)[0] == 200)
    check("resolve unknown alert -> 404", req("/api/alerts/nope/resolve", "POST", headers=ADMIN)[0] == 404)
    c, b = req("/api/alerts?limit=5", headers=ADMIN)
    check("GET /api/alerts?limit=5", c == 200 and len(b) <= 5, len(b) if isinstance(b, list) else b)

    # ---------- Simulator ----------
    c, b = req("/api/sim/reset", "POST", headers=ADMIN)
    c, b = req("/api/sim/step", "POST", headers=ADMIN)
    check("simulator step", c == 200, b)
    kinds = ["misroute", "jam", "no_show", "unknown_tag", "clear_jams"]
    for _ in range(4):
        req("/api/sim/step", "POST", headers=ADMIN)
    inj = {k: req(f"/api/sim/inject/{k}", "POST", headers=ADMIN) for k in kinds}
    check("all 5 inject kinds answer 200", all(v[0] == 200 for v in inj.values()), {k: v[0] for k, v in inj.items()})
    check("inject with a malformed flight id -> 422", req("/api/sim/inject/misroute?flight_id=bad%20id", "POST", headers=ADMIN)[0] == 422)
    check("unknown inject kind -> 422", req("/api/sim/inject/explode", "POST", headers=ADMIN)[0] == 422)
    c, b = req("/api/sim/start", "POST", headers=ADMIN)
    check("simulator start", c == 200 and req("/api/dashboard", headers=ADMIN)[1]["sim"]["running"], b)
    c, b = req("/api/sim/stop", "POST", headers=ADMIN)
    check("simulator stop", c == 200 and not req("/api/dashboard", headers=ADMIN)[1]["sim"]["running"], b)

    # ---------- CORS ----------
    r = urllib.request.Request(base + "/api/events", method="OPTIONS", headers={
        "Origin": "https://example.com", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-api-key,authorization"})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            ch = {k.lower(): v for k, v in resp.headers.items()}
            cc = resp.status
    except urllib.error.HTTPError as e:
        ch, cc = {k.lower(): v for k, v in e.headers.items()}, e.code
    check("CORS preflight allows the key + sign-in headers", cc in (200, 204) and all(h in ch.get("access-control-allow-headers", "").lower() for h in ("x-api-key", "authorization")),
          ch.get("access-control-allow-headers"))

    # ---------- Leave a fresh running day ----------
    req("/api/sim/reset", "POST", headers=ADMIN)
    req("/api/sim/start", "POST", headers=ADMIN)

    # ---------- Timing ----------
    ms = sorted(t[2] for t in timings)
    p50, p95 = ms[len(ms) // 2], ms[int(len(ms) * 0.95)]
    slow = sorted(timings, key=lambda t: -t[2])[:3]
    check(f"API response times over {len(ms)} calls: p95 under 2 s", p95 < 2000,
          f"p50 {p50:.0f} ms, p95 {p95:.0f} ms, slowest " + ", ".join(f"{m} {pth} {t:.0f} ms" for pth, m, t in slow))

    fails = [r for r in rows if r[0] == "FAIL"]
    print(f"\n{len(rows) - len(fails)} passed, {len(fails)} failed")
    if a.summary:
        with open(a.summary, "a") as f:
            f.write(f"\n## Live API audit: {len(rows) - len(fails)} passed, {len(fails)} failed\n\n| Result | Check | Detail |\n|---|---|---|\n")
            for st, name, det in rows:
                f.write(f"| {'✅' if st == 'PASS' else '❌'} | {name} | {det.replace('|', '/')[:160]} |\n")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
