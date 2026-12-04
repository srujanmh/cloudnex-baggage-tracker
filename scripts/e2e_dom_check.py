#!/usr/bin/env python3
"""End-to-end DOM check of the ops dashboard with a real browser (Playwright).

Walks every feature a person can see or click and asserts what the page shows:
sign-in page first (board hidden, API locked), admin-key unlock (wrong and right key), layout, live map, simulator start
and stop, all five anomaly injections and the alerts they produce, gate close and
reconciliation, alert resolve, table filters, tooltips, lock, reset, phone layout,
and no browser console errors. Exits non-zero on the first failed check.

  python scripts/e2e_dom_check.py --url http://localhost:4173 --admin-key <key>
"""
import argparse
import re
import time

from playwright.sync_api import sync_playwright

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  - ' + detail) if detail else ''}", flush=True)
    if not ok:
        raise SystemExit(f"FAILED: {name} {detail}")


def wait_for(fn, seconds, step=1.0):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--admin-key", required=True)
    p.add_argument("--screens", default="", help="folder for screenshots")
    a = p.parse_args()
    url = a.url.rstrip("/")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        console_errors = []
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(str(e)))

        def api(path, method="GET", admin=False):
            h = {"X-Admin-Key": a.admin_key} if admin else {}
            r = page.request.fetch(f"{url}{path}", method=method, headers=h)
            return r.status, (r.json() if r.headers.get("content-type", "").startswith("application/json") else None)

        def toast():
            el = page.query_selector(".toast")
            return el.inner_text() if el else ""

        def alert_types():
            return [t.inner_text().strip() for t in page.query_selector_all(".alert .alert-top b")]

        # Start from a clean, stopped day.
        api("/api/sim/stop", "POST", admin=True)
        api("/api/sim/reset", "POST", admin=True)
        page.goto(url)
        page.wait_for_selector("h1", timeout=30000)

        # ---------- 0. Sign-in page first ----------
        check("sign-in page is the first screen", page.wait_for_selector("[data-testid=authpage]", timeout=15000) is not None)
        check("no board data before sign-in", page.query_selector(".flight") is None and page.query_selector(".conveyor") is None)
        st, _ = api("/api/dashboard")
        check("API refuses the board without sign-in", st == 401, f"status {st}")
        st, _ = api("/api/sim/start", "POST")
        check("API refuses writes without key", st == 401, f"status {st}")
        st, _ = api("/api/events", "POST")
        check("ingest refuses without key", st == 401, f"status {st}")
        if not page.is_visible(".unlock input"):
            page.click(".keybox summary")
        page.fill(".unlock input", "definitely-wrong-key")
        page.click(".unlock button[type=submit]")
        check("wrong key rejected", wait_for(lambda: "not accepted" in toast(), 10), toast())
        check("still on the sign-in page after a wrong key", page.query_selector("[data-testid=authpage]") is not None)
        page.fill(".unlock input", a.admin_key)
        page.click(".unlock button[type=submit]")
        check("right key opens the board", wait_for(lambda: page.query_selector(".flight") is not None, 15))
        check("admin badge shown", wait_for(lambda: "Admin" in (page.inner_text(".lockbtn") or ""), 5))
        check("controls enabled", len(page.query_selector_all(".inject button:disabled")) == 0)

        # ---------- 1. Layout ----------
        check("title", page.inner_text("h1") == "Baggage Reconciliation & Routing Ops")
        check("mode label", re.search(r"AWS|Local", page.inner_text(".mode")), page.inner_text(".mode"))
        check("live dot green", page.query_selector(".dot.ok") is not None)
        labels = [k.inner_text() for k in page.query_selector_all(".kpis .kpi .kl")]
        check("7 KPI tiles", labels == ["Bags tracked", "In transit", "Delayed", "Misrouted", "Loaded / reconciled",
                                        "Offloaded", "Open alerts"], str(labels))
        check("map: 3 check-in desks", len(page.query_selector_all(".conveyor .desk")) == 3)
        check("map: spinning sorter", page.query_selector(".conveyor .spin") is not None)
        check("map: 6 chutes (2 spare)", len(page.query_selector_all(".conveyor .chute")) == 6
              and len(page.query_selector_all(".conveyor .chute.idle")) == 2)
        check("map: 4 aircraft", len(page.query_selector_all(".conveyor .plane")) == 4)
        check("map: RFID antennas", len(page.query_selector_all(".conveyor .antenna")) == 10)
        check("map: moving belts", len(page.query_selector_all(".conveyor .belt-move")) == 9)
        check("map: legend 4 items", len(page.query_selector_all(".conveyor .legend > g")) == 4)
        flights = page.query_selector_all(".flight")
        check("4 flight cards", len(flights) == 4)
        check("flight cards show countdown", all("gate closes in" in f.inner_text() for f in flights))
        check("bag table headers", [t.inner_text() for t in page.query_selector_all("table:not(.cwtable) thead th")] ==
              ["Bag tag", "Passenger", "Flight", "Last seen", "Next reader", "Status", "Pax boarded", "Scans"])
        check("filters: All, Needs attention + 4 flights", len(page.query_selector_all(".filters button")) == 6)
        check("footer", "Team Void" in page.inner_text("footer"))

        # ---------- 1b. AWS CloudWatch panel ----------
        live_aws = "AWS" in page.inner_text(".mode")
        cw = page.query_selector("[data-testid=cloudwatch]")
        check("CloudWatch panel present", cw is not None and "AWS CloudWatch" in cw.inner_text())
        if live_aws:
            check("CloudWatch: 7 live tiles", wait_for(lambda: len(page.query_selector_all(".cwtiles .kpi")) == 7, 30))
            tiles = [t.inner_text() for t in page.query_selector_all(".cwtiles .kpi .kl")]
            check("CloudWatch: tile labels", tiles == ["Events processed", "Alerts raised", "Critical alerts", "Engine p95 / event",
                                                     "API requests", "API 5xx errors", "API p95 latency"], str(tiles))
            alarms = [x.inner_text() for x in page.query_selector_all(".cwalarms .alarm")]
            check("CloudWatch: stack alarms listed", len(alarms) >= 5, "; ".join(alarms))
            fns = [r.query_selector("td").inner_text() for r in page.query_selector_all(".cwtable tbody tr")]
            check("CloudWatch: Lambda health rows", {"API", "Simulator", "Sweep"} <= set(fns), str(fns))
            check("CloudWatch: links to console", len(page.query_selector_all(".cwlinks a")) == 3)
            st, body = api("/api/cloudwatch", admin=True)
            check("CloudWatch: read with no permission errors", st == 200 and body.get("connected") and not body.get("problems"),
                  str(body.get("problems")))
        else:
            check("CloudWatch: local mode explains it is AWS-only", "Local demo mode" in cw.inner_text())
        check("simulation shows stopped", page.inner_text(".simstate") == "Simulation stopped")

        # ---------- 4. Simulator ----------
        page.click("header button:has-text('Start simulation')")
        check("simulation running", wait_for(lambda: page.inner_text(".simstate").startswith("Simulation running"), 15),
              page.inner_text(".simstate"))
        check("auto-stop countdown shown", re.search(r"stops in \d+:\d\d", page.inner_text(".simstate")))
        check("bags arrive", wait_for(lambda: int(page.inner_text(".kpis .kpi .kv")) > 0, 90),
              page.inner_text(".kpis .kpi .kv"))
        check("suitcases drawn on map", wait_for(lambda: len(page.query_selector_all(".conveyor .bag")) > 0, 20))
        check("suitcase tooltip", page.query_selector(".conveyor g > title") is not None)
        check("bag rows in table", wait_for(lambda: len(page.query_selector_all("table:not(.cwtable) tbody tr")) > 0, 20))
        check("bags move to the sorter", wait_for(
            lambda: any(t.inner_text().startswith("SORT-A") or t.inner_text().startswith("MU-")
                        for t in page.query_selector_all("table:not(.cwtable) tbody td:nth-child(4)")), 90))

        # ---------- 5. Anomalies ----------
        wait_for(lambda: any(t.inner_text().startswith("MU") or t.inner_text().startswith("SORT")
                             for t in page.query_selector_all("table:not(.cwtable) tbody td:nth-child(5)")), 60)
        page.click(".inject button:has-text('Misroute a bag')")
        check("misroute injected", wait_for(lambda: "Misroute ✓" in toast(), 10), toast())
        check("MISROUTE alert shown", wait_for(lambda: "MISROUTE" in alert_types(), 20), str(alert_types()[:5]))
        check("misroute alert has an action", "SORT-A recirculation" in page.inner_text(".alert-list"))
        page.click(".inject button:has-text('Unknown tag read')")
        check("UNKNOWN TAG alert shown", wait_for(lambda: "UNKNOWN TAG" in alert_types(), 20))
        page.click(".inject button:has-text('Passenger no-show')")
        check("no-show injected", wait_for(lambda: "no-show ✓" in toast() or "no passenger" in toast(), 10), toast())
        page.click(".inject button:has-text('Jam a bag')")
        check("jam injected", wait_for(lambda: "jam ✓" in toast(), 10), toast())
        check("DELAYED alert after the jam", wait_for(lambda: "DELAYED" in alert_types(), 120, 2), str(alert_types()[:6]))
        check("map marks problem bags", wait_for(lambda: len(page.query_selector_all(".conveyor .bag .ring")) > 0, 20))
        page.click(".inject button:has-text('Clear jams')")
        check("jams cleared", wait_for(lambda: "Clear jams ✓" in toast(), 10), toast())

        # ---------- 6. Filters ----------
        page.click(".filters >> text=Needs attention")
        statuses = [s.inner_text() for s in page.query_selector_all("table:not(.cwtable) tbody .status")]
        check("'Needs attention' shows only problem bags",
              statuses and all(s in ("Delayed", "Misrouted", "Offloaded", "Left behind") for s in statuses), str(statuses))
        first_flight = page.query_selector_all(".filters button")[2].inner_text()
        page.click(f".filters >> text={first_flight}")
        flights_col = {t.inner_text() for t in page.query_selector_all("table:not(.cwtable) tbody td:nth-child(3)")}
        check("flight filter", flights_col <= {first_flight}, str(flights_col))
        page.click(".filters >> text=All")

        # ---------- 7. Resolve ----------
        before = len(page.query_selector_all(".alert.resolved"))
        page.click(".alert button:has-text('Mark handled')")
        check("alert marked handled", wait_for(lambda: len(page.query_selector_all(".alert.resolved")) > before, 15))

        # ---------- 8. Gate close and reconciliation ----------
        card = page.query_selector_all(".flight")[0]
        name = card.query_selector("b").inner_text()
        card.query_selector("button:has-text('Close gate')").click()
        check("gate close accepted", wait_for(lambda: f"Close {name} ✓" in toast(), 10), toast())
        def card():
            return page.query_selector_all(".flight")[0]
        check("flight card shows Closed", wait_for(lambda: card().query_selector(".pill").inner_text() == "Closed", 20))
        check("reconciliation counts", all(w in card().inner_text() for w in ("reconciled", "offloaded", "left behind")))
        check("plane shows gate closed", wait_for(lambda: len(page.query_selector_all(".conveyor .plane.closed")) >= 1, 15))
        st, body = api(f"/api/flights/{name}/close", "POST", admin=True)
        check("closing twice is refused politely", st == 200 and body.get("ok") is False, str(body))

        # ---------- 9. Stop, lock, reset ----------
        if a.screens:
            page.screenshot(path=f"{a.screens}/dashboard-running.png", full_page=True)
        page.click("header button:has-text('❚❚ Stop')")
        check("simulation stops", wait_for(lambda: page.inner_text(".simstate") == "Simulation stopped", 15))
        page.click("header button:has-text('Reset day')")
        check("reset clears bags", wait_for(lambda: page.inner_text(".kpis .kpi .kv") == "0", 20))
        check("reset reopens flights", wait_for(lambda: all(f.query_selector(".pill").inner_text() != "Closed"
                                                             for f in page.query_selector_all(".flight")), 15))
        page.click(".lockbtn")
        check("lock returns to the sign-in page", wait_for(lambda: page.query_selector("[data-testid=authpage]") is not None, 5))

        # ---------- 9b. The run shows up in CloudWatch ----------
        if live_aws:
            def cw_ready():
                st, body = api("/api/cloudwatch", admin=True)
                return st == 200 and body.get("logs") and (body.get("app") or {}).get("events", 0) > 0 and body
            body = wait_for(cw_ready, 180, step=15)
            check("CloudWatch: engine metrics recorded", body and body["app"]["events"] > 0,
                  str(body and body.get("app")))
            check("CloudWatch: alert lines in the important log", body and any(
                k in ln["msg"] for ln in body["logs"] for k in ("MISROUTE", "UNKNOWN", "DELAYED", "WRONG", "UNACCOMPANIED", "MISSED")),
                  str(body and [ln["msg"] for ln in body["logs"][:3]]))
            page.reload()
            page.wait_for_selector("[data-testid=authpage]", timeout=15000)   # locked above: sign in again
            if not page.is_visible(".unlock input"):
                page.click(".keybox summary")
            page.fill(".unlock input", a.admin_key)
            page.click(".unlock button[type=submit]")
            page.wait_for_selector("[data-testid=cloudwatch]", timeout=15000)
            check("CloudWatch: log lines shown on the dashboard", wait_for(lambda: len(page.query_selector_all(".cw .logline")) > 0, 30))

        # ---------- 10. Phone layout ----------
        phone = browser.new_page(viewport={"width": 390, "height": 844})
        phone.goto(url)
        phone.wait_for_selector("[data-testid=authpage]")
        overflow = phone.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        check("phone: sign-in page fits the screen", overflow <= 2, f"{overflow}px")
        if not phone.is_visible(".unlock input"):
            phone.click(".keybox summary")
        phone.fill(".unlock input", a.admin_key)
        phone.click(".unlock button[type=submit]")
        phone.wait_for_selector(".kpi")
        overflow = phone.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        check("phone: no sideways scrolling", overflow <= 2, f"{overflow}px")
        phone.add_style_tag(content="*{font-family:'DejaVu Sans',Verdana,sans-serif !important}")
        phone.wait_for_timeout(300)
        overflow = phone.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        check("phone: no sideways scrolling with a wide fallback font", overflow <= 2, f"{overflow}px")
        if a.screens:
            phone.screenshot(path=f"{a.screens}/dashboard-phone.png", full_page=True)

        unauthorized = [e for e in console_errors if "401" in e]
        others = [e for e in console_errors if "401" not in e]
        check("only the deliberate wrong-key 401 was logged", len(unauthorized) == 1, f"{len(unauthorized)} x 401")
        check("no other browser console errors", not others, "; ".join(others[:3]))
        browser.close()
    print(f"\nALL {len(results)} CHECKS PASSED")


if __name__ == "__main__":
    main()
