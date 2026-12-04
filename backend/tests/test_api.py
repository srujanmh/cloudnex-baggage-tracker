"""API security and validation (local store, auth switched on with test keys)."""
import pytest
from fastapi.testclient import TestClient

from app import simulator, store as S
from app.api import app
from app.transport import now_ms

ADMIN, INGEST = {"X-Admin-Key": "admin-test-key"}, {"X-Api-Key": "ingest-test-key"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "admin-test-key")
    monkeypatch.setenv("INGEST_KEY", "ingest-test-key")
    monkeypatch.setattr(S, "_store", S.MemoryStore())
    simulator.reset(running=False)
    yield TestClient(app)
    monkeypatch.setattr(S, "_store", None)


def test_board_data_needs_staff(client):
    assert client.get("/api/health").json()["auth"] is True
    assert client.get("/api/config").json()["auth"] is True
    for path in ("/api/dashboard", "/api/cloudwatch", "/api/alerts", "/api/bags/0098000001"):
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers=INGEST).status_code == 401, path   # a scanner key is not enough
    assert client.get("/api/dashboard", headers=ADMIN).status_code == 200


@pytest.mark.parametrize("path", ["/api/sim/reset", "/api/sim/start", "/api/sim/stop", "/api/sim/step",
                                  "/api/sim/inject/misroute", "/api/flights/6E-2134/close", "/api/admin/check"])
def test_admin_endpoints_need_the_admin_key(client, path):
    assert client.post(path).status_code == 401
    assert client.post(path, headers={"X-Admin-Key": "wrong"}).status_code == 401
    assert client.post(path, headers=INGEST).status_code == 401  # ingest key is not admin
    assert client.post(path, headers=ADMIN).status_code == 200


def test_ingest_accepts_ingest_or_admin_key_only(client):
    ev = {"type": "SCAN", "tag_id": "0098123456", "reader_id": "SORT-A"}
    assert client.post("/api/events", json=ev).status_code == 401
    assert client.post("/api/events", json=ev, headers=INGEST).status_code == 200
    assert client.post("/api/events", json=ev, headers=ADMIN).status_code == 200


@pytest.mark.parametrize("bad", [
    {"type": "SCAN", "tag_id": "T1"},                                   # missing reader
    {"type": "SCAN", "tag_id": "T1", "reader_id": "MU-99"},             # unknown reader
    {"type": "SCAN", "tag_id": "T 1", "reader_id": "SORT-A"},           # bad id characters
    {"type": "SCAN", "tag_id": "T1", "reader_id": "SORT-A", "x": 1},    # unknown field
    {"type": "DELETE_ALL"},                                             # unknown type
    {"type": "BAG_CHECKED", "tag_id": "T1", "passenger_id": "P1", "flight_id": "6E-2134", "reader_id": "SORT-A"},
    {"type": "SCAN", "tag_id": "T1", "reader_id": "SORT-A", "ts": 1},    # ancient timestamp
])
def test_invalid_events_are_rejected(client, bad):
    assert client.post("/api/events", json=bad, headers=INGEST).status_code == 422


def test_batch_limits(client):
    one = {"type": "SCAN", "tag_id": "T1", "reader_id": "SORT-A"}
    assert client.post("/api/events", json=[], headers=INGEST).status_code == 422
    assert client.post("/api/events", json=[one] * 501, headers=INGEST).status_code == 422


def test_full_flow_through_the_api(client):
    fid = client.get("/api/dashboard", headers=ADMIN).json()["flights"][0]["flight_id"]
    evs = [{"type": "BAG_CHECKED", "tag_id": "TT1", "passenger_id": "PX1", "flight_id": fid, "reader_id": "CHK-2"},
           {"type": "SCAN", "tag_id": "TT1", "reader_id": "SORT-A"},
           {"type": "SCAN", "tag_id": "TT1", "reader_id": "MU-05", "ts": now_ms() + 10}]
    r = client.post("/api/events", json=evs, headers=INGEST).json()
    assert r["accepted"] == 3 and [a["type"] for a in r["alerts"]] == ["MISROUTE"]
    d = client.get("/api/dashboard", headers=ADMIN).json()
    assert d["summary"]["MISROUTED"] == 1
    aid = d["alerts"][0]["alert_id"]
    assert client.post(f"/api/alerts/{aid}/resolve", headers=ADMIN).status_code == 200
    assert client.post("/api/alerts/nope/resolve", headers=ADMIN).status_code == 404


def test_simulator_start_stop_and_auto_stop(client, monkeypatch):
    assert client.post("/api/sim/start", headers=ADMIN).json()["running"] is True
    assert client.get("/api/dashboard", headers=ADMIN).json()["sim"]["running"] is True
    assert client.post("/api/sim/stop", headers=ADMIN).json()["running"] is False
    simulator.start()
    st = simulator.state()
    st["stop_at"] = now_ms() - 1
    S.get_store().put_sim("state", st)
    assert simulator.status()["running"] is False  # expired = off
    assert simulator.run_for(1)["ran"] == 0


def test_only_one_simulator_runner_at_a_time(client):
    store = S.get_store()
    assert store.acquire_lock("sim", "other", 60_000, now_ms())
    simulator.start()
    assert simulator.run_for(1) == {"ran": 0, "reason": "another runner holds the lock"}
    store.release_lock("sim", "other")
    assert simulator.run_for(0.2)["ran"] == 1


def test_step_conflict_publishes_nothing(client, monkeypatch):
    simulator.start()
    store = S.get_store()
    real_put = store.put_sim
    calls = {"n": 0}

    def racing_put(key, value):
        if key == "state" and calls["n"] == 0:
            calls["n"] += 1
            other = store.get_sim("state")
            real_put("state", other)  # someone else committed first
        return real_put(key, value)

    monkeypatch.setattr(store, "put_sim", racing_put)
    before = len(store.list_bags())
    assert simulator.step().get("skipped") == "concurrent step"
    assert len(store.list_bags()) == before
