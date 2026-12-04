"""AWS-path test with moto: API -> Kinesis -> stream Lambda -> DynamoDB."""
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
    from app import config as C, store as S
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
        monkeypatch.setattr(C, "MODE", "aws")
        monkeypatch.setattr(C, "STREAM_NAME", "events")
        monkeypatch.setattr(S, "_store", S.DynamoStore("bags"))
        yield boto3.client("kinesis")
        monkeypatch.setattr(S, "_store", None)


def _drain(kinesis):
    """Feed everything in the stream to the stream Lambda, like the event source mapping."""
    from app.handlers import stream_handler
    shard = kinesis.describe_stream(StreamName="events")["StreamDescription"]["Shards"][0]["ShardId"]
    it = kinesis.get_shard_iterator(StreamName="events", ShardId=shard, ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
    recs = kinesis.get_records(ShardIterator=it)["Records"]
    event = {"Records": [{"kinesis": {"data": base64.b64encode(r["Data"]).decode(), "sequenceNumber": r["SequenceNumber"]}} for r in recs]}
    return stream_handler(event, None)


def test_end_to_end_through_kinesis_and_dynamodb(aws):
    from fastapi.testclient import TestClient
    from app.api import app
    from app.store import get_store
    c = TestClient(app)
    assert c.post("/api/sim/reset").json()["ok"]
    fid = c.get("/api/dashboard").json()["flights"][0]["flight_id"]
    events = [
        {"type": "BAG_CHECKED", "tag_id": "T1", "passenger_id": "P1", "passenger_name": "Asha", "flight_id": fid, "reader_id": "CHK-1"},
    ]
    assert c.post("/api/events", json=events).json()["accepted"] == 1
    assert _drain(aws) == {"batchItemFailures": []}
    bag = get_store().get_bag("T1")
    assert bag["next_reader"] == "SORT-A" and bag["status"] == "IN_TRANSIT"
    c.post("/api/events", json={"type": "SCAN", "tag_id": "T1", "reader_id": "SORT-A"})
    c.post("/api/events", json={"type": "SCAN", "tag_id": "T1", "reader_id": "MU-05"})
    _drain(aws)
    d = c.get("/api/dashboard").json()
    assert d["summary"]["MISROUTED"] == 1
    assert any(a["type"] == "MISROUTE" for a in d["alerts"])
    assert c.post("/api/sim/step").status_code == 200


def test_direct_mode_without_kinesis(aws, monkeypatch):
    """UseKinesis=false: the API Lambda runs the engine straight against DynamoDB."""
    from fastapi.testclient import TestClient
    from app import config as C
    from app.api import app
    monkeypatch.setattr(C, "STREAM_NAME", "")
    c = TestClient(app)
    c.post("/api/sim/reset")
    fid = c.get("/api/dashboard").json()["flights"][0]["flight_id"]
    c.post("/api/events", json={"type": "BAG_CHECKED", "tag_id": "D1", "passenger_id": "P9",
                                "flight_id": fid, "reader_id": "CHK-2"})
    c.post("/api/events", json={"type": "SCAN", "tag_id": "D1", "reader_id": "SORT-A"})
    r = c.post("/api/events", json={"type": "SCAN", "tag_id": "D1", "reader_id": "MU-05"}).json()
    assert r["alerts"][0]["type"] == "MISROUTE"
    for _ in range(3):
        assert c.post("/api/sim/step").status_code == 200
    assert c.get("/api/dashboard").json()["summary"]["total_bags"] >= 1
