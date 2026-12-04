"""Storage: in-memory for local demos, DynamoDB single-table for AWS.

DynamoDB layout (table TABLE_NAME, keys pk/sk):
  BAG#<tag>        META   bag record          (gsi1: FLIGHT#<id> / BAG#<tag>)
  FLIGHT#<id>      META   flight record
  PAX#<id>         META   passenger record
  ALERT            <ts>#<id>  alert           (newest first via ScanIndexForward=False)
  SIM#<key>        META   simulator bookkeeping
"""
import copy
import json
import threading
from decimal import Decimal

from . import config as C


class MemoryStore:
    def __init__(self):
        self._lock = threading.RLock()
        self.reset()

    def reset(self):
        with self._lock:
            self.bags, self.flights, self.pax, self.sim = {}, {}, {}, {}
            self.alerts = []

    def get_bag(self, tag):
        return copy.deepcopy(self.bags.get(tag))

    def put_bag(self, bag):
        with self._lock:
            self.bags[bag["tag_id"]] = copy.deepcopy(bag)

    def list_bags(self, flight_id=None):
        with self._lock:
            return [copy.deepcopy(b) for b in self.bags.values() if not flight_id or b["flight_id"] == flight_id]

    def get_flight(self, fid):
        return copy.deepcopy(self.flights.get(fid))

    def put_flight(self, f):
        with self._lock:
            self.flights[f["flight_id"]] = copy.deepcopy(f)

    def list_flights(self):
        return sorted((copy.deepcopy(f) for f in self.flights.values()), key=lambda f: f["departure"])

    def get_passenger(self, pid):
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
        return copy.deepcopy(sorted(self.alerts, key=lambda a: a["ts"], reverse=True)[:limit])

    def resolve_alert(self, alert_id):
        with self._lock:
            for a in self.alerts:
                if a["alert_id"] == alert_id:
                    a["resolved"] = True

    def get_sim(self, key):
        return copy.deepcopy(self.sim.get(key))

    def put_sim(self, key, value):
        with self._lock:
            self.sim[key] = copy.deepcopy(value)


def _clean(o):
    """DynamoDB returns Decimals; turn them back into int/float."""
    if isinstance(o, list):
        return [_clean(x) for x in o]
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items() if k not in ("pk", "sk", "gsi1pk", "gsi1sk")}
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    return o


def _dyn(o):
    return json.loads(json.dumps(o), parse_float=Decimal)


class DynamoStore:
    def __init__(self, table_name=C.TABLE_NAME):
        import boto3
        from boto3.dynamodb.conditions import Key
        self.Key = Key
        self.t = boto3.resource("dynamodb").Table(table_name)

    def _get(self, pk):
        item = self.t.get_item(Key={"pk": pk, "sk": "META"}).get("Item")
        return _clean(item) if item else None

    def _put(self, pk, obj, **extra):
        self.t.put_item(Item=_dyn({"pk": pk, "sk": "META", **extra, **obj}))

    def _scan_prefix(self, prefix):
        out, kw = [], {"FilterExpression": "begins_with(pk, :p) AND sk = :m",
                       "ExpressionAttributeValues": {":p": prefix, ":m": "META"}}
        while True:
            r = self.t.scan(**kw)
            out += r["Items"]
            if "LastEvaluatedKey" not in r:
                return [_clean(i) for i in out]
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def reset(self):
        for prefix in ("BAG#", "FLIGHT#", "PAX#", "SIM#"):
            with self.t.batch_writer() as w:
                for i in self._raw_scan(prefix):
                    w.delete_item(Key={"pk": i["pk"], "sk": i["sk"]})
        with self.t.batch_writer() as w:
            for i in self.t.query(KeyConditionExpression=self.Key("pk").eq("ALERT"))["Items"]:
                w.delete_item(Key={"pk": i["pk"], "sk": i["sk"]})

    def _raw_scan(self, prefix):
        out, kw = [], {"FilterExpression": "begins_with(pk, :p)", "ExpressionAttributeValues": {":p": prefix},
                       "ProjectionExpression": "pk, sk"}
        while True:
            r = self.t.scan(**kw)
            out += r["Items"]
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def get_bag(self, tag):
        return self._get(f"BAG#{tag}")

    def put_bag(self, bag):
        self._put(f"BAG#{bag['tag_id']}", bag, gsi1pk=f"FLIGHT#{bag['flight_id']}", gsi1sk=f"BAG#{bag['tag_id']}")

    def list_bags(self, flight_id=None):
        if not flight_id:
            return self._scan_prefix("BAG#")
        r = self.t.query(IndexName="gsi1", KeyConditionExpression=self.Key("gsi1pk").eq(f"FLIGHT#{flight_id}"))
        return [_clean(i) for i in r["Items"]]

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
        self.t.put_item(Item=_dyn({"pk": "ALERT", "sk": f"{a['ts']:015d}#{a['alert_id']}", **a}))

    def list_alerts(self, limit=50):
        r = self.t.query(KeyConditionExpression=self.Key("pk").eq("ALERT"), ScanIndexForward=False, Limit=limit)
        return [_clean(i) for i in r["Items"]]

    def resolve_alert(self, alert_id):
        for i in self.t.query(KeyConditionExpression=self.Key("pk").eq("ALERT"))["Items"]:
            if i["alert_id"] == alert_id:
                self.t.update_item(Key={"pk": "ALERT", "sk": i["sk"]}, UpdateExpression="SET resolved = :t",
                                   ExpressionAttributeValues={":t": True})

    def get_sim(self, key):
        return self._get(f"SIM#{key}")

    def put_sim(self, key, value):
        self._put(f"SIM#{key}", value)


_store = None


def get_store():
    global _store
    if _store is None:
        _store = DynamoStore() if C.MODE == "aws" else MemoryStore()
    return _store
