# CloudNex 2K26 · Real-Time Airport Baggage Reconciliation & Conveyor Routing Anomaly Tracker

**Team Void · GM University**

## Quick links

| What | Link |
|---|---|
| **Live dashboard** (opens on the sign-in page: 🧳 Passenger or 🛂 Staff) | https://vvn6akr49d.execute-api.ap-south-1.amazonaws.com |
| CloudWatch ops dashboard (AWS sign-in) | https://ap-south-1.console.aws.amazon.com/cloudwatch/home?region=ap-south-1#dashboards/dashboard/cloudnex-baggage-ops |
| CloudWatch alarms (AWS sign-in) | https://ap-south-1.console.aws.amazon.com/cloudwatch/home?region=ap-south-1#alarmsV2:?search=cloudnex-baggage |
| Live CloudWatch figures as JSON | https://vvn6akr49d.execute-api.ap-south-1.amazonaws.com/api/cloudwatch |
| Repository | https://github.com/srujanmh/cloudnex-baggage-tracker |
| Deploys, tests and audits | https://github.com/srujanmh/cloudnex-baggage-tracker/actions |
| Add a staff or passenger account | Actions → **add-staff** → Run workflow (email, name, role); Cognito emails a temporary password |
| Admin key / ingest key / staff access code | AWS Secrets Manager → `cloudnex-baggage/admin-key` · `ingest-key` · `staff-signup-code` → *Retrieve secret value* |

Region: **ap-south-1 (Mumbai)** · Stack: **`cloudnex-baggage`** · GitHub Actions deploys every push to `main`, signing in to AWS through an OIDC role, so no access keys are stored.

## Status (4 Dec 2026)

| Check | Result |
|---|---|
| Backend tests | 60 / 60 passed |
| Lint (ruff) · known vulnerabilities (pip-audit, npm audit) | clean · none |
| Browser test, local / live site | 61 / 61 · 69 / 69 passed |
| Live sign-in + real-time push test (real Cognito, throwaway accounts) | 18 / 18 passed · new alert on the staff board in 0.8 s |
| AWS resource audit (`audit` workflow) | 59 passed, 0 failed |
| Live API audit: every endpoint, key, sign-in rule, validation rule and alert type | 55 / 55 passed |
| Load test | ≈9,860 events/min, 0 errors, 42 / 42 misroutes caught |
| Waiting on AWS account verification | Kinesis, CloudFront hosting, DR replica |

RFID scan events from airport conveyors are streamed to AWS, where a rules engine tracks every bag against its planned route and its passenger's boarding status. Staff get alerts within seconds when a bag is misrouted, stuck, on the wrong aircraft, or belongs to a passenger who never boarded.

![Ops dashboard](docs/dashboard.png)

## What it does

| Detection | Trigger | Action raised |
|---|---|---|
| **Misroute** | Bag read at a make-up chute that isn't its flight's chute | Divert back through the sorter recirculation loop to the correct chute (path re-routing) |
| **Delayed / jam** | No read at the next checkpoint within 2.5× the expected travel time | Check the conveyor between the last and next reader |
| **Missed read** (`NO_READ`) | Bag shows up at a later reader, skipping one | Check the skipped RFID antenna |
| **Unaccompanied bag** | At gate close, the bag is loaded but its passenger did not board | Locate the bag in the hold and offload it before pushback |
| **Missed flight** | At gate close, the passenger boarded but the bag was not loaded | Rebook the bag on the next flight with a rush tag |
| **Wrong aircraft** | Bag scanned at another flight's loading point | Offload and transfer |
| **Unknown tag** | RFID read with no bag source message | Send to the problem-bag station |
| **Duplicate tag** | Same tag checked in for a different passenger or flight | Hold both bags for manual check |
| **Late check-in** | Bag checked in after its flight closed | Hold the bag and rebook it |

The engine is safe to replay: duplicate and out-of-order reads are ignored, every write is version-checked (optimistic locking), and alerts are written only after the bag's state is saved.

## Measured on the live stack

Load test (`.github/workflows/loadtest.yml`, 60 s at a 10,000 events/min target, whole bag journeys, 2% misroutes):

| Metric | Result |
|---|---|
| Events accepted | 10,096 in 61.4 s (**≈9,860 events/min**) |
| Errors | **0** of 167 requests |
| Misroutes detected | **42 of 42** injected |
| Engine time per event (p50) | **28 ms** |
| Latency per 60-event batch | p50 1.67 s · p95 2.07 s · p99 5.5 s |

## Architecture

![Architecture](docs/architecture.png)

```
RFID readers / gate scanners / airline DCS
        │  (edge gateway → HTTPS)
        ▼
 API Gateway (HTTP API) ──► FastAPI on Lambda ──► Kinesis Data Streams (on-demand, KMS)
                                                          │
                                                          ▼
                                     Stream processor Lambda (rules engine)
                                         │                       │
                                         ▼                       ▼
                               DynamoDB (single table,     SNS alert topic
                               PITR, optional global       (email / SMS / app)
                               table → DR region)
                                         ▲
     EventBridge rate(1 min) ─► Sweep Lambda (delay detection)
                                         │
 React dashboard ◄── CloudFront ◄── private S3 (OAC)   ◄── polls /api/dashboard
```

The Round 1 design uses Managed Apache Flink. For the build we run the same rules engine as a Kinesis-triggered Lambda, which gives the same per-bag ordering (partition key = bag tag) at a much lower cost for a demo. Moving to Flink later only changes the stream-processor component.

**Cloud requirements covered**
- **Scalable:** Kinesis on-demand, serverless Lambdas, DynamoDB on-demand.
- **Secure:**
  - private S3 bucket served through CloudFront OAC
  - KMS encryption on Kinesis, SNS and DynamoDB
  - least-privilege IAM per function
  - every write needs an ingest or admin key, generated into Secrets Manager (the API fails closed if it can't read them)
  - strict event validation and API Gateway throttling (100 req/s, burst 200)
  - optional `DeployInVpc=true`: Lambdas run in private subnets with no internet route, reaching AWS only through VPC endpoints for DynamoDB, Kinesis and SNS
- **Fault tolerant:**
  - idempotent, version-checked writes, so retries and replays never double-count
  - Kinesis retries with `ReportBatchItemFailures` and bisect-on-error
  - services run across multiple AZs
  - DynamoDB point-in-time recovery
- **Disaster recovery:** `DRRegion=ap-south-2` turns the table into a DynamoDB global table replicated to Hyderabad.
- **Cost:**
  - arm64 (Graviton) Lambdas
  - everything pay-per-use, no idle servers
  - `scripts/destroy.ps1` removes everything after the event

## Live configuration today

The deployed stack runs **API Gateway → FastAPI on Lambda → DynamoDB**, with SNS alerts, EventBridge schedules, Secrets Manager keys, and CloudWatch metrics, logs and alarms shown live in the dashboard. The dashboard is served by the same API. Three parts are switched off until AWS finishes verifying the new account, and each one is a single parameter:

| Parameter | What it turns on | Status |
|---|---|---|
| `UseKinesis=true` | Kinesis Data Streams in front of the rules engine (with a dead-letter queue) | waiting on account verification |
| `EnableCdn=true` | Private S3 + CloudFront (OAC) for the dashboard | waiting on account verification |
| `DRRegion=ap-south-2` | DynamoDB global-table replica in Hyderabad | region must be enabled |
| `DeployInVpc=true` | Lambdas in private subnets reaching AWS only through VPC endpoints | optional |

## Sign-in and real-time updates

| Who | How they get in | What they see |
|---|---|---|
| **Anyone** | just open the link | the **sign-in page** only. No board, no passenger data, and the API refuses the board, CloudWatch figures, alerts and bag lookups without a staff sign-in |
| **Passenger** | **🔒 Sign in → 🧳 Passenger → New passenger? Create account** (name, email, password, 6-digit email code); they join the Cognito **passengers** group automatically | **My bags**: each of their bags on a live tracker (checked in → sorting → gate belt → aircraft), plain-language updates, and optional email alerts. Only their own bags. |
| **Staff** | **🔒 Sign in → 🛂 Staff → New staff? Create staff account** with the **staff access code** (Secrets Manager → `cloudnex-baggage/staff-signup-code`); they join the **staff** group directly. Or invite them with the **add-staff** workflow | the full board with every control and full names |
| **Automation / CI** | admin key / ingest key headers | as before |

- **Choose your side.** The sign-in panel has **Passenger** and **Staff** buttons. A passenger account is refused on the Staff side and a staff account on the Passenger side. Real permissions are still enforced by the API on every request.
- **Sign-in** is **Amazon Cognito** (email + password, verified email, 8+ characters with a number). The browser sends the Cognito ID token; the API checks its signature (the pool's JWKS), issuer, audience, expiry and type. The `staff` group gives admin rights; a passenger's token cannot use staff routes.
- **Passengers get bags** by **booking a demo trip** (a bag is checked in for them on a real simulated flight and moves like any other) or by **claiming** a bag they already have with its tag + their surname.
- **Real-time:** every change to a bag and every new alert flows **DynamoDB stream → push Lambda → API Gateway WebSocket** to open browsers within about a second. Staff get board updates; each passenger only gets their own bags. Connecting without a valid token is refused. The page still polls slowly as a safety net.
- **Email alerts (Amazon SNS):** a passenger switches them on in *My bags*; AWS sends a one-time *Confirm subscription* email. After that they get an email when their bag is misrouted, delayed, on the wrong aircraft, offloaded, misses the flight, and when it is on board. One SNS topic with a per-passenger **filter policy**, so nobody receives anyone else's messages.
- **SMS** is not switched on: a new AWS account's SNS SMS is in a sandbox, and India also needs DLT sender registration.
- Accounts and open connections survive **Reset day**.

## Using the dashboard

- The link opens on the **sign-in page**. Staff choose **🛂 Staff** and sign in. The admin key still works in the same panel (AWS Secrets Manager → `cloudnex-baggage/admin-key` → *Retrieve secret value*); the browser remembers it until you lock again.
- **Start simulation** runs the airport on the server (check-ins, conveyor scans, boarding, gate closes). It stops by itself after 45 minutes, so nothing runs up a bill overnight. **Stop** and **Reset day** do what they say.
- The **Inject** buttons trigger each anomaly on demand: misroute, jam, no-show, unknown tag, clear jams. **Close gate** on a flight card runs reconciliation.
- **Mark handled** on an alert resolves it.

## Run locally (no AWS needed)

```powershell
# terminal 1
cd backend
pip install -r requirements-dev.txt
python -m uvicorn app.api:app --port 8000

# terminal 2
cd frontend
npm install
npm run dev        # http://localhost:5173
```

Locally, state is kept in memory, the simulation starts on its own, and the controls are unlocked. Set `ADMIN_KEY` / `INGEST_KEY` in the environment to try the locked mode.

## Deploy to AWS (ap-south-1)

Every push to `main` deploys through GitHub Actions (`deploy-aws`): it builds the dashboard, packages the Lambda for arm64, runs `sam deploy`, and then smoke-tests the live API (including that writes without a key are refused). After each successful deploy, `e2e-live` runs the full browser check against the live site.

To deploy from your own machine instead you need AWS CLI v2, AWS SAM CLI, Python 3.12 and Node 22+:

```powershell
./scripts/deploy.ps1 -AlertEmail you@example.com     # Windows
./scripts/deploy.sh cloudnex-baggage ap-south-1 you@example.com   # macOS/Linux
```

Confirm the SNS email to receive alerts. Tear down after the event with `./scripts/destroy.ps1` (it switches off the table's deletion protection first).

## Monitoring (CloudWatch)

CloudWatch keeps only what matters:
- **Metrics** (Embedded Metric Format, namespace `CloudNex/Baggage`): `EventsProcessed`, `AlertsRaised`, `CriticalAlerts`, `EngineLatencyMs`, plus the standard Lambda and API Gateway metrics.
- **Logs:** every function writes JSON to one log group, `/cloudnex/cloudnex-baggage`, kept for 7 days. Lambda's START/END/REPORT lines are dropped (`SystemLogLevel=WARN`). The app writes only one `WARN` line per critical/high alert and `ERROR` lines for real failures.
- **Alarms** (emailed to the ops address): API errors, background Lambda errors, API 5xx, API p95 latency over 2 s for 3 minutes, throttles.

Where to see it:
- **In the app:** the **AWS CloudWatch** panel shows the last hour's key metrics, every alarm's state, Lambda health and the latest important log lines. The API Lambda reads them straight from CloudWatch (read-only IAM, refreshed every 30 s) at `GET /api/cloudwatch`.
- **In AWS:** the `cloudnex-baggage-ops` dashboard (stack output `OpsDashboardUrl`) has the same metrics plus an "Important events" log table. Stack outputs `AlarmsUrl`, `AppLogGroupName` and `LiveCloudWatchJson` link the rest.
- **In GitHub:** each `deploy-aws` run's summary prints the CloudWatch figures and the stack outputs.

## API

Only `/api/health`, `/api/layout` and `/api/config` are public. Board reads need a staff sign-in or the admin key; passenger routes need a Cognito ID token (`Authorization: Bearer …`). Writes need a key in a header or a staff token:
- **Ingest key** `X-Api-Key`, from Secrets Manager `cloudnex-baggage/ingest-key`, for edge devices.
- **Admin key** `X-Admin-Key`, from `cloudnex-baggage/admin-key`, for staff actions. It also works for ingest.

| Method | Path | Key | Purpose |
|---|---|---|---|
| GET | `/api/health` · `/api/layout` | — | Status, airport layout |
| GET | `/api/dashboard` | admin or staff | Summary, flights, bags and alerts in one call |
| GET | `/api/cloudwatch` | admin or staff | Live CloudWatch metrics, alarm states and important log lines |
| GET | `/api/bags/{tag}` · `/api/alerts?limit=` | admin or staff | One bag with its route; recent alerts |
| GET | `/api/config` | — | Cognito pool/client IDs and the WebSocket URL for the browser |
| POST | `/api/staff/verify-code` · `/api/staff/join` | — · signed in | Check the staff access code · join the staff group with it |
| GET | `/api/me` | passenger | The signed-in passenger's bags, updates, bookable flights, email-alert status |
| POST | `/api/me/trip` · `/api/me/claim` · `/api/me/alerts` | passenger | Book a demo trip · claim a bag (tag + surname) · email alerts on/off |
| WS | `wss://…/live?token=<ID token>` | signed in | Real-time updates (refused without a valid token) |
| POST | `/api/events` | ingest | `BAG_CHECKED`, `SCAN`, `BOARDED`, `FLIGHT_CLOSE` (one event or a list of up to 500) |
| POST | `/api/alerts/{id}/resolve` | admin or staff | Mark an alert handled |
| POST | `/api/flights/{id}/close` | admin | Close the gate and run reconciliation |
| POST | `/api/sim/start` · `stop` · `reset` · `step` | admin | Simulator |
| POST | `/api/sim/inject/{misroute,jam,no_show,unknown_tag,clear_jams}` | admin | Trigger an anomaly |

Events are validated strictly: unknown fields, unknown readers, malformed IDs and timestamps outside the last 24 hours are rejected with 422.

Example scan from an edge gateway:

```bash
curl -X POST $API/api/events \
  -H 'content-type: application/json' -H "X-Api-Key: $INGEST_KEY" \
  -d '{"type":"SCAN","tag_id":"0098000001","reader_id":"SORT-A"}'
```

## Tests

```
cd backend && python -m pytest -q          # 60 tests
python scripts/e2e_dom_check.py --url http://localhost:5173 --admin-key <key>   # 61 browser checks locally, 69 on AWS
python scripts/api_audit.py --url <api-url> --admin-key <key> --ingest-key <key>   # 55 live API checks
python scripts/e2e_signin_live.py ...       # 18 live sign-in + push checks (the e2e-live workflow creates and deletes the test accounts)
```

- **Backend (56):** Cognito tokens (forged, expired, wrong audience/issuer/type refused), staff vs passenger rights, passengers see only their own bags, surname masking, trip booking and claiming, WebSocket connect rules, who receives which push, stale connections removed, emails only to opted-in owners; rules engine (every alert type, replays, out-of-order reads, gate-close idempotency, write conflicts), API auth on every write route, payload validation, simulator start/stop/auto-stop and locking, and AWS paths on moto (Secrets Manager, Kinesis → stream Lambda → DynamoDB, CloudWatch metrics/alarms/logs read-back, and that only metrics and WARN/ERROR lines are logged).
- **Browser (Playwright):** every panel and map element, the CloudWatch panel (live tiles, alarms, Lambda rows, alert lines arriving in the log), view-only mode, unlock, live simulation, each injected anomaly and its alert, filters, resolve, gate close and reconciliation, phone layout, and no console errors.
- CI (`ci`) runs the tests, lint and vulnerability scans on every push; `e2e-live` runs the browser checks against the deployed site after each deploy; `audit` checks every AWS resource and every live endpoint; `loadtest` measures throughput. Run the last two from the Actions tab.
