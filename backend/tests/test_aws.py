"""AWS-path tests with moto: API -> (Kinesis ->) engine -> DynamoDB, keys from Secrets Manager."""
import base64
import os

import pytest

moto = pytest.importorskip("moto")

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")


@pytest.fixture
def aws(monkeypatch):
    import boto3
    from app import auth, config as C, store as S
    monkeypatch.delenv("ADMIN_KEY", raising=False)
    monkeypatch.delenv("INGEST_KEY", raising=False)
    with moto.mock_aws():
        ddb = boto3.client("dynamodb")
        ddb.create_table(
            TableName="bags", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk", "gsi1pk", "gsi1sk")],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            GlobalSecondaryIndexes=[{"IndexName": "gsi1", "Projection": {"ProjectionType": "ALL"},
                                     "KeySchema": [{"AttributeName": "gsi1pk", "KeyType": "HASH"},
                                                   {"AttributeName": "gsi1sk", "KeyType": "RANGE"}]}])
        boto3.client("kinesis").create_stream(StreamName="events", ShardCount=1)
        sm = boto3.client("secretsmanager")
        admin = sm.create_secret(Name="admin", SecretString="adm-secret-1")["ARN"]
        ingest = sm.create_secret(Name="ingest", SecretString="ing-secret-1")["ARN"]
        monkeypatch.setattr(C, "MODE", "aws")
        monkeypatch.setattr(C, "STREAM_NAME", "events")
        monkeypatch.setattr(C, "ADMIN_KEY_SECRET_ARN", admin)
        monkeypatch.setattr(C, "INGEST_KEY_SECRET_ARN", ingest)
        monkeypatch.setattr(auth, "_cache", {})
        monkeypatch.setattr(S, "_store", S.DynamoStore("bags"))
        yield boto3.client("kinesis")
        monkeypatch.setattr(S, "_store", None)


ADMIN, INGEST = {"X-Admin-Key": "adm-secret-1"}, {"X-Api-Key": "ing-secret-1"}


def _drain(kinesis):
    """Feed everything in the stream to the stream Lambda, like the event source mapping."""
    from app.handlers import stream_handler
    shard = kinesis.describe_stream(StreamName="events")["StreamDescription"]["Shards"][0]["ShardId"]
    it = kinesis.get_shard_iterator(StreamName="events", ShardId=shard, ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
    recs = kinesis.get_records(ShardIterator=it)["Records"]
    event = {"Records": [{"kinesis": {"data": base64.b64encode(r["Data"]).decode(), "sequenceNumber": r["SequenceNumber"]}} for r in recs]}
    return stream_handler(event, None)


def test_keys_come_from_secrets_manager_and_fail_closed(aws, monkeypatch):
    from fastapi.testclient import TestClient
    from app import auth, config as C
    from app.api import app
    c = TestClient(app)
    assert c.post("/api/sim/reset").status_code == 401
    assert c.post("/api/sim/reset", headers=INGEST).status_code == 401
    assert c.post("/api/sim/reset", headers=ADMIN).json()["ok"]
    monkeypatch.setattr(C, "ADMIN_KEY_SECRET_ARN", "arn:aws:secretsmanager:ap-south-1:1:secret:missing")
    monkeypatch.setattr(auth, "_cache", {})
    assert c.post("/api/sim/reset", headers=ADMIN).status_code == 401  # unreadable secret = closed


def test_end_to_end_through_kinesis_and_dynamodb(aws):
    from fastapi.testclient import TestClient
    from app.api import app
    from app.store import get_store
    c = TestClient(app)
    assert c.post("/api/sim/reset", headers=ADMIN).json()["ok"]
    fid = c.get("/api/dashboard", headers=ADMIN).json()["flights"][0]["flight_id"]
    ev = {"type": "BAG_CHECKED", "tag_id": "T1", "passenger_id": "P1", "passenger_name": "Asha",
          "flight_id": fid, "reader_id": "CHK-1"}
    assert c.post("/api/events", json=ev, headers=INGEST).json()["accepted"] == 1
    assert _drain(aws) == {"batchItemFailures": []}
    bag = get_store().get_bag("T1")
    assert bag["next_reader"] == "SORT-A" and bag["status"] == "IN_TRANSIT"
    c.post("/api/events", json={"type": "SCAN", "tag_id": "T1", "reader_id": "SORT-A"}, headers=INGEST)
    c.post("/api/events", json={"type": "SCAN", "tag_id": "T1", "reader_id": "MU-05"}, headers=INGEST)
    _drain(aws)  # replays the whole stream: earlier events must be harmless the second time
    d = c.get("/api/dashboard", headers=ADMIN).json()
    assert d["summary"]["MISROUTED"] == 1 and d["summary"]["total_bags"] == 1
    assert [a["type"] for a in d["alerts"]].count("MISROUTE") == 1


def test_direct_mode_without_kinesis(aws, monkeypatch):
    """UseKinesis=false: the API Lambda runs the engine straight against DynamoDB."""
    from fastapi.testclient import TestClient
    from app import config as C
    from app.api import app
    monkeypatch.setattr(C, "STREAM_NAME", "")
    c = TestClient(app)
    c.post("/api/sim/reset", headers=ADMIN)
    fid = c.get("/api/dashboard", headers=ADMIN).json()["flights"][0]["flight_id"]
    c.post("/api/events", json={"type": "BAG_CHECKED", "tag_id": "D1", "passenger_id": "P9",
                                "flight_id": fid, "reader_id": "CHK-2"}, headers=INGEST)
    c.post("/api/events", json={"type": "SCAN", "tag_id": "D1", "reader_id": "SORT-A"}, headers=INGEST)
    r = c.post("/api/events", json={"type": "SCAN", "tag_id": "D1", "reader_id": "MU-05"}, headers=INGEST).json()
    assert r["alerts"][0]["type"] == "MISROUTE"


def test_dynamo_versioning_lock_and_simulator(aws, monkeypatch):
    from app import config as C, simulator
    from app.store import ConflictError, get_store
    monkeypatch.setattr(C, "STREAM_NAME", "")
    s = get_store()
    simulator.reset(running=False)
    s.put_bag({"tag_id": "V1", "flight_id": "6E-2134", "status": "IN_TRANSIT"})
    a, b = s.get_bag("V1"), s.get_bag("V1")
    s.put_bag(a)
    with pytest.raises(ConflictError):
        s.put_bag(b)
    with pytest.raises(ConflictError):
        s.put_bag({"tag_id": "V1", "flight_id": "6E-2134"})  # blind create over an existing bag
    assert s.acquire_lock("sim", "one", 60_000, 1_000)
    assert not s.acquire_lock("sim", "two", 60_000, 2_000)
    assert s.acquire_lock("sim", "two", 60_000, 70_000)  # expired lock can be taken over
    s.release_lock("sim", "two")
    import random
    random.seed(7)
    simulator.start()
    for _ in range(3):
        simulator.step()
    assert simulator.status()["running"] is True
    assert len(s.list_bags()) >= 1
