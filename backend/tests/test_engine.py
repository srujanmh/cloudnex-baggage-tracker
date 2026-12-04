from app import engine
from app.store import MemoryStore

T0 = 1_000_000


def setup():
    s = MemoryStore()
    s.put_flight({"flight_id": "6E-1", "dest": "DEL", "chute": "MU-01", "departure": T0 + 600_000, "status": "OPEN"})
    engine.process({"type": "BAG_CHECKED", "ts": T0, "tag_id": "B1", "passenger_id": "P1",
                    "passenger_name": "Asha", "flight_id": "6E-1", "reader_id": "CHK-1"}, s)
    return s


def scan(s, reader, ts, tag="B1"):
    return engine.process({"type": "SCAN", "ts": ts, "tag_id": tag, "reader_id": reader}, s)


def test_happy_path_reconciles():
    s = setup()
    assert scan(s, "SORT-A", T0 + 10_000) == []
    assert scan(s, "MU-01", T0 + 20_000) == []
    assert scan(s, "LOAD-6E-1", T0 + 30_000) == []
    engine.process({"type": "BOARDED", "ts": T0 + 40_000, "passenger_id": "P1", "flight_id": "6E-1"}, s)
    assert engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 50_000, "flight_id": "6E-1"}, s) == []
    assert s.get_bag("B1")["status"] == "RECONCILED"
    assert s.get_flight("6E-1")["reconciled"] == 1


def test_misroute_is_rerouted_back_to_correct_chute():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    alerts = scan(s, "MU-04", T0 + 20_000)
    assert [a["type"] for a in alerts] == ["MISROUTE"]
    assert "MU-01" in alerts[0]["action"]
    bag = s.get_bag("B1")
    assert bag["status"] == "MISROUTED" and bag["next_reader"] == "SORT-A"
    scan(s, "SORT-A", T0 + 30_000)
    assert s.get_bag("B1")["next_reader"] == "MU-01"
    scan(s, "MU-01", T0 + 40_000)
    assert s.get_bag("B1")["status"] == "IN_TRANSIT"


def test_unaccompanied_bag_is_offloaded_at_gate_close():
    s = setup()
    for i, r in enumerate(["SORT-A", "MU-01", "LOAD-6E-1"]):
        scan(s, r, T0 + (i + 1) * 10_000)
    alerts = engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 60_000, "flight_id": "6E-1"}, s)
    assert [a["type"] for a in alerts] == ["UNACCOMPANIED_BAG"]
    assert alerts[0]["severity"] == "critical"
    assert s.get_bag("B1")["status"] == "OFFLOADED"


def test_missed_flight_when_passenger_boarded_but_bag_not_loaded():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    engine.process({"type": "BOARDED", "ts": T0 + 20_000, "passenger_id": "P1", "flight_id": "6E-1"}, s)
    alerts = engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 60_000, "flight_id": "6E-1"}, s)
    assert [a["type"] for a in alerts] == ["MISSED_FLIGHT"]


def test_sweep_flags_delayed_bag_once():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    late = s.get_bag("B1")["deadline"] + 1
    assert [a["type"] for a in engine.sweep(s, late)] == ["DELAYED"]
    assert engine.sweep(s, late + 5_000) == []
    assert s.get_bag("B1")["status"] == "DELAYED"


def test_wrong_aircraft_and_unknown_tag():
    s = setup()
    assert scan(s, "SORT-A", T0 + 1, tag="ZZZ")[0]["type"] == "UNKNOWN_TAG"
    scan(s, "SORT-A", T0 + 10_000)
    scan(s, "MU-01", T0 + 20_000)
    assert scan(s, "LOAD-AI-9", T0 + 30_000)[0]["type"] == "WRONG_AIRCRAFT"


def test_duplicate_read_is_ignored():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    assert scan(s, "SORT-A", T0 + 11_000) == []
    assert s.get_bag("B1")["scans"] == 2
