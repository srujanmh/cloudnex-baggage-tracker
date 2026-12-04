"""Reconciliation & routing rules engine.

The single place where decisions are made. It reads and writes through a Store
and returns the alerts it raised. The same code runs in-process (local mode),
inside the API Lambda (AWS, UseKinesis=false) and inside the Kinesis-triggered
Lambda (AWS, UseKinesis=true) - the AWS equivalent of the Flink job.

Events (all carry "type" and "ts" in epoch milliseconds):
  BAG_CHECKED   tag_id, passenger_id, passenger_name, flight_id, reader_id
  SCAN          tag_id, reader_id
  BOARDED       passenger_id, flight_id
  FLIGHT_CLOSE  flight_id

Safety rules:
  * Every bag write is conditional on the version that was read (optimistic
    locking). A concurrent update raises ConflictError and the whole event is
    re-applied to fresh state, so no update is ever lost.
  * Alerts are written only after the state change they describe has been
    committed, so a retried event never produces duplicate alerts.
  * Replayed events are harmless: duplicate check-ins, duplicate reads and a
    second gate close change nothing.
"""
import uuid

from . import config as C
from .store import ConflictError

IN_TRANSIT = {"IN_TRANSIT", "DELAYED", "MISROUTED"}
FINAL = {"LOADED", "RECONCILED", "OFFLOADED", "LEFT_BEHIND", "HELD"}
MAX_ATTEMPTS = 5


def _alert(kind, severity, ts, message, action, tag_id=None, flight_id=None):
    return {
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


def _set_next(bag, ts):
    """Point the bag at its next planned reader and set a deadline for it."""
    idx = bag["route_idx"] + 1
    if idx >= len(bag["route"]):
        bag["next_reader"], bag["deadline"] = None, None
        return
    nxt = bag["route"][idx]
    bag["next_reader"] = nxt
    bag["deadline"] = ts + int(C.STEP_SECONDS[C.step_kind(nxt)] * C.DELAY_FACTOR * 1000)


HANDLERS = {}


def handler(name):
    def wrap(fn):
        HANDLERS[name] = fn
        return fn
    return wrap


def process(event, store):
    """Apply one event. Retries on write conflicts; persists alerts after success."""
    fn = HANDLERS.get(event["type"])
    if not fn:
        return []
    for attempt in range(MAX_ATTEMPTS):
        try:
            alerts = fn(event, store)
            break
        except ConflictError:
            if attempt == MAX_ATTEMPTS - 1:
                raise
    for a in alerts:
        store.put_alert(a)
    return alerts


@handler("BAG_CHECKED")
def _bag_checked(e, store):
    ts, tag = e["ts"], e["tag_id"]
    existing = store.get_bag(tag)
    if existing:
        if existing["flight_id"] == e["flight_id"] and existing["passenger_id"] == e["passenger_id"]:
            return []  # replayed check-in: nothing to do
        return [_alert("DUPLICATE_TAG", "warning", ts,
                       f"Tag {tag} checked in again for {e['flight_id']} / {e['passenger_id']}, already on {existing['flight_id']}",
                       "Re-tag the bag at the check-in desk", tag, e["flight_id"])]
    flight = store.get_flight(e["flight_id"])
    if not flight:
        return [_alert("UNKNOWN_FLIGHT", "warning", ts,
                       f"Bag {tag} checked to unknown flight {e['flight_id']}",
                       "Verify the bag source message with the airline DCS", tag, e["flight_id"])]
    if flight.get("status") == "CLOSED":
        return [_alert("LATE_CHECKIN", "warning", ts,
                       f"Bag {tag} checked in after {e['flight_id']} closed",
                       "Hold the bag and rebook it on the next flight", tag, e["flight_id"])]
    bag = {
        "tag_id": tag,
        "passenger_id": e["passenger_id"],
        "passenger_name": e.get("passenger_name", ""),
        "flight_id": e["flight_id"],
        "route": C.planned_route(e["reader_id"], flight["chute"], e["flight_id"]),
        "route_idx": 0,
        "location": e["reader_id"],
        "status": "IN_TRANSIT",
        "checked_at": ts,
        "last_scan": ts,
        "scans": 1,
        "reroutes": 0,
    }
    _set_next(bag, ts)
    store.put_bag(bag)  # conditional create: a concurrent duplicate raises ConflictError
    if not store.get_passenger(e["passenger_id"]):
        store.put_passenger({"passenger_id": e["passenger_id"], "name": e.get("passenger_name", ""),
                             "flight_id": e["flight_id"], "boarded": False})
    return []


@handler("SCAN")
def _scan(e, store):
    ts, reader, tag = e["ts"], e["reader_id"], e["tag_id"]
    bag = store.get_bag(tag)
    if not bag:
        return [_alert("UNKNOWN_TAG", "warning", ts,
                       f"Tag {tag} read at {reader} has no bag record",
                       "Send the bag to the problem-bag station for manual encoding", tag)]
    if bag["status"] in FINAL and not reader.startswith("LOAD-"):
        return []  # finished bags ignore stray belt reads
    if reader == bag["location"]:
        return []  # duplicate read at the same reader
    if ts < bag["last_scan"]:
        return []  # stale read that arrived out of order

    bag["location"], bag["last_scan"], bag["scans"] = reader, ts, bag["scans"] + 1
    alerts = []
    expected = bag.get("next_reader")
    later = bag["route"][bag["route_idx"] + 1:]

    if reader == expected or reader in later:  # on plan (possibly after a missed read)
        new_idx = bag["route"].index(reader, bag["route_idx"] + 1)
        skipped = bag["route"][bag["route_idx"] + 1:new_idx]
        bag["route_idx"] = new_idx
        bag.pop("delay_flagged_for", None)
        if reader.startswith("LOAD-"):
            bag["status"] = "LOADED"
            bag["next_reader"], bag["deadline"] = None, None
        else:
            bag["status"] = "IN_TRANSIT"
            _set_next(bag, ts)
        if skipped:
            alerts.append(_alert("NO_READ", "warning", ts,
                                 f"Bag {tag} reached {reader} without a read at {', '.join(skipped)}",
                                 f"Check RFID reader {', '.join(skipped)}", tag, bag["flight_id"]))
    elif reader.startswith("LOAD-"):
        bag["status"] = "MISROUTED"
        alerts.append(_alert("WRONG_AIRCRAFT", "critical", ts,
                             f"Bag {tag} for {bag['flight_id']} loaded on {reader[5:]}",
                             f"Offload from {reader[5:]} and transfer to {bag['flight_id']}",
                             tag, bag["flight_id"]))
    elif reader.startswith("MU-"):
        # Wrong lateral: path re-routing sends it back through the sorter
        # recirculation loop to the correct chute.
        correct = bag["route"][-2]  # the flight's chute is always just before LOAD
        bag["status"] = "MISROUTED"
        bag["reroutes"] += 1
        bag["route"] = bag["route"][: bag["route_idx"] + 1] + [reader, C.SORTER, correct, bag["route"][-1]]
        bag["route_idx"] += 1
        _set_next(bag, ts)
        alerts.append(_alert("MISROUTE", "high", ts,
                             f"Bag {tag} ({bag['flight_id']}) reached {reader}, expected {correct}",
                             f"Divert {reader} -> {C.SORTER} recirculation -> {correct}",
                             tag, bag["flight_id"]))
    # Any other off-plan read (an extra sorter pass) only updates location.
    store.put_bag(bag)
    return alerts


@handler("BOARDED")
def _boarded(e, store):
    pax = store.get_passenger(e["passenger_id"]) or {
        "passenger_id": e["passenger_id"], "name": "", "flight_id": e["flight_id"]}
    if pax.get("boarded"):
        return []
    pax["boarded"] = True
    pax["boarded_at"] = e["ts"]
    store.put_passenger(pax)
    return []


def _close_outcome(bag, boarded):
    loaded = bag["status"] == "LOADED"
    if loaded and not boarded:
        return "OFFLOADED"
    if not loaded and boarded:
        return "LEFT_BEHIND"
    if loaded and boarded:
        return "RECONCILED"
    return "HELD"


@handler("FLIGHT_CLOSE")
def _flight_close(e, store):
    flight = store.get_flight(e["flight_id"])
    if not flight or flight.get("status") == "CLOSED":
        return []  # replayed or unknown gate close: alerts were already raised once
    fid, ts = flight["flight_id"], e["ts"]
    alerts, tally = [], {"RECONCILED": 0, "OFFLOADED": 0, "LEFT_BEHIND": 0, "HELD": 0}
    for bag in store.list_bags(flight_id=fid):
        if bag.get("closed_for") == fid:
            outcome = bag["status"]  # decided by an earlier attempt of this same close
        else:
            pax = store.get_passenger(bag["passenger_id"]) or {}
            outcome = _close_outcome(bag, pax.get("boarded", False))
            bag.update(status=outcome, closed_for=fid, next_reader=None, deadline=None)
            store.put_bag(bag)
        tally[outcome] = tally.get(outcome, 0) + 1
        if outcome == "OFFLOADED":
            alerts.append(_alert("UNACCOMPANIED_BAG", "critical", ts,
                                 f"Bag {bag['tag_id']} loaded but passenger {bag['passenger_name'] or bag['passenger_id']} did not board",
                                 f"Locate in hold of {fid} (last scan {bag['location']}) and offload before pushback",
                                 bag["tag_id"], fid))
        elif outcome == "LEFT_BEHIND":
            alerts.append(_alert("MISSED_FLIGHT", "high", ts,
                                 f"Bag {bag['tag_id']} missed {fid} (last seen {bag['location']})",
                                 "Book on the next flight and notify the passenger (rush tag)",
                                 bag["tag_id"], fid))
    flight.update(status="CLOSED", closed_at=ts, reconciled=tally["RECONCILED"],
                  offloaded=tally["OFFLOADED"], left_behind=tally["LEFT_BEHIND"], held=tally["HELD"])
    store.put_flight(flight)
    return alerts


def sweep(store, now):
    """Raise one DELAYED alert per missed checkpoint. Conflicting bags are skipped
    (they just changed, so they are not late) and re-checked next sweep."""
    raised = []
    for bag in store.list_bags():
        if bag["status"] not in IN_TRANSIT or not bag.get("deadline"):
            continue
        if now <= bag["deadline"] or bag.get("delay_flagged_for") == bag["next_reader"]:
            continue
        bag["status"] = "DELAYED"
        bag["delay_flagged_for"] = bag["next_reader"]
        try:
            store.put_bag(bag)
        except ConflictError:
            continue
        a = _alert("DELAYED", "high", now,
                   f"Bag {bag['tag_id']} ({bag['flight_id']}) not seen at {bag['next_reader']}, last at {bag['location']}",
                   f"Check the conveyor between {bag['location']} and {bag['next_reader']} for a jam or no-read",
                   bag["tag_id"], bag["flight_id"])
        store.put_alert(a)
        raised.append(a)
    return raised
