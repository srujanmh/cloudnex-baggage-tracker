# CloudNex 2K26 · Real-Time Airport Baggage Reconciliation & Conveyor Routing Anomaly Tracker

**Team Void · GM University**

**Live on AWS (ap-south-1):** https://vvn6akr49d.execute-api.ap-south-1.amazonaws.com

GitHub Actions deploys every push to `main`. It signs in to AWS through an OIDC role, so no access keys are stored.

RFID scan events from airport conveyors are streamed to AWS, where a rules engine tracks every bag against its planned route and its passenger's boarding status. Staff get alerts within seconds when a bag is misrouted, stuck, on the wrong aircraft, or belongs to a passenger who never boarded.

![Ops dashboard](docs/dashboard.png)

## What it does

| Detection | Trigger | Action raised |
|---|---|---|
| **Misroute** | Bag read at a make-up chute that isn't its flight's chute | Divert back through the sorter recirculation loop to the correct chute (path re-routing) |
| **Delayed / jam** | No read at the next checkpoint within 2.5× the expected travel time | Check the conveyor between the last and next reader |
| **Unaccompanied bag** | At gate close, the bag is loaded but its passenger did not board | Locate the bag in the hold and offload it before pushback |
| **Missed flight** | At gate close, the passenger boarded but the bag was not loaded | Rebook the bag on the next flight with a rush tag |
| **Wrong aircraft** | Bag scanned at another flight's loading point | Offload and transfer |
| **Unknown tag** | RFID read with no bag source message | Send to the problem-bag station |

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
  - optional `DeployInVpc=true`: Lambdas run in private subnets with no internet route, reaching AWS only through VPC endpoints for DynamoDB, Kinesis and SNS
- **Fault tolerant:**
  - Kinesis retries with `ReportBatchItemFailures` and bisect-on-error
  - services run across multiple AZs
  - DynamoDB point-in-time recovery
- **Disaster recovery:** `DRRegion=ap-south-2` turns the table into a DynamoDB global table replicated to Hyderabad.
- **Cost:**
  - arm64 (Graviton) Lambdas
  - everything pay-per-use, no idle servers
  - `scripts/destroy.ps1` removes everything after the event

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

Local mode keeps state in memory and runs the engine in-process. The dashboard's **Run simulation** button drives a simulated airport: check-ins, conveyor scans, boarding and gate closes. The **Inject anomaly** buttons trigger each detection on demand.

## Deploy to AWS (ap-south-1)

Prerequisites: AWS CLI v2 with `aws configure` done, AWS SAM CLI, Python 3.12, and Node 18+.

```powershell
./scripts/deploy.ps1 -AlertEmail you@example.com     # Windows
./scripts/deploy.sh cloudnex-baggage ap-south-1 you@example.com   # macOS/Linux
```

The script builds and deploys the stack, then builds the dashboard against the new API URL and uploads it to S3/CloudFront. At the end it prints the dashboard URL. Confirm the SNS email to receive alerts.

Optional parameters:
- `DeployInVpc=true`: private subnets and VPC endpoints.
- `DRRegion=ap-south-2`: global-table replica. The region must be enabled in your account.

Pass them with:

```
sam deploy --parameter-overrides DeployInVpc=true DRRegion=ap-south-2
```

**New AWS account still under verification?** CloudShell and CloudFront are blocked until AWS verifies the account. Lambda, DynamoDB, Kinesis and API Gateway usually work before that. Deploy only the backend:

```powershell
./scripts/deploy.ps1 -NoCdn
```

Then host the dashboard on Vercel:
1. Import the repo.
2. Set **Root Directory** to `frontend`.
3. Add the env var `VITE_API_URL` set to the printed API URL.
4. Deploy.

Tear down: `./scripts/destroy.ps1`

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/events` | Edge ingestion: `BAG_CHECKED`, `SCAN`, `BOARDED`, `FLIGHT_CLOSE` (single event or list) |
| GET | `/api/dashboard` | Summary, flights, bags and alerts in one call |
| GET | `/api/bags/{tag}` | One bag with its planned route |
| POST | `/api/alerts/{id}/resolve` | Mark an alert handled |
| POST | `/api/flights/{id}/close` | Close the gate and run reconciliation |
| POST | `/api/sim/reset` · `/api/sim/step` · `/api/sim/inject/{misroute,jam,no_show,unknown_tag,clear_jams}` | Simulator |

Example scan from an edge gateway:

```bash
curl -X POST $API/api/events -H 'content-type: application/json' \
  -d '{"type":"SCAN","tag_id":"0098000001","reader_id":"SORT-A"}'
```

## Tests

```
cd backend && python -m pytest -q
```

- Unit tests cover the rules engine.
- An end-to-end test runs API → Kinesis → stream Lambda → DynamoDB using moto.
