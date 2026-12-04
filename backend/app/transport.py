"""Event ingestion, alert fan-out and metrics.

aws + STREAM_NAME : events go to Kinesis; the stream-processor Lambda runs the engine.
aws, no stream    : the calling Lambda runs the engine directly against DynamoDB.
local             : the engine runs in-process against memory.
Critical/high alerts are published to SNS. On AWS, counts and engine latency are
emitted as CloudWatch metrics through the Embedded Metric Format (a log line).
"""
import json
import time

from . import config as C
from . import engine
from .store import get_store


def now_ms():
    return int(time.time() * 1000)


def emit_metrics(events=0, alerts=0, latency_ms=None):
    if C.MODE != "aws":
        return
    names = [{"Name": "EventsProcessed", "Unit": "Count"}, {"Name": "AlertsRaised", "Unit": "Count"}]
    body = {"EventsProcessed": events, "AlertsRaised": alerts}
    if latency_ms is not None:
        names.append({"Name": "EngineLatencyMs", "Unit": "Milliseconds"})
        body["EngineLatencyMs"] = latency_ms
    print(json.dumps({"_aws": {"Timestamp": now_ms(), "CloudWatchMetrics": [
        {"Namespace": "CloudNex/Baggage", "Dimensions": [[]], "Metrics": names}]}, **body}))


def run_engine(events):
    """Apply events in order; returns the alerts raised. Used by every path."""
    store, alerts = get_store(), []
    start = time.perf_counter()
    for e in events:
        alerts += engine.process(e, store)
    if events:
        emit_metrics(len(events), len(alerts), round((time.perf_counter() - start) * 1000 / len(events), 2))
    notify(alerts)
    return alerts


def publish_events(events):
    """Send a batch of events into the pipeline. Returns alerts raised (direct paths only)."""
    for e in events:
        e.setdefault("ts", now_ms())
    if C.MODE == "aws" and C.STREAM_NAME:
        import boto3
        k = boto3.client("kinesis")
        for i in range(0, len(events), 500):
            chunk = events[i:i + 500]
            records = [{"Data": json.dumps(e).encode(), "PartitionKey": e.get("tag_id") or e.get("flight_id") or "x"}
                       for e in chunk]
            for attempt in range(4):  # resend only the records Kinesis rejected
                r = k.put_records(StreamName=C.STREAM_NAME, Records=records)
                if not r.get("FailedRecordCount"):
                    break
                records = [rec for rec, res in zip(records, r["Records"]) if "ErrorCode" in res]
                time.sleep(0.2 * (2 ** attempt))
            else:
                raise RuntimeError(f"{len(records)} events could not be written to Kinesis")
        return []
    return run_engine(events)


def notify(alerts):
    if C.MODE != "aws" or not C.ALERT_TOPIC_ARN:
        return
    import boto3
    sns = boto3.client("sns")
    for a in alerts:
        if a["severity"] in ("critical", "high"):
            try:
                sns.publish(TopicArn=C.ALERT_TOPIC_ARN, Subject=f"[{a['severity'].upper()}] {a['type']}"[:99],
                            Message=f"{a['message']}\nAction: {a['action']}")
            except Exception as exc:  # the alert is already stored; a notification failure must not fail the event
                print(f"SNS publish failed for {a['alert_id']}: {exc}")
