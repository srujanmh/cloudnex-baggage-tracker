"""Event ingestion and alert fan-out.

local: events go straight into the engine (same process).
aws:   events are written to Kinesis; the Kinesis-triggered Lambda runs the
       engine. Without a stream (UseKinesis=false) the API Lambda runs the engine
       directly against DynamoDB. Critical/high alerts are published to SNS.
"""
import json
import time

from . import config as C
from . import engine
from .store import get_store


def now_ms():
    return int(time.time() * 1000)


def publish_events(events):
    """Send a batch of events into the pipeline. Returns alerts raised (local mode only)."""
    for e in events:
        e.setdefault("ts", now_ms())
    if C.MODE == "aws" and C.STREAM_NAME:
        import boto3
        k = boto3.client("kinesis")
        for i in range(0, len(events), 500):
            chunk = events[i:i + 500]
            k.put_records(StreamName=C.STREAM_NAME, Records=[
                {"Data": json.dumps(e).encode(), "PartitionKey": e.get("tag_id") or e.get("flight_id") or "x"}
                for e in chunk])
        return []
    store, alerts = get_store(), []
    for e in events:
        alerts += engine.process(e, store)
    notify(alerts)
    return alerts


def notify(alerts):
    if C.MODE != "aws" or not C.ALERT_TOPIC_ARN:
        return
    import boto3
    sns = boto3.client("sns")
    for a in alerts:
        if a["severity"] in ("critical", "high"):
            sns.publish(TopicArn=C.ALERT_TOPIC_ARN, Subject=f"[{a['severity'].upper()}] {a['type']}"[:99],
                        Message=f"{a['message']}\nAction: {a['action']}")
