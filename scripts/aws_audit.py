#!/usr/bin/env python3
"""Audit the deployed stack's real AWS resources against what the design promises.

Prints PASS / WARN / FAIL per check and a markdown summary (--summary file).
Exits non-zero if any FAIL. Read-only: it only calls Describe/Get/List APIs.

  python scripts/aws_audit.py --stack cloudnex-baggage --region ap-south-1
"""
import argparse
import json
import sys

import boto3

rows = []


def rec(status, area, name, detail=""):
    rows.append((status, area, name, str(detail)))
    print(f"{status:<4}  [{area}] {name}{('  - ' + str(detail)) if detail else ''}", flush=True)


def ok(area, name, cond, detail="", warn=False):
    rec("PASS" if cond else ("WARN" if warn else "FAIL"), area, name, detail)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--stack", default="cloudnex-baggage")
    p.add_argument("--region", default="ap-south-1")
    p.add_argument("--summary", default="")
    a = p.parse_args()
    s = boto3.Session(region_name=a.region)
    cfn, lam, ddb = s.client("cloudformation"), s.client("lambda"), s.client("dynamodb")
    logs, cw, sns, sm = s.client("logs"), s.client("cloudwatch"), s.client("sns"), s.client("secretsmanager")
    events, apigw = s.client("events"), s.client("apigatewayv2")

    # ---------- Stack ----------
    st = cfn.describe_stacks(StackName=a.stack)["Stacks"][0]
    ok("Stack", "status is complete", st["StackStatus"] in ("CREATE_COMPLETE", "UPDATE_COMPLETE"), st["StackStatus"])
    params = {x["ParameterKey"]: x["ParameterValue"] for x in st.get("Parameters", [])}
    rec("INFO", "Stack", "parameters", ", ".join(f"{k}={v or '-'}" for k, v in sorted(params.items())))
    res = {}
    for page in cfn.get_paginator("list_stack_resources").paginate(StackName=a.stack):
        for r in page["StackResourceSummaries"]:
            res[r["LogicalResourceId"]] = r
    bad = [k for k, r in res.items() if not r["ResourceStatus"].endswith("COMPLETE")]
    ok("Stack", f"all {len(res)} resources healthy", not bad, ", ".join(bad))
    outputs = {o["OutputKey"]: o["OutputValue"] for o in st.get("Outputs", [])}
    need = ["ApiUrl", "OpsDashboardUrl", "LiveCloudWatchJson", "AppLogGroupName", "AlarmsUrl", "AdminKeySecretName"]
    ok("Stack", "outputs present", all(k in outputs for k in need), ", ".join(k for k in need if k not in outputs))

    try:  # has anything been changed by hand in the console since the last deploy?
        import time
        did = cfn.detect_stack_drift(StackName=a.stack)["StackDriftDetectionId"]
        for _ in range(60):
            d = cfn.describe_stack_drift_detection_status(StackDriftDetectionId=did)
            if d["DetectionStatus"] != "DETECTION_IN_PROGRESS":
                break
            time.sleep(3)
        drifted = [x["LogicalResourceId"] for x in cfn.describe_stack_resource_drifts(
            StackName=a.stack, StackResourceDriftStatusFilters=["MODIFIED", "DELETED"])["StackResourceDrifts"]]
        ok("Stack", "no drift from the template (nothing changed by hand)", d.get("StackDriftStatus") == "IN_SYNC" and not drifted,
           f"{d.get('StackDriftStatus')} {', '.join(drifted)}", warn=True)
    except Exception as exc:
        rec("WARN", "Stack", "drift detection could not run", type(exc).__name__)

    def phys(logical):
        return res[logical]["PhysicalResourceId"] if logical in res else None

    # ---------- Lambda ----------
    log_group = outputs.get("AppLogGroupName", f"/cloudnex/{a.stack}")
    fns = {k: phys(k) for k in ("ApiFunction", "SweepFunction", "SimFunction", "StreamProcessorFunction", "PushFunction", "WsFunction") if phys(k)}
    for logical, name in fns.items():
        c = lam.get_function_configuration(FunctionName=name)
        area = f"Lambda {logical.replace('Function', '')}"
        ok(area, "active and last update successful", c.get("State") == "Active" and c.get("LastUpdateStatus") == "Successful",
           f"{c.get('State')}/{c.get('LastUpdateStatus')}")
        ok(area, "python3.12 on arm64 (Graviton)", c["Runtime"] == "python3.12" and c["Architectures"] == ["arm64"],
           f"{c['Runtime']} {c['Architectures']}")
        lc = c.get("LoggingConfig", {})
        ok(area, "JSON logs, system WARN, shared log group",
           lc.get("LogFormat") == "JSON" and lc.get("SystemLogLevel") == "WARN" and lc.get("LogGroup") == log_group,
           json.dumps(lc))
        ok(area, "X-Ray tracing on", c.get("TracingConfig", {}).get("Mode") == "Active", c.get("TracingConfig"))
        env = c.get("Environment", {}).get("Variables", {})
        ok(area, "no plaintext keys in environment", not any(k in env for k in ("ADMIN_KEY", "INGEST_KEY")))
        ok(area, "keys referenced from Secrets Manager", "ADMIN_KEY_SECRET_ARN" in env and "INGEST_KEY_SECRET_ARN" in env)
        rec("INFO", area, "memory / timeout", f"{c['MemorySize']} MB / {c['Timeout']} s, code {c['CodeSize'] // 1024} KB")

    # ---------- DynamoDB ----------
    table = phys("GlobalBaggageTable") or phys("BaggageTable")
    t = ddb.describe_table(TableName=table)["Table"]
    ok("DynamoDB", "table active, on-demand billing", t["TableStatus"] == "ACTIVE"
       and t.get("BillingModeSummary", {}).get("BillingMode") == "PAY_PER_REQUEST", t["TableStatus"])
    ok("DynamoDB", "encrypted at rest", t.get("SSEDescription", {}).get("Status") in ("ENABLED", None),
       t.get("SSEDescription", {}).get("SSEType", "AWS owned key"))
    pitr = ddb.describe_continuous_backups(TableName=table)["ContinuousBackupsDescription"]
    ok("DynamoDB", "point-in-time recovery on",
       pitr["PointInTimeRecoveryDescription"]["PointInTimeRecoveryStatus"] == "ENABLED")
    ttl = ddb.describe_time_to_live(TableName=table)["TimeToLiveDescription"]
    ok("DynamoDB", "TTL on expires_at", ttl.get("TimeToLiveStatus") == "ENABLED" and ttl.get("AttributeName") == "expires_at",
       ttl.get("TimeToLiveStatus"))
    ok("DynamoDB", "gsi1 index active", any(g["IndexName"] == "gsi1" and g["IndexStatus"] == "ACTIVE"
                                            for g in t.get("GlobalSecondaryIndexes", [])))
    dp = t.get("DeletionProtectionEnabled")
    ok("DynamoDB", "deletion protection", dp, "on" if dp else "off (the table can be deleted)", warn=True)
    rec("INFO", "DynamoDB", "items / size", f"{t.get('ItemCount')} items, {t.get('TableSizeBytes', 0) // 1024} KB "
        "(refreshed by AWS about every 6 h)")

    # ---------- Logs ----------
    g = [x for x in logs.describe_log_groups(logGroupNamePrefix=log_group)["logGroups"] if x["logGroupName"] == log_group]
    ok("Logs", f"{log_group} exists with 7-day retention", g and g[0].get("retentionInDays") == 7,
       g and g[0].get("retentionInDays"))
    if g:
        rec("INFO", "Logs", "stored", f"{g[0].get('storedBytes', 0) // 1024} KB")
    old = []
    for page in logs.get_paginator("describe_log_groups").paginate(logGroupNamePrefix=f"/aws/lambda/{a.stack}-"):
        old += page["logGroups"]
    ok("Logs", "old per-function log groups cleaned up", not old,
       f"{len(old)} left, no expiry: " + ", ".join(x["logGroupName"].split("/")[-1] for x in old), warn=True)

    # ---------- Alarms ----------
    alarms = cw.describe_alarms(AlarmNamePrefix=a.stack)["MetricAlarms"]
    ok("Alarms", "5 alarms exist", len(alarms) >= 5, len(alarms))
    ops = phys("OpsTopic")
    ok("Alarms", "all actions enabled and notify the ops topic",
       all(x["ActionsEnabled"] and ops in x.get("AlarmActions", []) for x in alarms))
    firing = [x["AlarmName"] for x in alarms if x["StateValue"] == "ALARM"]
    ok("Alarms", "none firing", not firing, ", ".join(firing))
    dash = cw.list_dashboards(DashboardNamePrefix=f"{a.stack}-ops")["DashboardEntries"]
    ok("Alarms", "ops dashboard exists", bool(dash))

    # ---------- SNS ----------
    for logical, encrypted in (("AlertTopic", True), ("OpsTopic", False)):
        arn = phys(logical)
        attrs = sns.get_topic_attributes(TopicArn=arn)["Attributes"]
        if encrypted:
            ok("SNS", f"{logical} encrypted (KMS)", bool(attrs.get("KmsMasterKeyId")), attrs.get("KmsMasterKeyId"))
        subs = sns.list_subscriptions_by_topic(TopicArn=arn)["Subscriptions"]
        confirmed = [x for x in subs if x["SubscriptionArn"].startswith("arn:")]
        ok("SNS", f"{logical} has a confirmed subscriber", bool(confirmed),
           f"{len(confirmed)} confirmed, {len(subs) - len(confirmed)} pending" if subs else "no subscribers yet", warn=True)

    # ---------- Secrets ----------
    for logical in ("AdminKeySecret", "IngestKeySecret"):
        d = sm.describe_secret(SecretId=phys(logical))
        ok("Secrets", f"{d['Name']} exists", not d.get("DeletedDate"))

    # ---------- Schedules ----------
    rules = [r for r in res if res[r]["ResourceType"] == "AWS::Events::Rule"]
    for r in rules:
        d = events.describe_rule(Name=phys(r))
        ok("Schedules", f"{r} enabled", d["State"] == "ENABLED", d.get("ScheduleExpression"))
    ok("Schedules", "sweep + simulator schedules found", len(rules) >= 2, len(rules))

    # ---------- API Gateway ----------
    api_id = phys("HttpApi")
    stages = apigw.get_stages(ApiId=api_id)["Items"]
    drs = stages[0].get("DefaultRouteSettings", {}) if stages else {}
    ok("API Gateway", "throttling set (100 rps, burst 200)",
       drs.get("ThrottlingRateLimit") == 100 and drs.get("ThrottlingBurstLimit") == 200, drs)

    # ---------- Sign-in and live updates ----------
    idp = s.client("cognito-idp")
    pool = idp.describe_user_pool(UserPoolId=phys("UserPool"))["UserPool"]
    ok("Sign-in", "Cognito user pool: email sign-in, verified email, 8+ char passwords",
       pool.get("UsernameAttributes") == ["email"] and "email" in pool.get("AutoVerifiedAttributes", [])
       and pool["Policies"]["PasswordPolicy"]["MinimumLength"] >= 8)
    groups = [g["GroupName"] for g in idp.list_groups(UserPoolId=phys("UserPool"))["Groups"]]
    ok("Sign-in", "staff group exists", "staff" in groups, groups)
    client = idp.describe_user_pool_client(UserPoolId=phys("UserPool"), ClientId=phys("UserPoolClient"))["UserPoolClient"]
    ok("Sign-in", "browser client has no secret, token revocation on", not client.get("ClientSecret")
       and client.get("EnableTokenRevocation"))
    staff_users = idp.list_users_in_group(UserPoolId=phys("UserPool"), GroupName="staff").get("Users", [])
    ok("Sign-in", "at least one staff account", bool(staff_users), f"{len(staff_users)} staff", warn=True)
    stage = apigw.get_stages(ApiId=phys("LiveApi"))["Items"]
    ok("Live updates", "WebSocket API deployed (stage live)", any(x["StageName"] == "live" for x in stage))
    maps = lam.list_event_source_mappings(FunctionName=phys("PushFunction"))["EventSourceMappings"]
    ok("Live updates", "push Lambda reads the table's change stream", any(m["State"] == "Enabled" for m in maps),
       ", ".join(m["State"] for m in maps))
    attrs = sns.get_topic_attributes(TopicArn=phys("CustomerTopic"))["Attributes"]
    ok("Live updates", "customer email topic encrypted (KMS)", bool(attrs.get("KmsMasterKeyId")))

    # ---------- GitHub deploy role ----------
    try:
        role = s.client("iam").get_role(RoleName="cloudnex-github-deploy")["Role"]
        trust = json.dumps(role["AssumeRolePolicyDocument"])
        ok("CI/CD", "GitHub OIDC role trusts only this repo", "token.actions.githubusercontent.com" in trust
           and "srujanmh/cloudnex-baggage-tracker" in trust and '"*"' not in trust.split("sub")[-1][:80])
    except Exception as exc:
        rec("WARN", "CI/CD", "could not read the GitHub deploy role", type(exc).__name__)

    # ---------- Optional parts ----------
    ok("Optional", "Kinesis stream", "EventStream" in res, "off (UseKinesis=false, waiting on account verification)", warn=True)
    ok("Optional", "CloudFront dashboard hosting", "DashboardCDN" in res, "off (EnableCdn=false; the API serves the dashboard)",
       warn=True)
    ok("Optional", "DR replica", "GlobalBaggageTable" in res, "off (DRRegion not set)", warn=True)

    fails = [r for r in rows if r[0] == "FAIL"]
    warns = [r for r in rows if r[0] == "WARN"]
    passes = [r for r in rows if r[0] == "PASS"]
    print(f"\n{len(passes)} passed, {len(warns)} warnings, {len(fails)} failed")
    if a.summary:
        with open(a.summary, "a") as f:
            f.write(f"\n## AWS resource audit: {len(passes)} passed, {len(warns)} warnings, {len(fails)} failed\n\n")
            f.write("| Result | Area | Check | Detail |\n|---|---|---|---|\n")
            for r in rows:
                icon = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌", "INFO": "ℹ️"}[r[0]]
                f.write(f"| {icon} | {r[1]} | {r[2]} | {r[3].replace('|', '/')[:160]} |\n")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
