"""CloudWatch: only important lines are written, and the dashboard can read them back."""
import json
import os
import time

import pytest

moto = pytest.importorskip("moto")

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")


def test_local_mode_says_not_connected():
    from fastapi.testclient import TestClient
    from app.api import app
    body = TestClient(app).get("/api/cloudwatch").json()
    assert body["connected"] is False and "Local" in body["reason"]


def test_only_metrics_and_important_lines_are_logged(monkeypatch, capsys):
    from app import config as C, store as S, transport
    monkeypatch.setattr(C, "MODE", "aws")
    monkeypatch.setattr(C, "ALERT_TOPIC_ARN", "")
    monkeypatch.setattr(C, "STREAM_NAME", "")
    monkeypatch.setattr(S, "_store", S.MemoryStore())
    from app import simulator
    monkeypatch.setattr(C, "MODE", "local")
    simulator.reset()
    monkeypatch.setattr(C, "MODE", "aws")
    capsys.readouterr()
    fid = S.get_store().list_flights()[0]["flight_id"]
    transport.run_engine([
        {"type": "BAG_CHECKED", "tag_id": "T1", "passenger_id": "P1", "passenger_name": "A", "flight_id": fid,
         "reader_id": "CHK-1", "ts": int(time.time() * 1000)},
        {"type": "SCAN", "tag_id": "GHOST1", "reader_id": "SORT-A", "ts": int(time.time() * 1000)},
    ])
    lines = [json.loads(ln) for ln in capsys.readouterr().out.strip().splitlines()]
    emf = [ln for ln in lines if "_aws" in ln]
    assert len(emf) == 1 and emf[0]["EventsProcessed"] == 2 and "CriticalAlerts" in emf[0]
    others = [ln for ln in lines if "_aws" not in ln]
    assert all(ln["level"] in ("WARN", "ERROR") for ln in others)  # nothing chatty
    monkeypatch.setattr(S, "_store", None)


def test_dashboard_reads_metrics_alarms_and_logs_from_cloudwatch(monkeypatch):
    import boto3
    from fastapi.testclient import TestClient
    from app import config as C, observability as O
    from app.api import app
    with moto.mock_aws():
        monkeypatch.setattr(C, "MODE", "aws")
        monkeypatch.setattr(C, "STACK_NAME", "cloudnex-baggage")
        monkeypatch.setattr(C, "LOG_GROUP", "/cloudnex/cloudnex-baggage")
        monkeypatch.setattr(O, "_cache", {"at": 0.0, "key": None, "body": None})
        cw = boto3.client("cloudwatch")
        cw.put_metric_data(Namespace="CloudNex/Baggage", MetricData=[
            {"MetricName": "EventsProcessed", "Value": 120, "Unit": "Count"},
            {"MetricName": "AlertsRaised", "Value": 4, "Unit": "Count"}])
        cw.put_metric_alarm(AlarmName="cloudnex-baggage-Api5xxAlarm-X1Y2", MetricName="5xx", Namespace="AWS/ApiGateway",
                            Statistic="Sum", Period=60, EvaluationPeriods=1, Threshold=1,
                            ComparisonOperator="GreaterThanOrEqualToThreshold")
        cw.put_metric_alarm(AlarmName="someone-else-alarm", MetricName="x", Namespace="y", Statistic="Sum",
                            Period=60, EvaluationPeriods=1, Threshold=1, ComparisonOperator="GreaterThanThreshold")
        logs = boto3.client("logs")
        logs.create_log_group(logGroupName="/cloudnex/cloudnex-baggage")
        logs.create_log_stream(logGroupName="/cloudnex/cloudnex-baggage", logStreamName="s")
        now = int(time.time() * 1000)
        logs.put_log_events(logGroupName="/cloudnex/cloudnex-baggage", logStreamName="s", logEvents=[
            {"timestamp": now - 2000, "message": json.dumps({"level": "WARN", "msg": "alert", "fn": "api",
                                                            "type": "MISROUTE", "severity": "high", "tag": "T9", "flight": "AI-505"})},
            {"timestamp": now - 1000, "message": json.dumps({"level": "ERROR", "msg": "SNS publish failed", "fn": "sim"})}])

        monkeypatch.setenv("ADMIN_KEY", "k")
        assert TestClient(app).get("/api/cloudwatch").status_code == 401
        body = TestClient(app).get("/api/cloudwatch", headers={"X-Admin-Key": "k"}).json()
        assert body["connected"] is True
        assert body["app"]["events"] == 120 and body["app"]["alerts"] == 4
        assert body["alarms"] == [{"name": "Api 5xx", "state": body["alarms"][0]["state"], "since": body["alarms"][0]["since"]}]
        msgs = [ln["msg"] for ln in body["logs"]]
        assert any("MISROUTE" in m and "T9" in m for m in msgs) and "SNS publish failed" in msgs
        assert body["links"]["dashboard"].endswith("cloudnex-baggage-ops")
        assert "problems" not in body, body.get("problems")


def test_alarm_labels():
    from app.observability import _alarm_label
    assert _alarm_label("cloudnex-baggage-ApiErrorsAlarm-ABC") == "Api Errors"
    assert _alarm_label("cloudnex-baggage-Api5xxAlarm-ABC") == "Api 5xx"
    assert _alarm_label("cloudnex-baggage-ThrottlesAlarm-Z") == "Throttles"
