"""Storage: in-memory for local demos, DynamoDB single-table for AWS.

DynamoDB layout (table TABLE_NAME, keys pk/sk, TTL attribute expires_at):
  BAG#<tag>        META   bag record          (gsi1: FLIGHT#<id> / BAG#<tag>)
  FLIGHT#<id>      META   flight record
  PAX#<id>         META   passenger record
  ALERT            <ts>#<id>  alert           (newest first via ScanIndexForward=False)
  SIM#<key>        META   simulator state and the simulator lock
  CUST#<sub>       META   customer profile: linked passengers, email-alert choice (kept across resets)
  CONN#<id>        META   open WebSocket connection (gsi1: CONN / <id>; kept across resets, 2 h TTL)

Bags and simulator state carry a version number "_v". Writes are conditional on
the version that was read; a lost race raises ConflictError so the caller can
re-read and retry instead of overwriting someone else's update.
"""
import copy
import json
import threading
import time
from decimal import Decimal

from . import config as C

RETENTION_SECONDS = 7 * 24 * 3600  # DynamoDB TTL removes data a week after its last write


class ConflictError(Exception):
    """A conditional write lost a race with another writer."""


def _versioned_put(current, obj):
    """Memory-store version check shared by bags and sim state."""
    have = current.get("_v") if current else None
    want = obj.get("_v")
    if have != want:
        raise ConflictError()
    obj["_v"] = (want or 0) + 1
    return copy.deepcopy(obj)


class MemoryStore:
    def __init__(self):
        self._lock = threading.RLock()
        self.customers, self.conns = {}, {}
        self.reset()

    def reset(self):
        with self._lock:
            self.bags, self.flights, self.pax, self.sim = {}, {}, {}, {}
            self.alerts = []

    def get_bag(self, tag):
        with self._lock:
            return copy.deepcopy(self.bags.get(tag))

    def put_bag(self, bag):
        with self._lock:
            self.bags[bag["tag_id"]] = _versioned_put(self.bags.get(bag["tag_id"]), bag)

    def list_bags(self, flight_id=None):
        with self._lock:
            return [copy.deepcopy(b) for b in self.bags.values() if not flight_id or b["flight_id"] == flight_id]

    def get_flight(self, fid):
        with self._lock:
            return copy.deepcopy(self.flights.get(fid))

    def put_flight(self, f):
        with self._lock:
            self.flights[f["flight_id"]] = copy.deepcopy(f)

    def list_flights(self):
        with self._lock:
            return sorted((copy.deepcopy(f) for f in self.flights.values()), key=lambda f: f["departure"])

    def get_passenger(self, pid):
        with self._lock:
            return copy.deepcopy(self.pax.get(pid))

    def put_passenger(self, p):
        with self._lock:
            self.pax[p["passenger_id"]] = copy.deepcopy(p)

    def list_passengers(self):
        with self._lock:
            return [copy.deepcopy(p) for p in self.pax.values()]

    def put_alert(self, a):
        with self._lock:
            self.alerts.append(copy.deepcopy(a))
            self.alerts = self.alerts[-500:]

    def list_alerts(self, limit=50):
        with self._lock:
            return copy.deepcopy(sorted(self.alerts, key=lambda a: a["ts"], reverse=True)[:limit])

    def resolve_alert(self, alert_id):
        with self._lock:
            for a in self.alerts:
                if a["alert_id"] == alert_id:
                    a["resolved"] = True
                    return True
            return False

    def get_sim(self, key):
        with self._lock:
            return copy.deepcopy(self.sim.get(key))

    def put_sim(self, key, value):
        with self._lock:
            self.sim[key] = _versioned_put(self.sim.get(key), value)

    def acquire_lock(self, name, owner, ttl_ms, now):
        with self._lock:
            cur = self.sim.get(f"lock:{name}")
            if cur and cur["until"] > now and cur["owner"] != owner:
                return False
            self.sim[f"lock:{name}"] = {"owner": owner, "until": now + ttl_ms}
            return True

    def release_lock(self, name, owner):
        with self._lock:
            cur = self.sim.get(f"lock:{name}")
            if cur and cur["owner"] == owner:
                del self.sim[f"lock:{name}"]

    def get_customer(self, sub):
        with self._lock:
            return copy.deepcopy(self.customers.get(sub))

    def put_customer(self, c):
        with self._lock:
            self.customers[c["sub"]] = copy.deepcopy(c)

    def put_connection(self, c):
        with self._lock:
            self.conns[c["conn_id"]] = copy.deepcopy(c)

    def delete_connection(self, conn_id):
        with self._lock:
            self.conns.pop(conn_id, None)

    def list_connections(self):
        with self._lock:
            return [copy.deepcopy(c) for c in self.conns.values()]


def _clean(o):
    """DynamoDB returns Decimals; turn them back into int/float and drop key attributes."""
    if isinstance(o, list):
        return [_clean(x) for x in o]
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items() if k not in ("pk", "sk", "gsi1pk", "gsi1sk", "expires_at")}
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    return o


def _dyn(o):
    return json.loads(json.dumps(o), parse_float=Decimal)


class DynamoStore:
    def __init__(self, table_name=None):
        import boto3
        from boto3.dynamodb.conditions import Attr, Key
        self.Key, self.Attr = Key, Attr
        self.t = boto3.resource("dynamodb").Table(table_name or C.TABLE_NAME)

    @staticmethod
    def _ttl():
        return int(time.time()) + RETENTION_SECONDS

    def _get(self, pk):
        item = self.t.get_item(Key={"pk": pk, "sk": "META"}, ConsistentRead=True).get("Item")
        return _clean(item) if item else None

    def _put(self, pk, obj, **extra):
        self.t.put_item(Item=_dyn({**obj, "pk": pk, "sk": "META", "expires_at": self._ttl(), **extra}))

    def _put_versioned(self, pk, obj, **extra):
        v = obj.get("_v")
        cond = self.Attr("pk").not_exists() if not v else self.Attr("_v").eq(v)
        item = _dyn({**obj, "pk": pk, "sk": "META", "expires_at": self._ttl(), "_v": (v or 0) + 1, **extra})
        try:
            self.t.put_item(Item=item, ConditionExpression=cond)
        except self.t.meta.client.exceptions.ConditionalCheckFailedException as exc:
            raise ConflictError() from exc
        obj["_v"] = (v or 0) + 1

    def _scan(self, **kw):
        out = []
        while True:
            r = self.t.scan(**kw)
            out += r["Items"]
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def _scan_prefix(self, prefix):
        return [_clean(i) for i in self._scan(
            FilterExpression=self.Attr("pk").begins_with(prefix) & self.Attr("sk").eq("META"))]

    def reset(self):
        items = self._scan(ProjectionExpression="pk, sk")
        with self.t.batch_writer() as w:
            for i in items:
                if not i["pk"].startswith(("CUST#", "CONN#")):  # accounts and live connections survive a new day
                    w.delete_item(Key={"pk": i["pk"], "sk": i["sk"]})

    def get_bag(self, tag):
        return self._get(f"BAG#{tag}")

    def put_bag(self, bag):
        self._put_versioned(f"BAG#{bag['tag_id']}", bag,
                            gsi1pk=f"FLIGHT#{bag['flight_id']}", gsi1sk=f"BAG#{bag['tag_id']}")

    def list_bags(self, flight_id=None):
        if not flight_id:
            return self._scan_prefix("BAG#")
        out, kw = [], {"IndexName": "gsi1", "KeyConditionExpression": self.Key("gsi1pk").eq(f"FLIGHT#{flight_id}")}
        while True:
            r = self.t.query(**kw)
            out += r["Items"]
            if "LastEvaluatedKey" not in r:
                return [_clean(i) for i in out]
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def get_flight(self, fid):
        return self._get(f"FLIGHT#{fid}")

    def put_flight(self, f):
        self._put(f"FLIGHT#{f['flight_id']}", f)

    def list_flights(self):
        return sorted(self._scan_prefix("FLIGHT#"), key=lambda f: f["departure"])

    def get_passenger(self, pid):
        return self._get(f"PAX#{pid}")

    def put_passenger(self, p):
        self._put(f"PAX#{p['passenger_id']}", p)

    def list_passengers(self):
        return self._scan_prefix("PAX#")

    def put_alert(self, a):
        self.t.put_item(Item=_dyn({**a, "pk": "ALERT", "sk": f"{a['ts']:015d}#{a['alert_id']}",
                                   "expires_at": self._ttl()}))

    def list_alerts(self, limit=50):
        r = self.t.query(KeyConditionExpression=self.Key("pk").eq("ALERT"), ScanIndexForward=False, Limit=limit)
        return [_clean(i) for i in r["Items"]]

    def resolve_alert(self, alert_id):
        kw = {"KeyConditionExpression": self.Key("pk").eq("ALERT"), "FilterExpression": self.Attr("alert_id").eq(alert_id)}
        while True:
            r = self.t.query(**kw)
            for i in r["Items"]:
                self.t.update_item(Key={"pk": "ALERT", "sk": i["sk"]}, UpdateExpression="SET resolved = :t",
                                   ExpressionAttributeValues={":t": True})
                return True
            if "LastEvaluatedKey" not in r:
                return False
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def get_sim(self, key):
        return self._get(f"SIM#{key}")

    def put_sim(self, key, value):
        self._put_versioned(f"SIM#{key}", value)

    def acquire_lock(self, name, owner, ttl_ms, now):
        try:
            self.t.put_item(
                Item={"pk": f"SIM#lock:{name}", "sk": "META", "owner": owner, "until": now + ttl_ms,
                      "expires_at": self._ttl()},
                ConditionExpression=self.Attr("pk").not_exists() | self.Attr("until").lt(now) | self.Attr("owner").eq(owner))
            return True
        except self.t.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def release_lock(self, name, owner):
        try:
            self.t.delete_item(Key={"pk": f"SIM#lock:{name}", "sk": "META"},
                               ConditionExpression=self.Attr("owner").eq(owner))
        except self.t.meta.client.exceptions.ConditionalCheckFailedException:
            pass

    def get_customer(self, sub):
        return self._get(f"CUST#{sub}")

    def put_customer(self, c):
        # no TTL: an account's links and email choice last until the account is removed
        self.t.put_item(Item=_dyn({**c, "pk": f"CUST#{c['sub']}", "sk": "META"}))

    def put_connection(self, c):
        self.t.put_item(Item=_dyn({**c, "pk": f"CONN#{c['conn_id']}", "sk": "META", "gsi1pk": "CONN",
                                   "gsi1sk": c["conn_id"], "expires_at": int(time.time()) + 2 * 3600}))

    def delete_connection(self, conn_id):
        self.t.delete_item(Key={"pk": f"CONN#{conn_id}", "sk": "META"})

    def list_connections(self):
        out, kw = [], {"IndexName": "gsi1", "KeyConditionExpression": self.Key("gsi1pk").eq("CONN")}
        while True:
            r = self.t.query(**kw)
            out += [_clean(i) for i in r["Items"]]
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


_store = None


def get_store():
    global _store
    if _store is None:
        _store = DynamoStore() if C.MODE == "aws" else MemoryStore()
    return _store
