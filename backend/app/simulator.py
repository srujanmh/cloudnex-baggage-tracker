"""Airport edge simulator.

Produces the events that RFID readers, gate scanners and the airline DCS would
send. Each call to step() advances the simulation using the wall clock, so it
works the same from the dashboard (every ~2 s), the CLI, or a scheduled Lambda.
Its bookkeeping lives in one SIM#state record so it is stateless between calls.
"""
import random

from . import config as C
from . import engine
from .store import get_store
from .transport import now_ms, publish_events, notify

NAMES = ["Aarav Shah", "Diya Nair", "Rohan Iyer", "Ananya Rao", "Kabir Menon", "Isha Patel", "Vihaan Gupta",
         "Meera Pillai", "Arjun Reddy", "Saanvi Joshi", "Aditya Kulkarni", "Kavya Hegde", "Reyansh Das",
         "Tara Bhat", "Nikhil Verma", "Pooja Shetty", "Rahul Sinha", "Neha Kapoor", "Varun Desai", "Sneha Kamath"]
BAGS_PER_FLIGHT = 14
MISROUTE_P = 0.05
NO_SHOW_P = 0.07


def _state(store):
    return store.get_sim("state") or {"seq": 0, "bags": {}, "pax": {}}


def reset():
    store, now = get_store(), now_ms()
    store.reset()
    for f in C.FLIGHTS:
        store.put_flight({"flight_id": f["flight_id"], "dest": f["dest"], "chute": f["chute"],
                          "departure": now + f["departure_in"] * 1000, "status": "OPEN"})
    store.put_sim("state", {"seq": 0, "bags": {}, "pax": {}, "started": now})
    return {"ok": True, "flights": len(C.FLIGHTS)}


def _step_time(reader):
    return int(C.STEP_SECONDS[C.step_kind(reader)] * random.uniform(0.5, 1.0) * 1000)


def step():
    store, now = get_store(), now_ms()
    st = _state(store)
    if "started" not in st:
        reset()
        st = _state(store)
    events = []
    flights = store.list_flights()
    bags = store.list_bags()
    per_flight = {}
    for b in bags:
        per_flight[b["flight_id"]] = per_flight.get(b["flight_id"], 0) + 1

    # 1. Check-in: new bags for flights whose bag drop is still open.
    for f in flights:
        if f["status"] != "OPEN" or now > f["departure"] - (C.BOARDING_WINDOW + 30) * 1000:
            continue
        if per_flight.get(f["flight_id"], 0) < BAGS_PER_FLIGHT and random.random() < 0.45:
            st["seq"] += 1
            tag = f"0098{st['seq']:06d}"
            pid = f"P{st['seq']:05d}"
            name = random.choice(NAMES)
            events.append({"type": "BAG_CHECKED", "ts": now, "tag_id": tag, "passenger_id": pid,
                           "passenger_name": name, "flight_id": f["flight_id"],
                           "reader_id": random.choice(C.CHECKIN_READERS)})
            st["bags"][tag] = {"next_at": now + _step_time(C.SORTER), "sent_ts": now}
            board_at = f["departure"] - random.randint(15, C.BOARDING_WINDOW) * 1000
            st["pax"][pid] = {"board_at": board_at, "flight_id": f["flight_id"],
                              "no_show": random.random() < NO_SHOW_P, "boarded": False}

    # 2. Conveyor: move bags that are due at their next reader.
    for b in bags:
        plan = st["bags"].get(b["tag_id"])
        if not plan or plan.get("stall") or not b.get("next_reader"):
            continue
        if b["status"] not in engine.IN_TRANSIT or b["last_scan"] < plan.get("sent_ts", 0):
            continue  # previous scan not processed yet
        if now < plan["next_at"]:
            continue
        target = b["next_reader"]
        if target.startswith("MU-") and b.get("reroutes", 0) == 0 and random.random() < MISROUTE_P:
            target = random.choice([c for c in C.CHUTES if c != target])
        events.append({"type": "SCAN", "ts": now, "tag_id": b["tag_id"], "reader_id": target})
        plan["sent_ts"] = now
        plan["next_at"] = now + _step_time(C.SORTER if target.startswith("MU-") and target != b["next_reader"] else target)

    # 3. Gates: passengers board.
    for pid, p in st["pax"].items():
        if not p["boarded"] and not p["no_show"] and now >= p["board_at"]:
            events.append({"type": "BOARDED", "ts": now, "passenger_id": pid, "flight_id": p["flight_id"]})
            p["boarded"] = True

    # 4. Departure: close flights and reconcile.
    for f in flights:
        if f["status"] == "OPEN" and now >= f["departure"]:
            events.append({"type": "FLIGHT_CLOSE", "ts": now, "flight_id": f["flight_id"]})

    store.put_sim("state", st)
    alerts = publish_events(events)
    swept = engine.sweep(store, now)
    notify(swept)
    return {"events": len(events), "alerts": len(alerts) + len(swept)}


def inject(kind, flight_id=None):
    store, now = get_store(), now_ms()
    st = _state(store)
    moving = [b for b in store.list_bags() if b["status"] in engine.IN_TRANSIT and b.get("next_reader")]
    if kind == "misroute":
        cands = [b for b in moving if b["next_reader"].startswith("MU-")] or moving
        if not cands:
            return {"ok": False, "reason": "no bag in transit"}
        b = random.choice(cands)
        chute = b["route"][-2]
        wrong = random.choice([c for c in C.CHUTES if c != chute])
        publish_events([{"type": "SCAN", "ts": now, "tag_id": b["tag_id"], "reader_id": wrong}])
        if b["tag_id"] in st["bags"]:
            st["bags"][b["tag_id"]].update(sent_ts=now, next_at=now + _step_time(C.SORTER))
        store.put_sim("state", st)
        return {"ok": True, "tag_id": b["tag_id"], "reader": wrong}
    if kind == "jam":
        if not moving:
            return {"ok": False, "reason": "no bag in transit"}
        b = random.choice(moving)
        st["bags"].setdefault(b["tag_id"], {"next_at": now, "sent_ts": 0})["stall"] = True
        store.put_sim("state", st)
        return {"ok": True, "tag_id": b["tag_id"], "stuck_after": b["location"]}
    if kind == "clear_jams":
        for p in st["bags"].values():
            p.pop("stall", None)
        store.put_sim("state", st)
        return {"ok": True}
    if kind == "no_show":
        cands = [pid for pid, p in st["pax"].items() if not p["boarded"] and not p["no_show"]
                 and (not flight_id or p["flight_id"] == flight_id)]
        if not cands:
            return {"ok": False, "reason": "no passenger left to board"}
        pid = random.choice(cands)
        st["pax"][pid]["no_show"] = True
        store.put_sim("state", st)
        return {"ok": True, "passenger_id": pid}
    if kind == "unknown_tag":
        tag = f"0099{random.randint(0, 999999):06d}"
        publish_events([{"type": "SCAN", "ts": now, "tag_id": tag, "reader_id": C.SORTER}])
        return {"ok": True, "tag_id": tag}
    if kind == "close_flight" and flight_id:
        publish_events([{"type": "FLIGHT_CLOSE", "ts": now, "flight_id": flight_id}])
        return {"ok": True, "flight_id": flight_id}
    return {"ok": False, "reason": f"unknown injection {kind}"}
