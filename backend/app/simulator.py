"""Airport edge simulator (demo only).

Produces the events RFID readers, gate scanners and the airline DCS would send.
It runs server-side: a scheduled Lambda (or a background task locally) calls
step() every few seconds while the simulation is switched on, so the number of
people watching the dashboard has no effect on it. A lock guarantees one runner
at a time, and the simulation switches itself off after SIM_AUTO_STOP_MINUTES.

Bookkeeping lives in one versioned SIM#state record. step() commits its state
BEFORE publishing events, so a lost race (ConflictError) publishes nothing.
"""
import random
import time
import uuid

from . import config as C
from . import engine
from .store import ConflictError, get_store
from .transport import notify, now_ms, publish_events

NAMES = ["Aarav Shah", "Diya Nair", "Rohan Iyer", "Ananya Rao", "Kabir Menon", "Isha Patel", "Vihaan Gupta",
         "Meera Pillai", "Arjun Reddy", "Saanvi Joshi", "Aditya Kulkarni", "Kavya Hegde", "Reyansh Das",
         "Tara Bhat", "Nikhil Verma", "Pooja Shetty", "Rahul Sinha", "Neha Kapoor", "Varun Desai", "Sneha Kamath"]
BAGS_PER_FLIGHT = 14
MISROUTE_P = 0.05
NO_SHOW_P = 0.07


def _fresh_state(now, running=False):
    return {"seq": 0, "bags": {}, "pax": {}, "started": now, "running": running,
            "stop_at": now + C.SIM_AUTO_STOP_MINUTES * 60_000 if running else 0}


def state():
    return get_store().get_sim("state")


def status():
    st = state() or {}
    running = bool(st.get("running")) and st.get("stop_at", 0) > now_ms()
    return {"running": running, "stop_at": st.get("stop_at") if running else None}


def reset(running=None):
    """Wipe all data and seed a fresh day of flights. Keeps the on/off switch unless told otherwise."""
    store, now = get_store(), now_ms()
    keep_running = status()["running"] if running is None else running
    store.reset()
    for f in C.FLIGHTS:
        store.put_flight({"flight_id": f["flight_id"], "dest": f["dest"], "chute": f["chute"],
                          "departure": now + f["departure_in"] * 1000, "status": "OPEN"})
    store.put_sim("state", _fresh_state(now, keep_running))
    return {"ok": True, "flights": len(C.FLIGHTS), "running": keep_running}


def _update_state(mutate, retries=5):
    """Read-modify-write the sim state with optimistic locking."""
    store = get_store()
    for _ in range(retries):
        st = store.get_sim("state") or _fresh_state(now_ms())
        result = mutate(st)
        try:
            store.put_sim("state", st)
            return result
        except ConflictError:
            continue
    raise ConflictError()


def start():
    def m(st):
        st["running"] = True
        st["stop_at"] = now_ms() + C.SIM_AUTO_STOP_MINUTES * 60_000
        return {"ok": True, "running": True, "stop_at": st["stop_at"]}
    if not get_store().list_flights():
        reset(running=True)
        return {"ok": True, "running": True, "stop_at": status()["stop_at"]}
    return _update_state(m)


def stop():
    def m(st):
        st["running"] = False
        return {"ok": True, "running": False}
    return _update_state(m)


def _step_time(reader):
    return int(C.STEP_SECONDS[C.step_kind(reader)] * random.uniform(0.5, 1.0) * 1000)


def step():
    """Advance the simulated airport once. Safe to call concurrently (one wins)."""
    store, now = get_store(), now_ms()
    st = store.get_sim("state")
    if not st or not store.list_flights():
        reset()
        st = store.get_sim("state")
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
            events.append({"type": "BAG_CHECKED", "ts": now, "tag_id": tag, "passenger_id": pid,
                           "passenger_name": random.choice(NAMES), "flight_id": f["flight_id"],
                           "reader_id": random.choice(C.CHECKIN_READERS)})
            st["bags"][tag] = {"next_at": now + _step_time(C.SORTER), "sent_ts": now}
            st["pax"][pid] = {"board_at": f["departure"] - random.randint(15, C.BOARDING_WINDOW) * 1000,
                              "flight_id": f["flight_id"], "no_show": random.random() < NO_SHOW_P,
                              "boarded": False}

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
        wrong = target.startswith("MU-") and target != b["next_reader"]
        plan["next_at"] = now + _step_time(C.SORTER if wrong else target)

    # 3. Gates: passengers board.
    for pid, p in st["pax"].items():
        if not p["boarded"] and not p["no_show"] and now >= p["board_at"]:
            events.append({"type": "BOARDED", "ts": now, "passenger_id": pid, "flight_id": p["flight_id"]})
            p["boarded"] = True

    # 4. Departure: close flights and reconcile.
    for f in flights:
        if f["status"] == "OPEN" and now >= f["departure"]:
            events.append({"type": "FLIGHT_CLOSE", "ts": now, "flight_id": f["flight_id"]})

    # 5. A finished day starts over so a long demo never runs dry.
    if flights and all(f["status"] == "CLOSED" for f in flights) and \
            now > max(f.get("closed_at", 0) for f in flights) + 30_000:
        reset()
        return {"events": 0, "alerts": 0, "new_day": True}

    try:
        store.put_sim("state", st)  # commit first: a lost race publishes nothing
    except ConflictError:
        return {"events": 0, "alerts": 0, "skipped": "concurrent step"}
    alerts = publish_events(events)
    swept = engine.sweep(store, now)
    notify(swept)
    return {"events": len(events), "alerts": len(alerts) + len(swept)}


def run_for(seconds):
    """Run steps for up to `seconds` while the simulation is on. One runner at a time."""
    store, owner = get_store(), uuid.uuid4().hex
    deadline = time.time() + seconds
    if not store.acquire_lock("sim", owner, int(seconds * 1000) + 5000, now_ms()):
        return {"ran": 0, "reason": "another runner holds the lock"}
    steps = 0
    try:
        while time.time() < deadline:
            st = state() or {}
            if not st.get("running"):
                break
            if st.get("stop_at", 0) <= now_ms():
                stop()
                break
            step()
            steps += 1
            time.sleep(max(0.0, min(C.SIM_STEP_SECONDS, deadline - time.time())))
        return {"ran": steps}
    finally:
        store.release_lock("sim", owner)


def inject(kind, flight_id=None):
    store, now = get_store(), now_ms()
    moving = [b for b in store.list_bags() if b["status"] in engine.IN_TRANSIT and b.get("next_reader")]
    if kind == "misroute":
        cands = [b for b in moving if b["next_reader"].startswith("MU-")] or moving
        if not cands:
            return {"ok": False, "reason": "no bag in transit right now"}
        b = random.choice(cands)
        chute = b["route"][-2]
        wrong = random.choice([c for c in C.CHUTES if c != chute])

        def m(st):
            if b["tag_id"] in st["bags"]:
                st["bags"][b["tag_id"]].update(sent_ts=now, next_at=now + _step_time(C.SORTER))
        _update_state(m)
        publish_events([{"type": "SCAN", "ts": now, "tag_id": b["tag_id"], "reader_id": wrong}])
        return {"ok": True, "tag_id": b["tag_id"], "reader": wrong}
    if kind == "jam":
        if not moving:
            return {"ok": False, "reason": "no bag in transit right now"}
        b = random.choice(moving)
        _update_state(lambda st: st["bags"].setdefault(b["tag_id"], {"next_at": now, "sent_ts": 0}).update(stall=True))
        return {"ok": True, "tag_id": b["tag_id"], "stuck_after": b["location"]}
    if kind == "clear_jams":
        def m(st):
            for p in st["bags"].values():
                p.pop("stall", None)
        _update_state(m)
        return {"ok": True}
    if kind == "no_show":
        def m(st):
            cands = [pid for pid, p in st["pax"].items() if not p["boarded"] and not p["no_show"] and not p.get("customer")
                     and (not flight_id or p["flight_id"] == flight_id)]
            if not cands:
                return None
            pid = random.choice(cands)
            st["pax"][pid]["no_show"] = True
            return pid
        pid = _update_state(m)
        if not pid:
            return {"ok": False, "reason": "no passenger left to board"}
        return {"ok": True, "passenger_id": pid}
    if kind == "unknown_tag":
        tag = f"0099{random.randint(0, 999999):06d}"
        publish_events([{"type": "SCAN", "ts": now, "tag_id": tag, "reader_id": C.SORTER}])
        return {"ok": True, "tag_id": tag}
    if kind == "close_flight" and flight_id:
        f = store.get_flight(flight_id)
        if not f:
            return {"ok": False, "reason": f"unknown flight {flight_id}"}
        if f.get("status") == "CLOSED":
            return {"ok": False, "reason": f"{flight_id} is already closed"}
        publish_events([{"type": "FLIGHT_CLOSE", "ts": now, "flight_id": flight_id}])
        return {"ok": True, "flight_id": flight_id}
    return {"ok": False, "reason": f"unknown injection {kind}"}


def book_trip(flight_id, name, owner_sub):
    """A signed-in customer books a demo trip: one bag checked in now for them on
    flight_id. The simulator then moves it and boards them like any other passenger."""
    store, now = get_store(), now_ms()
    f = store.get_flight(flight_id)
    if not f:
        return {"ok": False, "reason": f"unknown flight {flight_id}"}
    if f["status"] != "OPEN" or now > f["departure"] - (C.BOARDING_WINDOW + 30) * 1000:
        return {"ok": False, "reason": f"bag drop for {flight_id} has closed, pick a later flight"}

    def m(st):
        st["seq"] += 1
        tag, pid = f"0098{st['seq']:06d}", f"P{st['seq']:05d}"
        st["bags"][tag] = {"next_at": now + _step_time(C.SORTER), "sent_ts": now}
        st["pax"][pid] = {"board_at": f["departure"] - random.randint(15, C.BOARDING_WINDOW) * 1000,
                          "flight_id": flight_id, "no_show": False, "boarded": False, "customer": True}
        return tag, pid
    tag, pid = _update_state(m)
    store.put_passenger({"passenger_id": pid, "name": name, "flight_id": flight_id, "boarded": False,
                         "owner_sub": owner_sub})
    publish_events([{"type": "BAG_CHECKED", "ts": now, "tag_id": tag, "passenger_id": pid,
                     "passenger_name": name, "flight_id": flight_id, "reader_id": random.choice(C.CHECKIN_READERS)}])
    return {"ok": True, "tag_id": tag, "passenger_id": pid, "flight_id": flight_id,
            "moving": status()["running"]}


def bag_drop_open(flight, now=None):
    now = now or now_ms()
    return flight["status"] == "OPEN" and now <= flight["departure"] - (C.BOARDING_WINDOW + 30) * 1000
