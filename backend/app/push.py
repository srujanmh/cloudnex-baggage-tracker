"""Real-time updates.

* WebSocket ($connect / $disconnect / $default) through API Gateway. A browser
  connects to wss://.../live?token=<Cognito ID token>. With a valid staff token
  the connection is "staff", with a customer token "customer", with no token
  "viewer" (the public view-only board). A token that is present but invalid is
  refused. Connections are kept in DynamoDB (CONN#<id>).

* DynamoDB stream -> stream_batch(): every change to a bag and every new alert
  is pushed within about a second:
    - staff and viewers get {"kind": "update", "alerts": [...]} (no passenger names)
    - each customer gets {"kind": "mine", ...} only when one of THEIR bags changed
  Customers who switched on email alerts also get an SNS email about problems
  with their bag and when it is loaded. Messages are filtered per customer by
  the SNS subscription filter policy {"customer": [sub]}.
"""
import json
import time

from . import config as C
from . import identity
from .customers import customer_message
from .observability import log
from .store import _clean, get_store

EMAIL_TYPES = {"MISROUTE", "DELAYED", "WRONG_AIRCRAFT", "UNACCOMPANIED_BAG", "MISSED_FLIGHT", "LATE_CHECKIN",
               "DUPLICATE_TAG"}


# ------------------------------------------------------------ WebSocket routes

def ws_route(event, store=None):
    store = store or get_store()
    ctx = event.get("requestContext", {})
    route, conn_id = ctx.get("routeKey"), ctx.get("connectionId")
    if route == "$connect":
        token = (event.get("queryStringParameters") or {}).get("token")
        user = identity.verify(token) if token else None
        if token and not user:
            return {"statusCode": 401, "body": "invalid or expired sign-in"}
        store.put_connection({"conn_id": conn_id, "role": user.role if user else "viewer",
                              "sub": user.sub if user else "", "at": int(time.time() * 1000)})
        return {"statusCode": 200, "body": "connected"}
    if route == "$disconnect":
        store.delete_connection(conn_id)
        return {"statusCode": 200, "body": "bye"}
    return {"statusCode": 200, "body": json.dumps({"kind": "pong"})}  # $default: keep-alive pings


# ------------------------------------------------------------ stream -> push

def _images(records):
    from boto3.dynamodb.types import TypeDeserializer
    des = TypeDeserializer()
    for r in records:
        d = r.get("dynamodb", {})
        new = {k: des.deserialize(v) for k, v in d.get("NewImage", {}).items()}
        old = {k: des.deserialize(v) for k, v in d.get("OldImage", {}).items()}
        yield r.get("eventName"), new, old


def _slim_alert(a):
    return {k: a.get(k) for k in ("alert_id", "type", "severity", "ts", "tag_id", "flight_id")}


def stream_batch(records, store=None, ws=None, sns=None):
    """Push the changes in one DynamoDB stream batch. Returns counts (for logs/tests)."""
    store = store or get_store()
    bags, alerts, loaded = {}, [], []
    for name, new, old in _images(records):
        pk = new.get("pk") or old.get("pk") or ""
        if pk.startswith("BAG#") and new:
            b = _clean(new)
            bags[b["tag_id"]] = b
            if b.get("status") == "LOADED" and old.get("status") != "LOADED":
                loaded.append(b)
        elif pk == "ALERT" and name == "INSERT":
            alerts.append(_clean(new))
    if not bags and not alerts:
        return {"sent": 0, "emails": 0}

    # who owns which bag (only for bags/alerts in this batch)
    owner_of_pid, owner_of_tag = {}, {}

    def owner(tag):
        if tag in owner_of_tag:
            return owner_of_tag[tag]
        b = bags.get(tag) or store.get_bag(tag)
        sub = ""
        if b:
            pid = b["passenger_id"]
            if pid not in owner_of_pid:
                owner_of_pid[pid] = (store.get_passenger(pid) or {}).get("owner_sub", "")
            sub = owner_of_pid[pid]
        owner_of_tag[tag] = sub
        return sub

    per_customer = {}
    for tag in bags:
        sub = owner(tag)
        if sub:
            per_customer.setdefault(sub, {"tags": set(), "alerts": []})["tags"].add(tag)
    for a in alerts:
        sub = owner(a.get("tag_id")) if a.get("tag_id") else ""
        if sub:
            per_customer.setdefault(sub, {"tags": set(), "alerts": []})["alerts"].append(a)

    sent = 0
    conns = store.list_connections()
    if conns and (C.WS_ENDPOINT or ws):
        ws = ws or _ws_client()
        update = json.dumps({"kind": "update", "bags": len(bags), "alerts": [_slim_alert(a) for a in alerts]})
        for c in conns:
            if c["role"] in ("staff", "viewer"):
                body = update
            elif c.get("sub") in per_customer:
                mine = per_customer[c["sub"]]
                body = json.dumps({"kind": "mine", "tags": sorted(mine["tags"]), "alerts": [
                    {**_slim_alert(a), "customer_message": customer_message(a["type"], a.get("tag_id"), a.get("flight_id"))}
                    for a in mine["alerts"]]})
            else:
                continue
            sent += _send(ws, store, c["conn_id"], body)

    emails = _email(store, per_customer, loaded, owner, sns)
    return {"sent": sent, "emails": emails, "bags": len(bags), "alerts": len(alerts)}


def _ws_client():
    import boto3
    return boto3.client("apigatewaymanagementapi", endpoint_url=C.WS_ENDPOINT)


def _send(ws, store, conn_id, body):
    try:
        ws.post_to_connection(ConnectionId=conn_id, Data=body.encode())
        return 1
    except Exception as exc:
        if type(exc).__name__ == "GoneException" or "Gone" in str(exc):
            store.delete_connection(conn_id)  # the browser went away
        else:
            log("WARN", "push failed", conn=conn_id, error=type(exc).__name__)
        return 0


def _email(store, per_customer, loaded, owner, sns):
    if not (C.CUSTOMER_TOPIC_ARN or sns):
        return 0
    out, profiles = [], {}

    def wants(sub):
        if sub not in profiles:
            profiles[sub] = store.get_customer(sub) or {}
        return profiles[sub].get("alerts_email")

    for sub, mine in per_customer.items():
        for a in mine["alerts"]:
            if a["type"] in EMAIL_TYPES and wants(sub):
                out.append((sub, a["type"], a.get("tag_id"), a.get("flight_id")))
    for b in loaded:
        sub = owner(b["tag_id"])
        if sub and wants(sub):
            out.append((sub, "LOADED", b["tag_id"], b["flight_id"]))
    if not out:
        return 0
    if sns is None:
        import boto3
        sns = boto3.client("sns")
    n = 0
    for sub, kind, tag, flight in out:
        try:
            sns.publish(TopicArn=C.CUSTOMER_TOPIC_ARN or "test", Subject=f"Your bag {tag}: {kind.replace('_', ' ').title()}"[:99],
                        Message=customer_message(kind, tag, flight) + "\n\nTrack it live: sign in to the baggage tracker.",
                        MessageAttributes={"customer": {"DataType": "String", "StringValue": sub}})
            n += 1
        except Exception as exc:
            log("ERROR", "customer email failed", type=kind, tag=tag, error=type(exc).__name__)
    return n
