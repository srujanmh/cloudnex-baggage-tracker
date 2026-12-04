"""AWS Lambda entry points."""
import base64
import json

from . import engine
from .store import get_store
from .transport import notify, now_ms


def api_handler(event, context):
    """HTTP API -> FastAPI (via Mangum)."""
    from mangum import Mangum
    from .api import app
    global _mangum
    try:
        _mangum
    except NameError:
        _mangum = Mangum(app, lifespan="off")
    return _mangum(event, context)


def stream_handler(event, context):
    """Kinesis -> reconciliation engine (the Flink job in the architecture)."""
    store, raised, failures = get_store(), [], []
    for rec in event.get("Records", []):
        try:
            e = json.loads(base64.b64decode(rec["kinesis"]["data"]))
            raised += engine.process(e, store)
        except Exception as exc:  # report the record so Lambda retries just that one
            print(f"failed record {rec['kinesis'].get('sequenceNumber')}: {exc}")
            failures.append({"itemIdentifier": rec["kinesis"]["sequenceNumber"]})
            break  # keep per-bag ordering: retry from here
    notify(raised)
    return {"batchItemFailures": failures}


def sweep_handler(event, context):
    """EventBridge schedule -> flag bags that missed a checkpoint."""
    alerts = engine.sweep(get_store(), now_ms())
    notify(alerts)
    return {"delayed": len(alerts)}
