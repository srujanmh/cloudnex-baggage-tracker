"""Airport layout, flights, timing rules and runtime settings.

Times are in seconds of real time. The demo runs on a compressed clock so a full
flight cycle (check-in -> gate close) fits into a few minutes.
"""
import os
import re

MODE = os.getenv("APP_MODE", "local")  # "local" (in-memory) or "aws"
TABLE_NAME = os.getenv("TABLE_NAME", "")
STREAM_NAME = os.getenv("STREAM_NAME", "")
ALERT_TOPIC_ARN = os.getenv("ALERT_TOPIC_ARN", "")
SIM_FUNCTION_NAME = os.getenv("SIM_FUNCTION_NAME", "")
STACK_NAME = os.getenv("STACK_NAME", "cloudnex-baggage")
LOG_GROUP = os.getenv("LOG_GROUP", f"/cloudnex/{STACK_NAME}")

# Sign-in (Amazon Cognito) and live updates (API Gateway WebSocket). Empty = off.
COGNITO_POOL_ID = os.getenv("COGNITO_POOL_ID", "")
COGNITO_CLIENT_ID = os.getenv("COGNITO_CLIENT_ID", "")
COGNITO_REGION = os.getenv("COGNITO_REGION", os.getenv("AWS_REGION", "ap-south-1"))
WS_URL = os.getenv("WS_URL", "")                    # wss://... for browsers
WS_ENDPOINT = os.getenv("WS_ENDPOINT", "")          # https://... management endpoint for pushing
CUSTOMER_TOPIC_ARN = os.getenv("CUSTOMER_TOPIC_ARN", "")  # per-customer email alerts (SNS filter policy)

# Access keys. On AWS they live in Secrets Manager (ARNs below). Locally, set
# ADMIN_KEY / INGEST_KEY to switch auth on; with neither set, local mode is open.
ADMIN_KEY_SECRET_ARN = os.getenv("ADMIN_KEY_SECRET_ARN", "")
INGEST_KEY_SECRET_ARN = os.getenv("INGEST_KEY_SECRET_ARN", "")
STAFF_CODE_SECRET_ARN = os.getenv("STAFF_CODE_SECRET_ARN", "")  # code a new staff member enters to sign up as staff

CHECKIN_READERS = ["CHK-1", "CHK-2", "CHK-3"]
SORTER = "SORT-A"
CHUTES = ["MU-01", "MU-02", "MU-03", "MU-04", "MU-05", "MU-06"]

# Expected travel time between consecutive route steps, and how much slack is
# allowed before a bag is flagged as delayed.
STEP_SECONDS = {"SORTER": 20, "CHUTE": 25, "LOAD": 40}
DELAY_FACTOR = 2.5

# Flights seeded on reset. departure_in = seconds after reset.
FLIGHTS = [
    {"flight_id": "6E-2134", "dest": "DEL", "chute": "MU-01", "departure_in": 300},
    {"flight_id": "AI-505", "dest": "BOM", "chute": "MU-03", "departure_in": 390},
    {"flight_id": "UK-811", "dest": "HYD", "chute": "MU-04", "departure_in": 480},
    {"flight_id": "QP-1402", "dest": "MAA", "chute": "MU-06", "departure_in": 570},
]

# Boarding opens this many seconds before departure.
BOARDING_WINDOW = 150

# Server-side simulator: one step every SIM_STEP_SECONDS while enabled; it
# switches itself off SIM_AUTO_STOP_MINUTES after the last start.
SIM_STEP_SECONDS = 3
SIM_AUTO_STOP_MINUTES = 45

# Input limits for the ingestion API.
MAX_BATCH = 500
MAX_FUTURE_SKEW_MS = 5 * 60 * 1000
MAX_PAST_AGE_MS = 24 * 3600 * 1000
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,31}$")


def load_reader(flight_id: str) -> str:
    return f"LOAD-{flight_id}"


def planned_route(checkin_reader: str, chute: str, flight_id: str) -> list:
    return [checkin_reader, SORTER, chute, load_reader(flight_id)]


def step_kind(reader: str) -> str:
    if reader == SORTER:
        return "SORTER"
    if reader.startswith("MU-"):
        return "CHUTE"
    if reader.startswith("LOAD-"):
        return "LOAD"
    return "CHECKIN"


def is_known_reader(reader: str) -> bool:
    if reader in CHECKIN_READERS or reader == SORTER or reader in CHUTES:
        return True
    return reader.startswith("LOAD-") and bool(ID_RE.match(reader[5:]))
