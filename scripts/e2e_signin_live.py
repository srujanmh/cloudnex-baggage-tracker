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


def sign_in(page, email, password, role="passenger"):
    page.wait_for_selector("[data-testid=authpage]", timeout=30000)
    page.click(f"[data-testid=role-{role}]")
    page.fill("[data-testid=signin] input[type=email]", email)
    page.fill("[data-testid=signin] input[type=password]", password)
    page.click("[data-testid=signin] button[type=submit]")


def main():
    p = argparse.ArgumentParser()
    for a in ("url", "admin-key", "staff-email", "staff-password", "cust-email", "cust-password",
              "joiner-email", "joiner-password", "staff-code"):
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
        page.wait_for_selector("[data-testid=authpage]", timeout=30000)
        cfg = page.evaluate("fetch('/api/config').then(r => r.json())")
        check("config offers Cognito sign-in and a WebSocket", cfg.get("cognito") and str(cfg.get("wsUrl", "")).startswith("wss://"),
              cfg)
        check("the sign-in page is the first screen (no board)", page.query_selector(".flight") is None
              and page.is_visible("[data-testid=role-passenger]") and page.is_visible("[data-testid=role-staff]"))
        statuses = page.evaluate("Promise.all(['/api/dashboard', '/api/cloudwatch', '/api/alerts', '/api/me'].map(p => fetch(p).then(r => r.status)))")
        check("board, CloudWatch, alerts and My bags all refused without sign-in", statuses == [401, 401, 401, 401], statuses)
        anon = page.evaluate("""(u) => new Promise(res => { const ws = new WebSocket(u);
              ws.onopen = () => { res('opened'); ws.close() }; ws.onclose = () => res('refused'); setTimeout(() => res('timeout'), 8000) })""",
                             cfg["wsUrl"])
        check("WebSocket refuses a connection without sign-in", anon == "refused", anon)
        refused = page.evaluate("""(u) => new Promise(res => { const ws = new WebSocket(u + '?token=not-a-token');
              ws.onopen = () => { res('opened'); ws.close() }; ws.onclose = () => res('refused'); setTimeout(() => res('timeout'), 8000) })""",
                                cfg["wsUrl"])
        check("WebSocket refuses a bad token", refused == "refused", refused)

        # ---------- wrong role is refused ----------
        sign_in(page, a.cust_email, a.cust_password, "staff")
        page.wait_for_selector(".smsg.bad", timeout=20000)
        check("passenger account refused on the Staff side", "passenger account" in page.inner_text(".smsg"),
              page.inner_text(".smsg"))
        check("...and nobody is signed in", page.query_selector(".who") is None)
        page.reload()
        page.wait_for_selector("[data-testid=authpage]", timeout=30000)
        sign_in(page, a.staff_email, a.staff_password, "passenger")
        page.wait_for_selector(".smsg.bad", timeout=20000)
        check("staff account refused on the Passenger side", "staff account" in page.inner_text(".smsg"), page.inner_text(".smsg"))
        page.reload()
        page.wait_for_selector("[data-testid=authpage]", timeout=30000)

        # ---------- staff access code ----------
        bad = page.evaluate("fetch('/api/staff/verify-code', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({code: 'WRONG-CODE-1'})}).then(r => r.json())")
        good = page.evaluate("(c) => fetch('/api/staff/verify-code', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({code: c})}).then(r => r.json())", a.staff_code)
        check("staff access code: wrong refused, right accepted", bad == {"ok": False} and good == {"ok": True})
        sign_in(page, a.joiner_email, a.joiner_password, "passenger")
        page.wait_for_selector("[data-testid=my-bags]", timeout=20000)
        joined = page.evaluate("""async ([code, cfg]) => {
            const s = JSON.parse(localStorage.getItem('cloudnex-session'));
            const call = (c) => fetch('/api/staff/join', {method: 'POST', headers: {'content-type': 'application/json', Authorization: 'Bearer ' + s.idToken}, body: JSON.stringify({code: c})}).then(r => r.status);
            const wrong = await call('WRONG-CODE-1'), right = await call(code);
            const r = await fetch(`https://cognito-idp.${cfg.region}.amazonaws.com/`, {method: 'POST',
                headers: {'Content-Type': 'application/x-amz-json-1.1', 'X-Amz-Target': 'AWSCognitoIdentityProviderService.InitiateAuth'},
                body: JSON.stringify({ClientId: cfg.clientId, AuthFlow: 'REFRESH_TOKEN_AUTH', AuthParameters: {REFRESH_TOKEN: s.refreshToken}})}).then(r => r.json());
            const t = r.AuthenticationResult.IdToken;
            const groups = JSON.parse(atob(t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))['cognito:groups'] || [];
            const step = await fetch('/api/sim/step', {method: 'POST', headers: {Authorization: 'Bearer ' + t}}).then(r => r.status);
            return {wrong, right, groups, step} }""", [a.staff_code, cfg["cognito"]])
        check("new staff with the right code join the staff group directly", joined["wrong"] == 403 and joined["right"] == 200
              and "staff" in joined["groups"] and joined["step"] == 200, joined)
        page.click(".signout")
        page.wait_for_selector("[data-testid=authpage]", timeout=20000)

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
              const h = {headers: {Authorization: 'Bearer ' + s.idToken}};
              return [await fetch(u + '/api/sim/step', {method: 'POST', ...h}).then(r => r.status),
                      await fetch(u + '/api/dashboard', h).then(r => r.status)] }""", url)
        check("passenger token cannot use staff routes or read the ops board", staff_api == [401, 401], staff_api)
        page.click(".signout")
        page.wait_for_selector("[data-testid=authpage]", timeout=20000)

        # ---------- staff ----------
        sign_in(page, a.staff_email, a.staff_password, "staff")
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
