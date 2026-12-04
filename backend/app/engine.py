"""Reconciliation & routing rules engine.

Pure logic: it reads/writes through a Store and returns the alerts it raised.
The same code runs in-process (local mode) and inside the Kinesis-triggered
Lambda (AWS mode) - the AWS equivalent of the Flink job in the architecture.

Events (all carry "type" and "ts" in epoch milliseconds):
  BAG_CHECKED   tag_id, passenger_id, passenger_name, flight_id, reader_id
  SCAN          tag_id, reader_id
  BOARDED       passenger_id, flight_id
  FLIGHT_CLOSE  flight_id
"""
import uuid

from . import config as C

IN_TRANSIT = {"IN_TRANSIT", "DELAYED", "MISROUTED"}


def _alert(store, kind, severity, ts, message, action, tag_id=None, flight_id=None):
    alert = {
        "alert_id": uuid.uuid4().hex[:12],
        "type": kind,
        "severity": severity,
        "ts": ts,
        "tag_id": tag_id,
        "flight_id": flight_id,
        "message": message,
        "action": action,
        "resolved": False,
    }
    store.put_alert(alert)
    return alert


def _set_next(bag, ts):
    """Point the bag at its next planned reader and set a deadline for it."""
    idx = bag["route_idx"] + 1
    if idx >= len(bag["route"]):
        bag["next_reader"], bag["deadline"] = None, None
        return
    nxt = bag["route"][idx]
    bag["next_reader"] = nxt
    bag["deadline"] = ts + int(C.STEP_SECONDS[C.step_kind(nxt)] * C.DELAY_FACTOR * 1000)


def process(event, store):
    t = event["type"]
    if t == "BAG_CHECKED":
        return _bag_checked(event, store)
    if t == "SCAN":
        return _scan(event, store)
    if t == "BOARDED":
        return _boarded(event, store)
    if t == "FLIGHT_CLOSE":
        return _flight_close(event, store)
    return []


def _bag_checked(e, store):
    flight = store.get_flight(e["flight_id"])
    if not flight:
        return [_alert(store, "UNKNOWN_FLIGHT", "warning", e["ts"],
                       f"Bag {e['tag_id']} checked to unknown flight {e['flight_id']}",
                       "Verify bag source message with airline DCS", e["tag_id"], e["flight_id"])]
    bag = {
        "tag_id": e["tag_id"],
        "passenger_id": e["passenger_id"],
        "passenger_name": e.get("passenger_name", ""),
        "flight_id": e["flight_id"],
        "route": C.planned_route(e["reader_id"], flight["chute"], e["flight_id"]),
        "route_idx": 0,
        "location": e["reader_id"],
        "status": "IN_TRANSIT",
        "checked_at": e["ts"],
        "last_scan": e["ts"],
        "scans": 1,
        "reroutes": 0,
    }
    _set_next(bag, e["ts"])
    store.put_bag(bag)
    pax = store.get_passenger(e["passenger_id"]) or {
        "passenger_id": e["passenger_id"], "name": e.get("passenger_name", ""),
        "flight_id": e["flight_id"], "boarded": False}
    store.put_passenger(pax)
    return []


def _scan(e, store):
    bag = store.get_bag(e["tag_id"])
    ts, reader = e["ts"], e["reader_id"]
    if not bag:
        return [_alert(store, "UNKNOWN_TAG", "warning", ts,
                       f"Tag {e['tag_id']} read at {reader} has no bag record",
                       "Pull bag for manual encode at problem-bag station", e["tag_id"])]
    if bag["status"] in ("LOADED", "OFFLOADED", "RECONCILED") and not reader.startswith("LOAD-"):
        return []
    if reader == bag["location"]:  # duplicate read at the same reader
        return []

    bag["location"], bag["last_scan"], bag["scans"] = reader, ts, bag["scans"] + 1
    alerts = []
    expected = bag.get("next_reader")

    if reader == expected:
        bag["route_idx"] += 1
        if reader.startswith("LOAD-"):
            bag["status"] = "LOADED"
            bag["next_reader"], bag["deadline"] = None, None
        else:
            bag["status"] = "IN_TRANSIT"
            _set_next(bag, ts)
    elif reader.startswith("LOAD-"):
        bag["status"] = "MISROUTED"
        alerts.append(_alert(store, "WRONG_AIRCRAFT", "critical", ts,
                             f"Bag {bag['tag_id']} for {bag['flight_id']} loaded on {reader[5:]}",
                             f"Offload from {reader[5:]} and transfer to {bag['flight_id']}",
                             bag["tag_id"], bag["flight_id"]))
    elif reader.startswith("MU-"):
        # Wrong lateral: path re-routing sends it back through the sorter
        # recirculation loop to the correct chute.
        bag["status"] = "MISROUTED"
        bag["reroutes"] += 1
        bag["route"] = bag["route"][: bag["route_idx"] + 1] + [reader, C.SORTER] + bag["route"][bag["route_idx"] + 1:]
        bag["route"] = [r for i, r in enumerate(bag["route"]) if i == 0 or r != bag["route"][i - 1]]
        bag["route_idx"] = bag["route"].index(reader, bag["route_idx"])
        _set_next(bag, ts)
        correct = bag["route"][-2]  # the flight's chute is always just before LOAD
        alerts.append(_alert(store, "MISROUTE", "high", ts,
                             f"Bag {bag['tag_id']} ({bag['flight_id']}) reached {reader}, expected {correct}",
                             f"Divert {reader} -> {C.SORTER} recirculation -> {correct}",
                             bag["tag_id"], bag["flight_id"]))
    # Any other off-plan read (e.g. an extra sorter pass) only updates location.
    store.put_bag(bag)
    return alerts


def _boarded(e, store):
    pax = store.get_passenger(e["passenger_id"]) or {
        "passenger_id": e["passenger_id"], "name": "", "flight_id": e["flight_id"]}
    pax["boarded"] = True
    pax["boarded_at"] = e["ts"]
    store.put_passenger(pax)
    return []


def _flight_close(e, store):
    flight = store.get_flight(e["flight_id"])
    if not flight or flight.get("status") == "CLOSED":
        return []
    ts, alerts = e["ts"], []
    reconciled = offloaded = left_behind = 0
    for bag in store.list_bags(flight_id=flight["flight_id"]):
        pax = store.get_passenger(bag["passenger_id"]) or {}
        boarded = pax.get("boarded", False)
        loaded = bag["status"] == "LOADED"
        if loaded and not boarded:
            bag["status"] = "OFFLOADED"
            offloaded += 1
            alerts.append(_alert(store, "UNACCOMPANIED_BAG", "critical", ts,
                                 f"Bag {bag['tag_id']} loaded but passenger {bag['passenger_name'] or bag['passenger_id']} did not board",
                                 f"Locate in hold of {flight['flight_id']} (last scan {bag['location']}) and offload before pushback",
                                 bag["tag_id"], flight["flight_id"]))
        elif not loaded and boarded:
            bag["status"] = "LEFT_BEHIND"
            left_behind += 1
            alerts.append(_alert(store, "MISSED_FLIGHT", "high", ts,
                                 f"Bag {bag['tag_id']} missed {flight['flight_id']} (last seen {bag['location']})",
                                 "Book on next flight and notify passenger (rush tag)",
                                 bag["tag_id"], flight["flight_id"]))
        elif loaded and boarded:
            bag["status"] = "RECONCILED"
            reconciled += 1
        else:
            bag["status"] = "HELD"
        bag["next_reader"], bag["deadline"] = None, None
        store.put_bag(bag)
    flight.update(status="CLOSED", closed_at=ts, reconciled=reconciled,
                  offloaded=offloaded, left_behind=left_behind)
    store.put_flight(flight)
    return alerts


def sweep(store, now):
    """Raise DELAYED alerts for bags that missed their next checkpoint deadline."""
    alerts = []
    for bag in store.list_bags():
        if bag["status"] not in IN_TRANSIT or not bag.get("deadline"):
            continue
        if now > bag["deadline"] and not bag.get("delay_flagged_for") == bag["next_reader"]:
            bag["status"] = "DELAYED"
            bag["delay_flagged_for"] = bag["next_reader"]
            store.put_bag(bag)
            alerts.append(_alert(store, "DELAYED", "high", now,
                                 f"Bag {bag['tag_id']} ({bag['flight_id']}) not seen at {bag['next_reader']}, last at {bag['location']}",
                                 f"Check conveyor between {bag['location']} and {bag['next_reader']} for a jam or no-read",
                                 bag["tag_id"], bag["flight_id"]))
    return alerts
