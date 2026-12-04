"""What a signed-in customer (passenger) can see and do.

A customer sees only bags whose passenger record is linked to their account
(passenger.owner_sub == their Cognito sub). They link a bag either by booking a
demo trip, or by claiming one they already have with its tag + their surname.
Email alerts go through one SNS topic; each customer's subscription carries a
filter policy {"customer": [sub]}, so they only receive messages about their bags.
"""
import json

from . import config as C
from .store import get_store

STEPS = ["CHECK_IN", "SORTER", "CHUTE", "AIRCRAFT"]

# Plain-language messages for passengers (staff alerts are operational).
CUSTOMER_TEXT = {
    "MISROUTE": "Your bag {tag} took a wrong turn on the conveyors. It has been rerouted automatically to your flight {flight}.",
    "DELAYED": "Your bag {tag} is running late between two checkpoints. Ground staff have been asked to check the belt.",
    "NO_READ": "A scanner missed your bag {tag} at one checkpoint. It was seen again further along, so it is still on its way.",
    "WRONG_AIRCRAFT": "Your bag {tag} was put on the wrong aircraft. Staff are moving it to your flight {flight}.",
    "UNACCOMPANIED_BAG": "You did not board {flight}, so your bag {tag} is being taken off the aircraft. Please contact the airline desk.",
    "MISSED_FLIGHT": "Your bag {tag} did not make it onto {flight}. It will follow on the next flight; please report it at baggage services on arrival.",
    "LATE_CHECKIN": "Your bag {tag} was checked in after {flight} closed. It will be sent on the next flight.",
    "DUPLICATE_TAG": "Your bag tag {tag} was registered twice. Please see the check-in desk so it can be re-tagged.",
    "LOADED": "Good news: your bag {tag} is on board {flight}.",
}


def profile(user):
    store = get_store()
    c = store.get_customer(user.sub) or {"sub": user.sub, "passenger_ids": [], "alerts_email": False}
    c.update(email=user.email, name=user.name)
    return c


def save(c):
    get_store().put_customer(c)


def link(user, passenger_id):
    c = profile(user)
    if passenger_id not in c["passenger_ids"]:
        c["passenger_ids"] = (c["passenger_ids"] + [passenger_id])[-20:]
    save(c)
    return c


def _stage(bag):
    loc = bag.get("location") or ""
    if bag["status"] in ("LOADED", "RECONCILED") or loc.startswith("LOAD-"):
        return 3
    if loc.startswith("MU-"):
        return 2
    if loc == C.SORTER:
        return 1
    return 0


def view(user):
    """Everything the customer's page shows: their bags (with progress), flights, alerts."""
    store = get_store()
    c = profile(user)
    pids = set(c["passenger_ids"])
    flights = {f["flight_id"]: f for f in store.list_flights()}
    bags = [b for b in store.list_bags() if b["passenger_id"] in pids]
    tags = {b["tag_id"] for b in bags}
    alerts = [a for a in store.list_alerts(200) if a.get("tag_id") in tags]
    out = []
    for b in sorted(bags, key=lambda b: b["tag_id"], reverse=True):
        f = flights.get(b["flight_id"], {})
        pax = store.get_passenger(b["passenger_id"]) or {}
        out.append({
            "tag_id": b["tag_id"], "flight_id": b["flight_id"], "dest": f.get("dest"),
            "departure": f.get("departure"), "flight_status": f.get("status"), "status": b["status"],
            "location": b.get("location"), "next_reader": b.get("next_reader"), "last_scan": b.get("last_scan"),
            "stage": _stage(b), "steps": STEPS, "boarded": bool(pax.get("boarded")),
            "passenger_name": pax.get("name") or b.get("passenger_name"),
        })
    from . import simulator
    return {
        "sub": user.sub, "email": user.email, "name": user.name, "role": user.role,
        "alerts_email": bool(c.get("alerts_email")), "alerts_status": alerts_status(c),
        "bags": out,
        "alerts": [{**a, "customer_message": customer_message(a["type"], a.get("tag_id"), a.get("flight_id"))}
                   for a in alerts[:30]],
        "bookable": [{"flight_id": f["flight_id"], "dest": f["dest"], "departure": f["departure"]}
                     for f in flights.values() if simulator.bag_drop_open(f)],
        "sim_running": simulator.status()["running"],
    }


def customer_message(kind, tag, flight):
    t = CUSTOMER_TEXT.get(kind)
    return t.format(tag=tag or "", flight=flight or "your flight") if t else None


def claim(user, tag_id, surname):
    """Link an existing bag to this account, if the surname matches its passenger."""
    store = get_store()
    bag = store.get_bag(tag_id)
    pax = store.get_passenger(bag["passenger_id"]) if bag else None
    name = ((pax or {}).get("name") or (bag or {}).get("passenger_name") or "").strip()
    if not bag or not name or name.split()[-1].lower() != surname.strip().lower():
        return {"ok": False, "reason": "No bag matches that tag and surname"}
    if pax.get("owner_sub") and pax["owner_sub"] != user.sub:
        return {"ok": False, "reason": "That bag is already linked to another account"}
    pax["owner_sub"] = user.sub
    store.put_passenger(pax)
    link(user, pax["passenger_id"])
    return {"ok": True, "tag_id": tag_id, "flight_id": bag["flight_id"]}


# ------------------------------------------------------------ email alerts

def _sns():
    import boto3
    return boto3.client("sns")


def alerts_status(c):
    if not c.get("alerts_email"):
        return "off"
    if C.MODE != "aws" or not C.CUSTOMER_TOPIC_ARN:
        return "on"
    arn = c.get("subscription_arn") or ""
    if not arn.startswith("arn:"):
        return "pending"
    try:
        attrs = _sns().get_subscription_attributes(SubscriptionArn=arn)["Attributes"]
        return "pending" if attrs.get("PendingConfirmation") == "true" else "on"
    except Exception:
        return "pending"


def set_email_alerts(user, enabled):
    c = profile(user)
    if C.MODE == "aws" and C.CUSTOMER_TOPIC_ARN:
        sns = _sns()
        if enabled and not c.get("alerts_email"):
            r = sns.subscribe(TopicArn=C.CUSTOMER_TOPIC_ARN, Protocol="email", Endpoint=user.email,
                              Attributes={"FilterPolicy": json.dumps({"customer": [user.sub]})},
                              ReturnSubscriptionArn=True)
            c["subscription_arn"] = r.get("SubscriptionArn", "")
        elif not enabled and c.get("subscription_arn", "").startswith("arn:"):
            try:
                sns.unsubscribe(SubscriptionArn=c["subscription_arn"])
            except Exception:
                pass  # still pending: nothing is sent anyway once alerts_email is off
            c["subscription_arn"] = ""
    c["alerts_email"] = bool(enabled)
    save(c)
    return {"ok": True, "alerts_email": c["alerts_email"], "alerts_status": alerts_status(c)}
