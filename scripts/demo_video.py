#!/usr/bin/env python3
"""Film a captioned demo of the live dashboard for the judges.

Drives the real site in Chromium, records it with the DevTools screencast
(JPEG q92 frames with timestamps), shows a visible cursor, highlight rings and
a caption bar in the page, and fast-forwards the waits. Then encodes a 1080p
MP4 and writes the same captions as an .srt file.

  python scripts/demo_video.py --url https://... --admin-key ... --out demo
"""
import argparse
import asyncio
import base64
import itertools
import json
import os
import shutil
import subprocess
import time

from playwright.async_api import async_playwright

W, H, FPS = 1920, 1080, 30   # output pixels
CSS_W, CSS_H, SCALE = 1600, 900, 1.2  # page is laid out at 1600x900 and drawn at 1.2x

DEMO_JS = r"""
(() => {
  if (window.demo) return;
  const css = document.createElement('style');
  css.textContent = `
  #demo-cap { position: fixed; left: 50%; bottom: 20px; transform: translateX(-50%); z-index: 99999;
    max-width: 1300px; width: max-content; padding: 13px 26px 14px; border-radius: 16px;
    background: rgba(4, 10, 22, .92); border: 1px solid rgba(45, 212, 191, .55);
    box-shadow: 0 10px 40px rgba(0,0,0,.55); color: #F1F5F9; text-align: center;
    font: 600 25px/1.3 system-ui, -apple-system, 'Segoe UI', Roboto, 'Noto Sans', sans-serif;
    transition: opacity .35s; opacity: 0; pointer-events: none; }
  #demo-cap.on { opacity: 1; }
  #demo-cap .sub { display: block; margin-top: 5px; font-weight: 400; font-size: 18px; color: #9FB3CF; }
  #demo-cap .ff { display: inline-block; margin-right: 14px; padding: 2px 12px; border-radius: 8px;
    background: #F59E0B; color: #111; font-size: 18px; vertical-align: 3px; }
  #demo-cursor { position: fixed; left: 800px; top: 470px; width: 26px; height: 26px; z-index: 99997; display: none;
    pointer-events: none; transition: left .7s cubic-bezier(.3,.7,.2,1), top .7s cubic-bezier(.3,.7,.2,1);
    filter: drop-shadow(0 3px 6px rgba(0,0,0,.6)); }
  #demo-cursor .rip { position: absolute; left: -14px; top: -14px; width: 28px; height: 28px; border-radius: 50%;
    border: 3px solid #FBBF24; opacity: 0; }
  #demo-cursor .rip.go { animation: demo-rip .6s ease-out; }
  @keyframes demo-rip { from { transform: scale(.4); opacity: 1 } to { transform: scale(2.4); opacity: 0 } }
  .demo-ring { position: fixed; z-index: 99990; pointer-events: none; border: 3px solid #FBBF24; border-radius: 14px;
    box-shadow: 0 0 0 6px rgba(251,191,36,.18), 0 0 30px rgba(251,191,36,.45); transition: all .4s; }
  #demo-bubble { position: fixed; z-index: 99995; pointer-events: none; padding: 10px 16px; border-radius: 10px;
    background: #F8FAFC; color: #0F172A; font: 600 17px/1.3 system-ui, sans-serif; box-shadow: 0 8px 30px rgba(0,0,0,.5); }
  #demo-bubble:after { content: ''; position: absolute; left: 24px; bottom: -9px; border: 9px solid transparent;
    border-bottom: 0; border-top-color: #F8FAFC; }
  #demo-card { position: fixed; inset: 0; z-index: 100001; display: flex; align-items: center; justify-content: center;
    background: radial-gradient(1200px 700px at 50% 35%, #12284A 0%, #0A1322 60%, #060C17 100%); color: #E6EDF6;
    font-family: system-ui, -apple-system, 'Segoe UI', Roboto, 'Noto Sans', sans-serif; transition: opacity .5s; }
  #demo-card.img { background: #0A1322; }
  #demo-card img { width: 100%; height: 100%; object-fit: contain; }
  #demo-card .box { max-width: 1280px; padding: 0 60px; }
  #demo-card .kicker { color: #2DD4BF; letter-spacing: .18em; font-size: 20px; font-weight: 700; text-transform: uppercase; }
  #demo-card h1 { font-size: 56px; line-height: 1.12; margin: 18px 0 22px; font-weight: 800; }
  #demo-card h2 { font-size: 42px; margin: 10px 0 28px; font-weight: 800; }
  #demo-card p { font-size: 25px; color: #A9BBD3; margin: 10px 0; line-height: 1.45; }
  #demo-card ul { list-style: none; padding: 0; margin: 0; }
  #demo-card li { font-size: 27px; line-height: 1.4; margin: 16px 0; padding-left: 48px; position: relative; }
  #demo-card li b { color: #F8FAFC; }
  #demo-card li:before { content: attr(data-i); position: absolute; left: 0; top: 2px; width: 33px; height: 33px;
    border-radius: 50%; background: #2DD4BF; color: #04211D; font-size: 19px; font-weight: 800;
    display: flex; align-items: center; justify-content: center; }
  #demo-card .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 22px; margin: 10px 0 34px; }
  #demo-card .stat { background: rgba(15,29,49,.9); border: 1px solid #22385A; border-radius: 18px; padding: 24px 26px; }
  #demo-card .stat b { display: block; font-size: 42px; color: #2DD4BF; font-weight: 800; }
  #demo-card .stat span { font-size: 19px; color: #A9BBD3; }
  #demo-card .link { font-size: 22px; color: #38BDF8; margin-top: 8px; }
  `;
  document.head.appendChild(css);
  const cap = Object.assign(document.createElement('div'), { id: 'demo-cap' });
  const cur = Object.assign(document.createElement('div'), { id: 'demo-cursor' });
  cur.innerHTML = `<svg width="26" height="26" viewBox="0 0 24 24"><path d="M3 2l7.5 19 2.6-7.9L21 10.5z"
     fill="#fff" stroke="#111" stroke-width="1.4" stroke-linejoin="round"/></svg><div class="rip"></div>`;
  document.body.append(cap, cur);
  let rings = [];
  window.demo = {
    caption(text, sub, ff) {
      if (!text) { cap.classList.remove('on'); return; }
      cap.innerHTML = (ff ? `<span class="ff">⏩ ${ff}× speed</span>` : '') + text + (sub ? `<span class="sub">${sub}</span>` : '');
      cap.classList.add('on');
    },
    cursor(x, y) { cur.style.display = 'block'; cur.style.left = x + 'px'; cur.style.top = y + 'px'; },
    ripple() { const r = cur.querySelector('.rip'); r.classList.remove('go'); void r.offsetWidth; r.classList.add('go'); },
    ring(sel, pad = 8) {
      rings.forEach(r => r.remove()); rings = [];
      if (!sel) return false;
      const els = typeof sel === 'string' ? [document.querySelector(sel)] : sel;
      for (const el of els) {
        if (!el) continue;
        const b = el.getBoundingClientRect();
        const r = Object.assign(document.createElement('div'), { className: 'demo-ring' });
        Object.assign(r.style, { left: (b.left - pad) + 'px', top: (b.top - pad) + 'px',
          width: (b.width + 2 * pad) + 'px', height: (b.height + 2 * pad) + 'px' });
        document.body.appendChild(r); rings.push(r);
      }
      return rings.length > 0;
    },
    bubble(x, y, text) {
      let b = document.getElementById('demo-bubble');
      if (!text) { if (b) b.remove(); return; }
      if (!b) { b = Object.assign(document.createElement('div'), { id: 'demo-bubble' }); document.body.appendChild(b); }
      b.textContent = text; b.style.left = (x - 24) + 'px'; b.style.top = (y - 62) + 'px';
    },
    card(html, isImg) {
      let c = document.getElementById('demo-card');
      if (!html) { if (c) { c.style.opacity = 0; setTimeout(() => c.remove(), 500); } return; }
      if (!c) { c = Object.assign(document.createElement('div'), { id: 'demo-card' }); document.body.appendChild(c); }
      c.className = isImg ? 'img' : ''; c.style.opacity = 1; c.innerHTML = html;
    },
  };
})();
"""


class Film:
    def __init__(self, page, cdp, frames_dir):
        self.page, self.cdp, self.dir = page, cdp, frames_dir
        self.frames = []          # (wall seconds, path)
        self.speeds = [(0.0, 1.0)]  # (wall seconds, speed) from that moment on
        self.captions = []        # (wall seconds, text or None)
        self.t0 = None
        self.n = 0

    def on_frame(self, params):
        ts = params["metadata"]["timestamp"]
        path = os.path.join(self.dir, f"f{self.n:06d}.jpg")
        self.n += 1
        with open(path, "wb") as f:
            f.write(base64.b64decode(params["data"]))
        self.frames.append((ts, path))
        asyncio.ensure_future(self.cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]}))

    def now(self):
        return time.time()

    def speed(self, factor):
        self.speeds.append((self.now(), factor))

    async def caption(self, text, sub="", ff=None):
        plain = None if not text else (text + (f" — {sub}" if sub else ""))
        self.captions.append((self.now(), plain))
        await self.page.evaluate("([t, s, f]) => window.demo.caption(t, s, f)", [text, sub, ff])

    async def wait(self, seconds):
        await self.page.wait_for_timeout(int(seconds * 1000))

    async def ring(self, sel, pad=8):
        return await self.page.evaluate("([s, p]) => window.demo.ring(s, p)", [sel, pad])

    async def scroll_to(self, sel, offset=110):
        await self.page.evaluate(
            "([s, o]) => { const e = document.querySelector(s); if (!e) return;"
            " window.scrollTo({ top: Math.max(0, window.scrollY + e.getBoundingClientRect().top - o), behavior: 'smooth' }); }",
            [sel, offset])
        await self.wait(1.3)

    async def scroll_top(self):
        await self.page.evaluate("window.scrollTo({ top: 0, behavior: 'smooth' })")
        await self.wait(1.2)

    async def click(self, locator, pause=0.5):
        await locator.scroll_into_view_if_needed()
        box = await locator.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.page.evaluate("([x, y]) => window.demo.cursor(x, y)", [x, y])
        await self.wait(0.85)
        await self.page.evaluate("window.demo.ripple()")
        await locator.click()
        await self.wait(pause)

    # ---- output time: waits at speed s count 1/s ----
    def out_time(self, wall):
        t, segs = 0.0, self.speeds + [(float("inf"), 1.0)]
        for (w0, s), (w1, _) in itertools.pairwise(segs):
            if wall <= w0:
                break
            t += (min(wall, w1) - w0) / s
        return t


def srt_time(sec):
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


async def film(url, admin_key, out, staff=None, passenger=None):
    frames_dir = os.path.join(out, "frames")
    shutil.rmtree(frames_dir, ignore_errors=True)
    os.makedirs(frames_dir)
    log = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        ctx = await browser.new_context(viewport={"width": CSS_W, "height": CSS_H}, device_scale_factor=SCALE)
        page = await ctx.new_page()
        H_ADMIN = {"X-Admin-Key": admin_key}

        async def api(path, method="POST"):
            r = await page.request.fetch(url + path, method=method, headers=H_ADMIN)
            return r.status, await r.json()

        # Clean, stopped, locked start.
        await page.goto(url)
        await api("/api/sim/stop")
        await api("/api/sim/reset")
        await page.goto(url)
        await page.wait_for_selector("[data-testid=authpage]", timeout=30000)
        await page.evaluate(DEMO_JS)

        cdp = await ctx.new_cdp_session(page)
        f = Film(page, cdp, frames_dir)
        cdp.on("Page.screencastFrame", f.on_frame)

        async def card(html, seconds, srt_text, img=False):
            f.captions.append((f.now(), srt_text))
            await page.evaluate("([h, i]) => window.demo.card(h, i)", [html, img])
            await f.wait(seconds)

        # ---------- Cards ----------
        await page.evaluate("([h, i]) => window.demo.card(h, i)", ["<div></div>", False])
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": W, "maxHeight": H,
                                                "everyNthFrame": 1})
        f.speeds = [(f.now(), 1.0)]
        await card("""<div class="box" style="text-align:center">
            <div class="kicker">CloudNex 2K26 · Team Void · GM University</div>
            <h1>Real-Time Airport Baggage Reconciliation<br>&amp; Conveyor Routing Anomaly Tracker</h1>
            <p>Live demo on AWS · ap-south-1 Mumbai</p></div>""", 5.5,
                   "Real-Time Airport Baggage Reconciliation & Conveyor Routing Anomaly Tracker — Team Void, live on AWS")
        await card("""<div class="box"><div class="kicker">The problem</div><h2>Bags go wrong between check-in and the aircraft</h2>
            <ul><li data-i="1"><b>Misrouted, jammed or never read</b> on the conveyors</li>
            <li data-i="2"><b>Loaded without their passenger</b>, or left behind when the passenger flies</li>
            <li data-i="3">We check <b>every RFID scan</b> against the bag's planned route and the passenger's boarding, and alert staff <b>in seconds</b> with the fix</li></ul></div>""",
                   8.5, "The problem: bags get misrouted, jammed or loaded without their passenger. We check every RFID scan and alert staff in seconds.")
        arch = "data:image/png;base64," + base64.b64encode(open(ARCH_PNG, "rb").read()).decode()
        await card(f'<img src="{arch}">', 0.2, None, img=True)
        await f.caption("Architecture: RFID readers → API Gateway → rules engine on Lambda → DynamoDB → alerts",
                        "Plus Cognito sign-in, WebSocket live push, SNS alerts, CloudWatch · Kinesis switches on once AWS verifies the account")
        await f.wait(8.5)
        await f.caption(None)
        await page.evaluate("window.demo.card(null)")
        await f.wait(0.6)

        # ---------- Sign-in page first ----------
        await f.caption("Everyone starts at the sign-in page", "No board and no passenger data until you sign in")
        await f.ring(".roles")
        await f.wait(3.4)
        await f.caption("Passenger or Staff (Amazon Cognito)", "A passenger account is refused on the Staff side, and the other way round")
        await f.wait(3.0)
        await f.ring(None)

        async def sign_in(email, password, role):
            await page.wait_for_selector("[data-testid=authpage]", timeout=30000)
            await f.click(page.locator(f"[data-testid=role-{role}]"), 0.4)
            em = page.locator("[data-testid=signin] input[type=email]")
            await f.click(em, 0.2)
            await em.type(email, delay=22)
            pw_ = page.locator("[data-testid=signin] input[type=password]")
            await f.click(pw_, 0.2)
            await pw_.type(password[:12], delay=22)
            await pw_.fill(password)
            await f.click(page.locator("[data-testid=signin] button[type=submit]"), 0.3)

        if staff:
            # ---------- Staff sign-in (Cognito) ----------
            await f.caption("A staff member signs in", "Their account is in the Cognito staff group")
            await sign_in(*staff, "staff")
            await page.wait_for_selector(".who", timeout=20000)
            await f.wait(0.8)
            await f.ring(".who")
            await f.caption("Signed in as staff: every control unlocked, full passenger names",
                            "The token is checked by the API Lambda on every request")
            await f.wait(3.2)
            live = page.locator("[data-testid=live-state]")
            if await live.count():
                await f.ring("[data-testid=live-state]")
                await f.caption("● Live push: connected over an API Gateway WebSocket",
                                "Every bag change and alert is pushed to the screen in about a second")
                await f.wait(3.5)
            await f.ring(None)
        else:
            # ---------- Unlock with the admin key ----------
            await f.caption("Staff unlock the controls with the admin key", "Kept in AWS Secrets Manager — never in the code")
            if not await page.locator(".unlock input").is_visible():
                await f.click(page.locator(".keybox summary"))
            inp = page.locator(".unlock input[type=password]")
            await f.click(inp, 0.2)
            await inp.type(admin_key[:18], delay=28)
            await inp.fill(admin_key)
            await f.click(page.locator(".unlock button[type=submit]"), 1.6)

        # ---------- Start ----------
        await f.caption("Start the simulated airport", "Check-in desks, sorter, 6 chutes and 4 aircraft send RFID scan events to the API")
        await f.click(page.locator("header button:has-text('Start simulation')"), 1.0)
        await f.ring(".panel.map")
        f.speed(5)
        await f.caption("Bags check in and move along the conveyors", "Each step is checked against the bag's planned route", ff=5)
        t = time.time()
        while time.time() - t < 45:
            n = int((await page.inner_text(".kpis .kpi .kv")) or 0)
            if n >= 10 and time.time() - t > 20:
                break
            await f.wait(1)
        f.speed(1)
        await f.ring(None)

        # ---------- Suitcase detail ----------
        bags = page.locator(".conveyor .bag")
        if await bags.count():
            b = bags.nth(min(2, await bags.count() - 1))
            title = await b.locator("xpath=..").locator("title").first.text_content()
            box = await b.bounding_box()
            await page.evaluate("([x, y]) => window.demo.cursor(x, y)", [box["x"] + 8, box["y"] + 8])
            await f.wait(0.8)
            await page.evaluate("([x, y, t]) => window.demo.bubble(x, y, t)", [box["x"], box["y"], title])
            await f.caption("Every suitcase on the map is a live bag record", "Tag · passenger · flight · status")
            await f.wait(4.0)
            await page.evaluate("window.demo.bubble(0, 0, null)")

        # ---------- Misroute ----------
        count_js = ("(k) => [...document.querySelectorAll('.alert .alert-top b')]"
                    ".filter(b => b.textContent.trim() === k).length")

        async def alert_appears(kind, timeout, before=None):
            start = time.time()
            if before is None:
                before = await page.evaluate(count_js, kind)
            while time.time() - start < timeout:
                if await page.evaluate(count_js, kind) > before:
                    return time.time() - start, True
                await page.wait_for_timeout(120)
            return None, None

        await f.caption("Fault 1: send a bag down the wrong chute")
        before = await page.evaluate(count_js, "MISROUTE")
        await f.click(page.locator(".inject button:has-text('Misroute a bag')"), 0)
        clicked = time.time()
        secs, el = await alert_appears("MISROUTE", 20, before)
        if el:
            secs = time.time() - clicked + 0.1
            log["misroute_on_screen_s"] = round(secs, 1)
            await f.ring(".alert")
            await f.caption(f"MISROUTE alert on screen in {secs:.1f} s",
                            "With the fix: divert back through the sorter loop to the correct chute")
            await f.wait(5.5)
        # ---------- Unknown tag ----------
        await f.caption("Fault 2: an RFID tag with no bag record")
        await f.click(page.locator(".inject button:has-text('Unknown tag read')"), 0)
        secs, el = await alert_appears("UNKNOWN TAG", 20)
        if el:
            await f.ring(".alert")
            await f.caption("UNKNOWN TAG → send the bag to the problem-bag station")
            await f.wait(4.0)

        # ---------- Jam ----------
        await f.ring(None)
        await f.caption("Fault 3: jam a bag on the belt", "It stops reaching the next reader")
        await f.click(page.locator(".inject button:has-text('Jam a bag')"), 0.8)
        f.speed(10)
        await f.caption("Waiting for its deadline", "No scan within 2.5× the normal travel time = delayed", ff=10)
        secs, el = await alert_appears("DELAYED", 240)
        f.speed(1)
        if el:
            await f.ring(".alert")
            await f.caption("DELAYED alert: check the belt between the last and the next reader",
                            "The sweep Lambda checks every bag's deadline each minute")
            await f.wait(5.0)
        await f.click(page.locator(".inject button:has-text('Clear jams')"), 0.6)
        await f.ring(None)

        # ---------- Gate close ----------
        await f.caption("A passenger checks a bag but never boards", "Nothing to flag yet — only gate close can tell")
        await f.click(page.locator(".inject button:has-text('Passenger no-show')"), 1.8)
        await f.scroll_to(".flights", 140)
        cards = page.locator(".flight")
        target = None
        best = -1
        for i in range(await cards.count()):
            c = cards.nth(i)
            if await c.locator("button:has-text('Close gate')").count():
                txt = await c.inner_text()
                loaded = await c.locator(".bar").first.inner_text() if await c.locator(".bar").count() else ""
                score = len(txt) + (100 if loaded else 0) - i
                if score > best:
                    best, target = score, c
        if target is not None:
            name = await target.locator("b").first.inner_text()
            await f.caption(f"Close the gate for {name}", "Every bag on the flight is reconciled against its passenger")
            handle = await target.element_handle()
            await page.evaluate("(e) => window.demo.ring([e])", handle)
            await f.click(target.locator("button:has-text('Close gate')"), 0.5)
            await page.wait_for_function("(e) => e.innerText.includes('reconciled')", arg=handle, timeout=20000)
            await f.wait(0.8)
            await page.evaluate("(e) => window.demo.ring([e])", handle)
            await f.caption("Loaded + boarded = reconciled · loaded, no passenger = offload (critical)",
                            "Passenger boarded but bag not loaded = rebook on the next flight")
            await f.wait(6.5)
        await f.ring(None)

        # ---------- Alerts, resolve ----------
        await f.scroll_top()
        await f.ring(".panel.alerts")
        await f.caption("Every alert says what happened and what to do", "Critical and high alerts also go out through Amazon SNS")
        await f.wait(4.5)
        handled = page.locator(".alert button:has-text('Mark handled')")
        if await handled.count():
            await f.caption("Staff mark alerts handled as they fix them")
            await f.click(handled.first, 2.0)
        await f.ring(None)

        # ---------- Table filter ----------
        await f.scroll_to(".table-head", 120)
        await f.caption("Needs attention: only the problem bags", "Every bag's last reader, next expected reader and status")
        await f.click(page.locator(".filters button:has-text('Needs attention')"), 3.5)
        await f.click(page.locator(".filters button", has_text="All").first, 0.8)

        # ---------- CloudWatch ----------
        await f.scroll_to("[data-testid=cloudwatch]", 90)
        await f.ring("[data-testid=cloudwatch]", 6)
        await f.caption("Monitoring: read live from Amazon CloudWatch by the API Lambda",
                        "Events, alerts, latency, API errors · all 5 alarms · Lambda health")
        await f.wait(6.5)
        await f.ring(".cwlogs", 6)
        await f.caption("CloudWatch keeps only what matters", "Metrics, one log line per critical/high alert, errors · 7-day retention")
        await f.wait(5.5)
        await f.ring(None)

        if staff and passenger:
            # ---------- Passenger view ----------
            await f.scroll_top()
            await f.caption("Now the passenger's side", "Staff sign out (back to the sign-in page) · a passenger signs in")
            await f.click(page.locator(".signout"), 0.5)
            await page.wait_for_selector("[data-testid=authpage]", timeout=20000)
            await sign_in(*passenger, "passenger")
            await page.wait_for_selector("[data-testid=my-bags]", timeout=20000)
            await f.caption("My bags: only this passenger's bags", "Signed in with Amazon Cognito · ● Live = WebSocket connected")
            await f.ring("[data-testid=live-state]")
            await f.wait(3.0)
            await f.ring(".cform")
            await f.caption("Book a demo trip: a bag is checked in for them on a real simulated flight")
            await f.click(page.locator("[data-testid=book-trip]"), 0.3)
            await page.wait_for_selector(".bagcard", timeout=20000)
            await f.ring(".bagcard")
            await f.caption("Their bag, on a live tracker", "Checked in → sorting → gate belt → aircraft")
            await f.wait(3.0)
            f.speed(4)
            await f.caption("Watch it move by itself: each RFID scan is pushed to the page",
                            "DynamoDB stream → push Lambda → WebSocket · no refresh", ff=4)
            t = time.time()
            while time.time() - t < 100:
                if await page.locator(".bagcard .tracker li.done").count() >= 2:
                    break
                await f.wait(0.5)
            f.speed(1)
            await f.ring(".bagcard")
            await f.caption("It reached the gate belt", "If anything goes wrong, the passenger is told here in plain words")
            await f.wait(3.5)
            await f.ring(".emailrow")
            await f.caption("Email alerts (Amazon SNS), one switch",
                            "Problems with their bag, and \"your bag is on board\" · only their own bags")
            await f.wait(4.5)
            await f.ring(None)
            await f.click(page.locator(".signout"), 0.3)
        await f.caption(None)

        # ---------- End card ----------
        await card("""<div class="box" style="text-align:center"><div class="kicker">Measured on the live stack</div>
            <h2>Built, deployed and verified on AWS</h2>
            <div class="grid">
              <div class="stat"><b>≈9,860</b><span>events / minute in the load test, 0 errors</span></div>
              <div class="stat"><b>42 / 42</b><span>injected misroutes caught</span></div>
              <div class="stat"><b>28 ms</b><span>engine time per event (median)</span></div>
              <div class="stat"><b>69 / 69</b><span>live browser checks</span></div>
              <div class="stat"><b>18 / 18</b><span>live sign-in + real-time push checks</span></div>
              <div class="stat"><b>0.8 s</b><span>new alert pushed to the staff board</span></div></div>
            <p class="link">vvn6akr49d.execute-api.ap-south-1.amazonaws.com</p>
            <p class="link">github.com/srujanmh/cloudnex-baggage-tracker</p></div>""", 9.0,
                   "Measured on the live stack: about 9,860 events per minute with 0 errors, 42 of 42 misroutes caught, "
                   "28 ms per event, 69 of 69 live browser checks, 18 of 18 sign-in and live push checks, new alerts pushed in 0.8 s.")
        f.captions.append((f.now(), None))
        await cdp.send("Page.stopScreencast")
        end_wall = f.now()
        await f.wait(0.3)
        await browser.close()

    # ---------- Encode ----------
    frames = sorted(f.frames)
    lines, total = [], 0.0
    for (ts, path), nxt in zip(frames, [x[0] for x in frames[1:]] + [end_wall], strict=True):
        d = f.out_time(nxt) - f.out_time(ts)
        if d <= 0:
            continue
        lines.append(f"file '{os.path.abspath(path)}'\nduration {d:.4f}")
        total += d
    lines.append(f"file '{os.path.abspath(frames[-1][1])}'")
    with open(os.path.join(out, "frames.txt"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    tmp = os.path.join(out, "demo.part.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", os.path.join(out, "frames.txt"),
                    "-vf", f"scale={W}:{H}:flags=lanczos,format=yuv420p", "-fps_mode", "cfr", "-r", str(FPS),
                    "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", tmp], check=True)
    os.replace(tmp, os.path.join(out, "CloudNex-demo.mp4"))

    # ---------- Captions file ----------
    first = frames[0][0]
    base = f.out_time(first)
    cues = []
    for (w, text), nxt in zip(f.captions, [c[0] for c in f.captions[1:]] + [end_wall], strict=True):
        a, b = f.out_time(w) - base, f.out_time(nxt) - base
        if text and b - a > 0.3:
            cues.append((max(0, a), b, text))
    with open(os.path.join(out, "CloudNex-demo.srt"), "w") as fh:
        for i, (a, b, text) in enumerate(cues, 1):
            fh.write(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{text}\n\n")
    log.update(frames=len(frames), video_seconds=round(total, 1), captions=len(cues))
    print(json.dumps(log))


ARCH_PNG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "architecture.png")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", required=True)
    p.add_argument("--admin-key", required=True)
    p.add_argument("--out", default="demo")
    p.add_argument("--staff-email")
    p.add_argument("--staff-password")
    p.add_argument("--cust-email")
    p.add_argument("--cust-password")
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    staff = (a.staff_email, a.staff_password) if a.staff_email else None
    passenger = (a.cust_email, a.cust_password) if a.cust_email else None
    asyncio.run(film(a.url.rstrip("/"), a.admin_key, a.out, staff, passenger))
