import pytest

from app import engine
from app.store import ConflictError, MemoryStore

T0 = 1_000_000


def setup():
    s = MemoryStore()
    s.put_flight({"flight_id": "6E-1", "dest": "DEL", "chute": "MU-01", "departure": T0 + 600_000, "status": "OPEN"})
    engine.process({"type": "BAG_CHECKED", "ts": T0, "tag_id": "B1", "passenger_id": "P1",
                    "passenger_name": "Asha", "flight_id": "6E-1", "reader_id": "CHK-1"}, s)
    return s


def scan(s, reader, ts, tag="B1"):
    return engine.process({"type": "SCAN", "ts": ts, "tag_id": tag, "reader_id": reader}, s)


def types(alerts):
    return [a["type"] for a in alerts]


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
    assert types(alerts) == ["MISROUTE"] and "MU-01" in alerts[0]["action"]
    bag = s.get_bag("B1")
    assert bag["status"] == "MISROUTED" and bag["next_reader"] == "SORT-A"
    scan(s, "SORT-A", T0 + 30_000)
    assert s.get_bag("B1")["next_reader"] == "MU-01"
    scan(s, "MU-01", T0 + 40_000)
    assert s.get_bag("B1")["status"] == "IN_TRANSIT"
    assert s.get_bag("B1")["next_reader"] == "LOAD-6E-1"


def test_second_misroute_still_points_to_the_flight_chute():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    scan(s, "MU-04", T0 + 20_000)
    scan(s, "SORT-A", T0 + 30_000)
    alerts = scan(s, "MU-05", T0 + 40_000)
    assert "expected MU-01" in alerts[0]["message"]
    assert s.get_bag("B1")["route"][-2:] == ["MU-01", "LOAD-6E-1"]


def test_missed_read_is_not_a_misroute():
    s = setup()
    alerts = scan(s, "MU-01", T0 + 20_000)  # sorter reader failed to read the tag
    assert types(alerts) == ["NO_READ"] and "SORT-A" in alerts[0]["action"]
    assert s.get_bag("B1")["status"] == "IN_TRANSIT"


def test_unaccompanied_bag_is_offloaded_at_gate_close():
    s = setup()
    for i, r in enumerate(["SORT-A", "MU-01", "LOAD-6E-1"]):
        scan(s, r, T0 + (i + 1) * 10_000)
    alerts = engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 60_000, "flight_id": "6E-1"}, s)
    assert types(alerts) == ["UNACCOMPANIED_BAG"] and alerts[0]["severity"] == "critical"
    assert s.get_bag("B1")["status"] == "OFFLOADED"


def test_missed_flight_when_passenger_boarded_but_bag_not_loaded():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    engine.process({"type": "BOARDED", "ts": T0 + 20_000, "passenger_id": "P1", "flight_id": "6E-1"}, s)
    alerts = engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 60_000, "flight_id": "6E-1"}, s)
    assert types(alerts) == ["MISSED_FLIGHT"]


def test_gate_close_replay_raises_nothing_twice():
    s = setup()
    for i, r in enumerate(["SORT-A", "MU-01", "LOAD-6E-1"]):
        scan(s, r, T0 + (i + 1) * 10_000)
    first = engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 60_000, "flight_id": "6E-1"}, s)
    again = engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 61_000, "flight_id": "6E-1"}, s)
    assert len(first) == 1 and again == [] and len(s.list_alerts()) == 1


def test_sweep_flags_delayed_bag_once_and_clears_on_next_read():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    late = s.get_bag("B1")["deadline"] + 1
    assert types(engine.sweep(s, late)) == ["DELAYED"]
    assert engine.sweep(s, late + 5_000) == []
    assert s.get_bag("B1")["status"] == "DELAYED"
    scan(s, "MU-01", late + 6_000)
    assert s.get_bag("B1")["status"] == "IN_TRANSIT"


def test_wrong_aircraft_and_unknown_tag():
    s = setup()
    assert types(scan(s, "SORT-A", T0 + 1, tag="ZZZ")) == ["UNKNOWN_TAG"]
    scan(s, "SORT-A", T0 + 10_000)
    scan(s, "MU-01", T0 + 20_000)
    assert types(scan(s, "LOAD-AI-9", T0 + 30_000)) == ["WRONG_AIRCRAFT"]


def test_duplicate_and_stale_reads_are_ignored():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    assert scan(s, "SORT-A", T0 + 11_000) == []
    assert scan(s, "CHK-1", T0 + 5_000) == []  # older than the last read
    assert s.get_bag("B1")["scans"] == 2 and s.get_bag("B1")["location"] == "SORT-A"


def test_replayed_checkin_does_not_reset_the_bag():
    s = setup()
    scan(s, "SORT-A", T0 + 10_000)
    again = engine.process({"type": "BAG_CHECKED", "ts": T0 + 12_000, "tag_id": "B1", "passenger_id": "P1",
                            "flight_id": "6E-1", "reader_id": "CHK-1"}, s)
    assert again == [] and s.get_bag("B1")["location"] == "SORT-A"
    clash = engine.process({"type": "BAG_CHECKED", "ts": T0 + 13_000, "tag_id": "B1", "passenger_id": "P2",
                            "flight_id": "6E-1", "reader_id": "CHK-2"}, s)
    assert types(clash) == ["DUPLICATE_TAG"]


def test_checkin_after_gate_close_is_flagged():
    s = setup()
    engine.process({"type": "FLIGHT_CLOSE", "ts": T0 + 1_000, "flight_id": "6E-1"}, s)
    late = engine.process({"type": "BAG_CHECKED", "ts": T0 + 2_000, "tag_id": "B9", "passenger_id": "P9",
                           "flight_id": "6E-1", "reader_id": "CHK-1"}, s)
    assert types(late) == ["LATE_CHECKIN"] and s.get_bag("B9") is None


class RacingStore(MemoryStore):
    """Simulates another writer updating the bag between our read and our write."""

    def __init__(self, races):
        super().__init__()
        self.races = races

    def put_bag(self, bag):
        if self.races > 0 and bag.get("_v"):
            self.races -= 1
            other = self.get_bag(bag["tag_id"])
            other["scans"] += 100
            super().put_bag(other)  # the competing write lands first
        super().put_bag(bag)


def test_concurrent_update_is_retried_not_lost():
    s = RacingStore(races=0)
    s.put_flight({"flight_id": "6E-1", "dest": "DEL", "chute": "MU-01", "departure": T0 + 600_000, "status": "OPEN"})
    engine.process({"type": "BAG_CHECKED", "ts": T0, "tag_id": "B1", "passenger_id": "P1",
                    "flight_id": "6E-1", "reader_id": "CHK-1"}, s)
    s.races = 1
    alerts = scan(s, "MU-04", T0 + 20_000)
    bag = s.get_bag("B1")
    assert bag["scans"] == 102  # the competing write survived and ours applied on top
    assert types(alerts) == ["NO_READ"] or types(alerts) == ["MISROUTE"]
    assert len(s.list_alerts()) == len(alerts)  # alerts written exactly once


def test_versioned_writes_reject_stale_copies():
    s = setup()
    a, b = s.get_bag("B1"), s.get_bag("B1")
    s.put_bag(a)
    with pytest.raises(ConflictError):
        s.put_bag(b)
