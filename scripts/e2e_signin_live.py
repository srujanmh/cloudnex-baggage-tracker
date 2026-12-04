#!/usr/bin/env python3
"""Live check of sign-in and real-time push (needs the deployed AWS stack).

Signs in through the real Cognito user pool with two throwaway accounts that the
workflow creates and deletes (one staff, one passenger), and checks:
  * passenger: My bags, book a trip, WebSocket "Live", the bag moves on screen
    without a reload, no staff controls, surnames hidden on the public board
  * staff: controls unlocked, full names, live push pill
  * WebSocket: a bad token is refused, no token connects as a viewer
  * API: /api/me needs a valid token

  python scripts/e2e_signin_live.py --url ... --admin-key ... --staff-email ... --staff-password ...
                                    --cust-email ... --cust-password ...
"""
import argparse
import time

from playwright.sync_api import sync_playwright

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  - ' + str(detail)) if detail else ''}", flush=True)
    if not ok:
        raise SystemExit(f"FAILED: {name} {detail}")


def wait_for(fn, seconds, step=0.5):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


def sign_in(page, email, password):
    page.click(".lockbtn")
    page.fill("[data-testid=signin] input[type=email]", email)
    page.fill("[data-testid=signin] input[type=password]", password)
    page.click("[data-testid=signin] button[type=submit]")


def main():
    p = argparse.ArgumentParser()
    for a in ("url", "admin-key", "staff-email", "staff-password", "cust-email", "cust-password"):
        p.add_argument(f"--{a}", required=True)
    a = p.parse_args()
    url = a.url.rstrip("/")

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.request.post(f"{url}/api/sim/start", headers={"X-Admin-Key": a.admin_key})

        page.goto(url)
        page.wait_for_selector(".flight", timeout=30000)
        cfg = page.evaluate("fetch('/api/config').then(r => r.json())")
        check("config offers Cognito sign-in and a WebSocket", cfg.get("cognito") and str(cfg.get("wsUrl", "")).startswith("wss://"),
              cfg)
        check("public board connects for live push as a viewer",
              wait_for(lambda: page.inner_text("[data-testid=live-state]").strip().endswith("Live push"), 20),
              page.inner_text("[data-testid=live-state]"))
        names = page.evaluate("fetch('/api/dashboard').then(r => r.json()).then(d => d.bags.map(b => b.passenger_name))")
        check("public board hides surnames", all(n.endswith(".") for n in names), names[:3])
        check("/api/me refused without sign-in",
              page.evaluate("fetch('/api/me').then(r => r.status)") == 401)
        refused = page.evaluate("""(u) => new Promise(res => { const ws = new WebSocket(u + '?token=not-a-token');
              ws.onopen = () => { res('opened'); ws.close() }; ws.onclose = () => res('refused'); setTimeout(() => res('timeout'), 8000) })""",
                                cfg["wsUrl"])
        check("WebSocket refuses a bad token", refused == "refused", refused)

        # ---------- passenger ----------
        sign_in(page, a.cust_email, a.cust_password)
        page.wait_for_selector("[data-testid=my-bags]", timeout=20000)
        check("passenger signed in to My bags", "Passenger" in page.inner_text(".who"), page.inner_text(".who"))
        check("passenger has no staff controls", page.query_selector(".inject") is None)
        check("passenger page is live (WebSocket with their token)",
              wait_for(lambda: page.inner_text("[data-testid=live-state]").strip().endswith("Live"), 20),
              page.inner_text("[data-testid=live-state]"))
        page.click("[data-testid=book-trip]")
        page.wait_for_selector(".bagcard", timeout=20000)
        tag = page.get_attribute(".bagcard", "data-tag")
        check("trip booked, bag on the passenger's page", bool(tag), tag)
        start = time.time()
        moved = wait_for(lambda: page.query_selector(".bagcard .tracker li.done") is not None, 90)
        check("bag moves on screen by itself (pushed, no reload)", moved, f"{time.time() - start:.0f} s to first step")
        me = page.evaluate("""async () => { const s = JSON.parse(localStorage.getItem('cloudnex-session'));
              return fetch('/api/me', {headers: {Authorization: 'Bearer ' + s.idToken}}).then(r => r.json()) }""")
        check("/api/me shows only this passenger's bag", [x["tag_id"] for x in me["bags"]] == [tag], [x["tag_id"] for x in me["bags"]])
        staff_api = page.evaluate("""async (u) => { const s = JSON.parse(localStorage.getItem('cloudnex-session'));
              return fetch(u + '/api/sim/step', {method: 'POST', headers: {Authorization: 'Bearer ' + s.idToken}}).then(r => r.status) }""", url)
        check("passenger token cannot use staff routes", staff_api == 401, staff_api)
        page.click(".signout")
        page.wait_for_selector(".flight", timeout=20000)

        # ---------- staff ----------
        sign_in(page, a.staff_email, a.staff_password)
        page.wait_for_selector(".who", timeout=20000)
        check("staff signed in", "Staff" in page.inner_text(".who"), page.inner_text(".who"))
        check("staff controls unlocked", wait_for(lambda: len(page.query_selector_all(".inject button:disabled")) == 0, 10))
        check("staff board is live", wait_for(lambda: page.inner_text("[data-testid=live-state]").strip().endswith("Live push"), 20))
        names = wait_for(lambda: [t.inner_text() for t in page.query_selector_all("table:not(.cwtable) tbody td:nth-child(2)")], 10)
        check("staff see full names", any(not n.endswith(".") for n in names), names[:3])
        before = len(page.query_selector_all(".alert"))
        t0 = time.time()
        page.click(".inject button:has-text('Unknown tag read')")
        shown = wait_for(lambda: len(page.query_selector_all(".alert")) > before, 15, 0.1)
        check("new alert pushed to the staff board", shown, f"{time.time() - t0:.1f} s")
        page.click(".signout")
        check("no page errors", not errors, "; ".join(errors[:3]))
        b.close()
    print(f"\nALL {len(results)} SIGN-IN CHECKS PASSED")


if __name__ == "__main__":
    main()
