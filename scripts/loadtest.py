#!/usr/bin/env python3
"""Load test for the ingestion API (standard library only).

Sends complete bag journeys (check-in -> sorter -> chute -> aircraft) at a target
rate and measures what the edge sees: request latency, throughput, errors, and
how many injected misroutes came back as MISROUTE alerts in the same response.

Every batch holds whole journeys, so per-bag order is kept even with parallel
requests. Usage:
  python scripts/loadtest.py --api https://... --key <ingest key> --rate 10000 --seconds 60
"""
import argparse
import json
import random
import statistics
import string
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def get(api, path):
    with urllib.request.urlopen(f"{api}{path}", timeout=30) as r:
        return json.loads(r.read())


def post(api, path, body, headers):
    req = urllib.request.Request(f"{api}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def journey(tag, flight, misroute):
    pid = "LP" + tag[2:]
    ev = [{"type": "BAG_CHECKED", "tag_id": tag, "passenger_id": pid, "passenger_name": "Load Test",
           "flight_id": flight["flight_id"], "reader_id": random.choice(["CHK-1", "CHK-2", "CHK-3"])},
          {"type": "SCAN", "tag_id": tag, "reader_id": "SORT-A"}]
    if misroute:
        wrong = random.choice([c for c in ["MU-01", "MU-02", "MU-03", "MU-04", "MU-05", "MU-06"] if c != flight["chute"]])
        ev += [{"type": "SCAN", "tag_id": tag, "reader_id": wrong}, {"type": "SCAN", "tag_id": tag, "reader_id": "SORT-A"}]
    ev += [{"type": "SCAN", "tag_id": tag, "reader_id": flight["chute"]},
           {"type": "SCAN", "tag_id": tag, "reader_id": f"LOAD-{flight['flight_id']}"}]
    return ev


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--api", required=True)
    p.add_argument("--key", required=True, help="ingest key (X-Api-Key)")
    p.add_argument("--rate", type=int, default=10000, help="target events per minute")
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--batch", type=int, default=60, help="events per request (whole journeys)")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--misroute", type=float, default=0.02)
    p.add_argument("--summary", help="write a markdown summary to this file")
    a = p.parse_args()
    api, headers = a.api.rstrip("/"), {"X-Api-Key": a.key}

    flights = [f for f in get(api, "/api/dashboard")["flights"] if f["status"] == "OPEN"]
    if not flights:
        sys.exit("no open flights: reset the simulation day first")
    run = "".join(random.choices(string.ascii_uppercase, k=3))

    lat, errors, sent, alerts, injected = [], [], 0, 0, 0
    lock = threading.Lock()

    def send(batch, expected_misroutes):
        nonlocal sent, alerts
        t = time.perf_counter()
        try:
            r = post(api, "/api/events", batch, headers)
            ms = (time.perf_counter() - t) * 1000
            with lock:
                lat.append(ms)
                sent += r["accepted"]
                alerts += sum(x["type"] == "MISROUTE" for x in r["alerts"])
        except urllib.error.HTTPError as e:
            with lock:
                errors.append(f"HTTP {e.code}")
        except Exception as e:
            with lock:
                errors.append(type(e).__name__)

    interval = a.batch / (a.rate / 60.0)  # seconds between batches to hit the target rate
    start, n, futures = time.time(), 0, []
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        while time.time() - start < a.seconds:
            batch, mis = [], 0
            while len(batch) < a.batch:
                n += 1
                m = random.random() < a.misroute
                mis += m
                batch += journey(f"LT{run}{n:07d}", random.choice(flights), m)
            injected += mis
            futures.append(pool.submit(send, batch, mis))
            next_at = start + len(futures) * interval
            time.sleep(max(0.0, next_at - time.time()))
        for f in futures:
            f.result()
    took = time.time() - start

    lat.sort()
    def pct(q):
        return round(lat[min(len(lat) - 1, int(q * len(lat)))]) if lat else None
    res = {
        "target_events_per_min": a.rate, "duration_s": round(took, 1), "events_accepted": sent,
        "achieved_events_per_min": round(sent / took * 60), "requests": len(lat) + len(errors),
        "errors": len(errors), "error_kinds": sorted(set(errors)),
        "batch_latency_ms": {"p50": pct(0.5), "p95": pct(0.95), "p99": pct(0.99), "max": round(lat[-1]) if lat else None},
        "per_event_latency_ms_p50": round(statistics.median(lat) / a.batch, 2) if lat else None,
        "misroutes_injected": injected, "misroute_alerts_returned": alerts,
    }
    print(json.dumps(res, indent=2))
    if a.summary:
        with open(a.summary, "w") as fh:
            fh.write("## Load test result\n\n| Metric | Value |\n| --- | --- |\n")
            fh.write(f"| Target rate | {a.rate:,} events/min for {a.seconds} s |\n")
            fh.write(f"| Achieved | **{res['achieved_events_per_min']:,} events/min** ({sent:,} events) |\n")
            fh.write(f"| Errors | {res['errors']} of {res['requests']} requests {res['error_kinds'] or ''} |\n")
            b = res["batch_latency_ms"]
            fh.write(f"| Scan-to-alert (whole {a.batch}-event request) | p50 {b['p50']} ms · p95 {b['p95']} ms · p99 {b['p99']} ms |\n")
            fh.write(f"| Misroutes injected / detected | {injected} / {alerts} |\n")
    if errors and len(errors) > 0.01 * max(1, len(lat)):
        sys.exit(1)


if __name__ == "__main__":
    main()
