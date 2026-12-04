"""Real-time push: WebSocket connect rules, who gets which update, stale
connections removed, and customer emails only for their own bags."""
import json
import time

import pytest
from boto3.dynamodb.types import TypeSerializer

from tests.test_identity import CUST, KEY, POOL, CLIENT, STAFF, token

ser = TypeSerializer()


def rec(name, new, old=None):
    d = {"NewImage": {k: ser.serialize(v) for k, v in new.items()}}
    if old:
        d["OldImage"] = {k: ser.serialize(v) for k, v in old.items()}
    return {"eventName": name, "dynamodb": d}


class FakeWS:
    def __init__(self, gone=()):
        self.sent, self.gone = [], set(gone)

    def post_to_connection(self, ConnectionId, Data):
        if ConnectionId in self.gone:
            raise type("GoneException", (Exception,), {})("gone")
        self.sent.append((ConnectionId, json.loads(Data)))


class FakeSNS:
    def __init__(self):
        self.msgs = []

    def publish(self, **kw):
        self.msgs.append(kw)


@pytest.fixture
def env(monkeypatch):
    from app import config as C, identity, store as S
    monkeypatch.setattr(C, "COGNITO_POOL_ID", POOL)
    monkeypatch.setattr(C, "COGNITO_CLIENT_ID", CLIENT)
    monkeypatch.setattr(identity, "_signing_key", lambda t: KEY.public_key())
    st = S.MemoryStore()
    monkeypatch.setattr(S, "_store", st)
    return st


def connect(store, cid, tok=None):
    from app.push import ws_route
    ev = {"requestContext": {"routeKey": "$connect", "connectionId": cid}}
    if tok is not None:
        ev["queryStringParameters"] = {"token": tok}
    return ws_route(ev, store)


def test_connect_rules(env):
    assert connect(env, "staff1", STAFF)["statusCode"] == 200
    assert connect(env, "cust1", CUST)["statusCode"] == 200
    assert connect(env, "viewer1")["statusCode"] == 200
    assert connect(env, "bad1", "garbage")["statusCode"] == 401
    assert connect(env, "old1", token(exp_in=-300))["statusCode"] == 401
    roles = {c["conn_id"]: c["role"] for c in env.list_connections()}
    assert roles == {"staff1": "staff", "cust1": "customer", "viewer1": "viewer"}
    from app.push import ws_route
    ws_route({"requestContext": {"routeKey": "$disconnect", "connectionId": "viewer1"}}, env)
    assert "viewer1" not in {c["conn_id"] for c in env.list_connections()}


def _bag(tag, pid, status="IN_TRANSIT", loc="SORT-A"):
    return {"pk": f"BAG#{tag}", "sk": "META", "tag_id": tag, "passenger_id": pid, "flight_id": "AI-505",
            "status": status, "location": loc, "passenger_name": "X Y", "last_scan": int(time.time() * 1000)}


def test_staff_and_viewers_get_updates_customers_only_their_own(env):
    from app.push import stream_batch
    env.put_passenger({"passenger_id": "P1", "name": "Asha Rao", "flight_id": "AI-505", "owner_sub": "u-1"})
    env.put_passenger({"passenger_id": "P2", "name": "Other Person", "flight_id": "AI-505"})
    env.put_customer({"sub": "u-1", "passenger_ids": ["P1"], "alerts_email": True})
    for cid, tok in (("staff1", STAFF), ("cust1", CUST), ("viewer1", None), ("cust2", token(sub="u-2"))):
        connect(env, cid, tok)
    ws, sns = FakeWS(gone={"viewer1"}), FakeSNS()
    alert = {"pk": "ALERT", "sk": "1#a1", "alert_id": "a1", "type": "MISROUTE", "severity": "high", "ts": 1,
             "tag_id": "T1", "flight_id": "AI-505", "message": "m", "action": "x", "resolved": False}
    r = stream_batch([rec("MODIFY", _bag("T1", "P1")), rec("MODIFY", _bag("T2", "P2")), rec("INSERT", alert)],
                     store=env, ws=ws, sns=sns)
    to = {cid: body for cid, body in ws.sent}
    assert to["staff1"]["kind"] == "update" and to["staff1"]["alerts"][0]["type"] == "MISROUTE"
    assert "message" not in to["staff1"]["alerts"][0]          # no free text (names) over the public channel
    assert to["cust1"]["kind"] == "mine" and to["cust1"]["tags"] == ["T1"]
    assert "rerouted" in to["cust1"]["alerts"][0]["customer_message"]
    assert "cust2" not in to                                   # nothing of theirs changed
    assert "viewer1" not in {c["conn_id"] for c in env.list_connections()}  # gone -> removed
    assert r["emails"] == 1 and sns.msgs[0]["MessageAttributes"]["customer"]["StringValue"] == "u-1"


def test_loaded_email_once_and_only_if_opted_in(env):
    from app.push import stream_batch
    env.put_passenger({"passenger_id": "P1", "name": "Asha Rao", "flight_id": "AI-505", "owner_sub": "u-1"})
    env.put_customer({"sub": "u-1", "passenger_ids": ["P1"], "alerts_email": True})
    sns = FakeSNS()
    loaded, before = _bag("T1", "P1", "LOADED", "LOAD-AI-505"), _bag("T1", "P1", "IN_TRANSIT", "MU-03")
    stream_batch([rec("MODIFY", loaded, before)], store=env, ws=FakeWS(), sns=sns)
    assert len(sns.msgs) == 1 and "on board" in sns.msgs[0]["Message"]
    stream_batch([rec("MODIFY", loaded, loaded)], store=env, ws=FakeWS(), sns=sns)  # already loaded: no repeat
    assert len(sns.msgs) == 1
    env.put_customer({"sub": "u-1", "passenger_ids": ["P1"], "alerts_email": False})
    stream_batch([rec("MODIFY", loaded, before)], store=env, ws=FakeWS(), sns=sns)
    assert len(sns.msgs) == 1


def test_nothing_relevant_sends_nothing(env):
    from app.push import stream_batch
    sim = {"pk": "SIM#state", "sk": "META", "seq": 3}
    assert stream_batch([rec("MODIFY", sim)], store=env, ws=FakeWS(), sns=FakeSNS()) == {"sent": 0, "emails": 0}
