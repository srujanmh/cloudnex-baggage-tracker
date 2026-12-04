"""What goes to CloudWatch, and reading it back for the dashboard.

Only important data is written:
  * three-plus-one metrics through the Embedded Metric Format (EventsProcessed,
    AlertsRaised, CriticalAlerts, EngineLatencyMs),
  * one structured WARN line per critical/high alert,
  * ERROR lines for real failures.
Lambda's own START/END/REPORT lines are dropped by the function logging config
(SystemLogLevel=WARN), and the log group keeps 7 days.

cloudwatch_summary() reads metrics, alarm states and the recent important log
lines straight from CloudWatch so the dashboard can show them.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone

from . import config as C

NAMESPACE = "CloudNex/Baggage"
WINDOW_MIN = 60
LOG_WINDOW_MIN = 30
_FN = os.getenv("AWS_LAMBDA_FUNCTION_NAME", "local")
_cache = {"at": 0.0, "key": None, "body": None}
CACHE_SECONDS = 30


def _role():
    """Short name of the running function: api / sweep / sim / stream / local."""
    for role in ("Api", "Sweep", "Sim", "Stream"):
        if f"-{role}" in _FN:
            return role.lower()
    return _FN


def log(level: str, msg: str, **fields):
    """One JSON line. Lambda passes JSON lines through as they are."""
    print(json.dumps({"level": level, "msg": msg, "fn": _role(), **fields}, default=str))


def emit_metrics(events=0, alerts=None, latency_ms=None):
    if C.MODE != "aws":
        return
    alerts = alerts or []
    critical = sum(1 for a in alerts if a.get("severity") == "critical")
    names = [{"Name": "EventsProcessed", "Unit": "Count"}, {"Name": "AlertsRaised", "Unit": "Count"},
             {"Name": "CriticalAlerts", "Unit": "Count"}]
    body = {"EventsProcessed": events, "AlertsRaised": len(alerts), "CriticalAlerts": critical}
    if latency_ms is not None:
        names.append({"Name": "EngineLatencyMs", "Unit": "Milliseconds"})
        body["EngineLatencyMs"] = latency_ms
    print(json.dumps({"_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [
        {"Namespace": NAMESPACE, "Dimensions": [[]], "Metrics": names}]}, **body}))


def log_alerts(alerts):
    """Critical and high alerts are the operational facts worth keeping in the logs."""
    if C.MODE != "aws":
        return
    for a in alerts:
        if a.get("severity") in ("critical", "high"):
            log("WARN", "alert", type=a.get("type"), severity=a.get("severity"),
                tag=a.get("tag_id"), flight=a.get("flight_id"), alert_id=a.get("alert_id"))


# ---------------------------------------------------------------- reading back

def _functions():
    names = {"API": _FN if _FN != "local" else "",
             "Simulator": C.SIM_FUNCTION_NAME,
             "Sweep": os.getenv("SWEEP_FUNCTION_NAME", ""),
             "Stream": os.getenv("STREAM_FUNCTION_NAME", ""),
             "Live push": os.getenv("PUSH_FUNCTION_NAME", ""),
             "WebSocket": os.getenv("WS_FUNCTION_NAME", "")}
    return {k: v for k, v in names.items() if v}


def _queries(api_id):
    q = []

    def add(qid, ns, metric, stat, dims=None):
        q.append({"Id": qid, "ReturnData": True, "MetricStat": {
            "Metric": {"Namespace": ns, "MetricName": metric,
                       "Dimensions": [{"Name": k, "Value": v} for k, v in (dims or {}).items()]},
            "Period": WINDOW_MIN * 60, "Stat": stat}})

    add("events", NAMESPACE, "EventsProcessed", "Sum")
    add("alerts", NAMESPACE, "AlertsRaised", "Sum")
    add("critical", NAMESPACE, "CriticalAlerts", "Sum")
    add("engine_p95", NAMESPACE, "EngineLatencyMs", "p95")
    if api_id:
        add("api_count", "AWS/ApiGateway", "Count", "Sum", {"ApiId": api_id})
        add("api_5xx", "AWS/ApiGateway", "5xx", "Sum", {"ApiId": api_id})
        add("api_4xx", "AWS/ApiGateway", "4xx", "Sum", {"ApiId": api_id})
        add("api_p95", "AWS/ApiGateway", "Latency", "p95", {"ApiId": api_id})
    for i, name in enumerate(_functions().values()):
        dims = {"FunctionName": name}
        add(f"f{i}_inv", "AWS/Lambda", "Invocations", "Sum", dims)
        add(f"f{i}_err", "AWS/Lambda", "Errors", "Sum", dims)
        add(f"f{i}_thr", "AWS/Lambda", "Throttles", "Sum", dims)
        add(f"f{i}_p95", "AWS/Lambda", "Duration", "p95", dims)
    return q


def _num(values, qid, digits=0):
    v = values.get(qid)
    if v is None:
        return 0 if digits == 0 else None
    return int(round(v)) if digits == 0 else round(v, digits)


def _links():
    r, stack = os.getenv("AWS_REGION", "ap-south-1"), C.STACK_NAME
    base = f"https://{r}.console.aws.amazon.com/cloudwatch/home?region={r}"
    group = C.LOG_GROUP.replace("/", "$252F")
    return {"dashboard": f"{base}#dashboards/dashboard/{stack}-ops",
            "alarms": f"{base}#alarmsV2:?search={stack}",
            "logs": f"{base}#logsV2:log-groups/log-group/{group}"}


def cloudwatch_summary(api_id: str = ""):
    if C.MODE != "aws":
        return {"connected": False, "reason": "Local demo mode: CloudWatch figures appear on the AWS deployment."}
    key = api_id or ""
    if _cache["body"] is not None and _cache["key"] == key and time.time() - _cache["at"] < CACHE_SECONDS:
        return _cache["body"]

    import boto3
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
    start = end - timedelta(minutes=WINDOW_MIN)
    body = {"connected": True, "region": os.getenv("AWS_REGION", ""), "window_min": WINDOW_MIN,
            "updated": int(time.time() * 1000), "links": _links(), "log_group": C.LOG_GROUP}
    problems = []

    try:
        cw = boto3.client("cloudwatch")
        values = {}
        res = cw.get_metric_data(MetricDataQueries=_queries(api_id), StartTime=start, EndTime=end)
        for r in res.get("MetricDataResults", []):
            if r.get("Values"):
                values[r["Id"]] = r["Values"][0]
        body["app"] = {"events": _num(values, "events"), "alerts": _num(values, "alerts"),
                       "critical": _num(values, "critical"), "engine_p95_ms": _num(values, "engine_p95", 1)}
        body["api"] = {"requests": _num(values, "api_count"), "errors_5xx": _num(values, "api_5xx"),
                       "errors_4xx": _num(values, "api_4xx"), "latency_p95_ms": _num(values, "api_p95", 0) or None}
        body["lambdas"] = [{"name": label, "invocations": _num(values, f"f{i}_inv"),
                            "errors": _num(values, f"f{i}_err"), "throttles": _num(values, f"f{i}_thr"),
                            "duration_p95_ms": _num(values, f"f{i}_p95", 1)}
                           for i, label in enumerate(_functions())]
    except Exception as exc:
        problems.append(f"metrics: {type(exc).__name__}")

    try:
        cw = boto3.client("cloudwatch")
        alarms = cw.describe_alarms(AlarmNamePrefix=C.STACK_NAME, AlarmTypes=["MetricAlarm"]).get("MetricAlarms", [])
        body["alarms"] = sorted(
            [{"name": _alarm_label(a["AlarmName"]), "state": a["StateValue"],
              "since": int(a["StateUpdatedTimestamp"].timestamp() * 1000)} for a in alarms],
            key=lambda a: (a["state"] != "ALARM", a["name"]))
    except Exception as exc:
        problems.append(f"alarms: {type(exc).__name__}")

    try:
        logs = boto3.client("logs")
        events, token = [], None
        for _ in range(5):  # newest lines matter; pages run oldest -> newest
            kw = {"nextToken": token} if token else {}
            res = logs.filter_log_events(
                logGroupName=C.LOG_GROUP, startTime=int((end - timedelta(minutes=LOG_WINDOW_MIN)).timestamp() * 1000),
                filterPattern='{ $.level = "WARN" || $.level = "ERROR" }', limit=500, **kw)
            events += res.get("events", [])
            token = res.get("nextToken")
            if not token:
                break
        lines = []
        for ev in events[-100:]:
            try:
                d = json.loads(ev["message"])
            except ValueError:
                continue
            msg = d.get("msg") or d.get("message") or ""
            if msg == "alert":
                msg = f"{d.get('severity', '').upper()} {d.get('type')} · bag {d.get('tag') or '-'} · {d.get('flight') or '-'}"
            elif isinstance(msg, dict):
                msg = msg.get("errorMessage") or json.dumps(msg)[:200]
            lines.append({"ts": ev["timestamp"], "level": d.get("level"), "fn": d.get("fn", ""), "msg": str(msg)[:200]})
        body["logs"] = sorted(lines, key=lambda line: line["ts"], reverse=True)[:15]
    except Exception as exc:
        problems.append(f"logs: {type(exc).__name__}")

    if problems:
        body["problems"] = problems
    _cache.update(at=time.time(), key=key, body=body)
    return body


def _alarm_label(name: str) -> str:
    """cloudnex-baggage-Api5xxAlarm-1AB2C3 -> Api 5xx"""
    core = name[len(C.STACK_NAME):].strip("-").split("-")[0]
    core = core[:-5] if core.endswith("Alarm") else core
    out = ""
    for i, ch in enumerate(core):
        if i and ch.isupper() and not core[i - 1].isupper():
            out += " "
        elif i and ch.isdigit() and not core[i - 1].isdigit():
            out += " "
        out += ch
    return out
