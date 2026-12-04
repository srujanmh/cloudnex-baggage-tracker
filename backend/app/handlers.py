"""AWS Lambda entry points."""
import base64
import json

from . import engine
from .store import get_store
from .observability import emit_metrics, log
from .transport import notify, now_ms, run_engine

_mangum = None


def api_handler(event, context):
    """HTTP API -> FastAPI (via Mangum)."""
    global _mangum
    if _mangum is None:
        from mangum import Mangum
        from .api import app
        _mangum = Mangum(app, lifespan="off")
    return _mangum(event, context)


def stream_handler(event, context):
    """Kinesis -> rules engine (the Flink job in the architecture).

    Records are applied in order. On the first failure the rest of the batch is
    reported back so Lambda retries from that record, keeping per-bag order."""
    records, failures = event.get("Records", []), []
    for i, rec in enumerate(records):
        try:
            run_engine([json.loads(base64.b64decode(rec["kinesis"]["data"]))])
        except Exception as exc:
            log("ERROR", "stream record failed", sequence=rec["kinesis"].get("sequenceNumber"), error=str(exc))
            failures = [{"itemIdentifier": r["kinesis"]["sequenceNumber"]} for r in records[i:]]
            break
    return {"batchItemFailures": failures}


def sweep_handler(event, context):
    """EventBridge schedule (every minute) -> flag bags that missed a checkpoint."""
    alerts = engine.sweep(get_store(), now_ms())
    notify(alerts)
    emit_metrics(0, alerts)
    return {"delayed": len(alerts)}


def sim_handler(event, context):
    """EventBridge schedule (every minute) or a direct kick from /api/sim/start.
    Runs simulator steps until ~5 s before the Lambda times out, if the simulation is on."""
    from . import simulator
    seconds = max(0, context.get_remaining_time_in_millis() / 1000 - 5) if context else 50
    return simulator.run_for(seconds)


def ws_handler(event, context):
    """API Gateway WebSocket: $connect (checks the sign-in), $disconnect, $default."""
    from .push import ws_route
    return ws_route(event)


def push_handler(event, context):
    """DynamoDB stream (bag changes, new alerts) -> WebSocket push + customer emails."""
    from .push import stream_batch
    stream_batch(event.get("Records", []))
    return {"ok": True}
