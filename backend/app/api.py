"""FastAPI service.

Public (read-only): /api/health, /api/layout, /api/dashboard, /api/bags/{tag}, /api/alerts, and the dashboard at /.
Ingest key or admin key: POST /api/events (what airport edge gateways call).
Admin key: simulator controls, gate close, alert resolve, reset.
Runs locally with uvicorn or on Lambda through Mangum.
"""
import asyncio
from contextlib import asynccontextmanager
import os
import time
from typing import Annotated, List, Literal, Optional, Union

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import auth
from . import customers
from . import identity
from . import config as C
from . import simulator
from .observability import cloudwatch_summary, log
from .store import get_store
from .transport import now_ms, publish_events

@asynccontextmanager
async def lifespan(_app):
    """Local mode only: seed a day and run the simulator in-process
    (on AWS the scheduled simulator Lambda does this; Mangum runs with lifespan off)."""
    task = None
    if C.MODE == "local":
        simulator.reset(running=True)

        async def runner():
            while True:
                await asyncio.sleep(C.SIM_STEP_SECONDS)
                try:
                    if simulator.status()["running"]:
                        simulator.step()
                    else:
                        from . import engine
                        engine.sweep(get_store(), now_ms())
                except Exception as exc:
                    log("ERROR", "local simulator step failed", error=str(exc))

        task = asyncio.create_task(runner())
    yield
    if task:
        task.cancel()


app = FastAPI(title="CloudNex Baggage Tracker", version="2.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST", "OPTIONS"],
                   allow_headers=["content-type", "x-admin-key", "x-api-key", "authorization"])

STATUSES = ["IN_TRANSIT", "DELAYED", "MISROUTED", "LOADED", "RECONCILED", "OFFLOADED", "LEFT_BEHIND", "HELD"]
REQUIRED = {
    "BAG_CHECKED": ("tag_id", "passenger_id", "flight_id", "reader_id"),
    "SCAN": ("tag_id", "reader_id"),
    "BOARDED": ("passenger_id", "flight_id"),
    "FLIGHT_CLOSE": ("flight_id",),
}


@app.middleware("http")
async def no_cache_html(request, call_next):
    """index.html must never be cached so a refresh always loads the latest build
    (its JS/CSS files have hashed names and can be cached)."""
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class Event(BaseModel):
    """One edge event. Unknown fields are rejected; required fields depend on type."""
    model_config = ConfigDict(extra="forbid")
    type: Literal["BAG_CHECKED", "SCAN", "BOARDED", "FLIGHT_CLOSE"]
    ts: Optional[int] = None
    tag_id: Optional[str] = Field(default=None, max_length=32)
    reader_id: Optional[str] = Field(default=None, max_length=40)
    passenger_id: Optional[str] = Field(default=None, max_length=32)
    passenger_name: Optional[str] = Field(default=None, max_length=80)
    flight_id: Optional[str] = Field(default=None, max_length=32)

    @field_validator("tag_id", "passenger_id", "flight_id")
    @classmethod
    def _ids(cls, v):
        if v is not None and not C.ID_RE.match(v):
            raise ValueError("must be 1-32 letters, digits or dashes")
        return v

    @field_validator("reader_id")
    @classmethod
    def _reader(cls, v):
        if v is not None and not C.is_known_reader(v):
            raise ValueError("unknown reader (expected CHK-1..3, SORT-A, MU-01..06 or LOAD-<flight>)")
        return v

    @model_validator(mode="after")
    def _shape(self):
        missing = [f for f in REQUIRED[self.type] if getattr(self, f) is None]
        if missing:
            raise ValueError(f"{self.type} requires {', '.join(missing)}")
        if self.type == "BAG_CHECKED" and self.reader_id not in C.CHECKIN_READERS:
            raise ValueError("BAG_CHECKED must come from a check-in reader (CHK-1..3)")
        now = now_ms()
        if self.ts is not None and not (now - C.MAX_PAST_AGE_MS <= self.ts <= now + C.MAX_FUTURE_SKEW_MS):
            raise ValueError("ts must be epoch milliseconds within the last 24 hours (and at most 5 minutes ahead)")
        return self


# ---- a 1-second cache so many viewers do not multiply database reads ----
_cache = {"at": 0.0, "body": None}


def _invalidate():
    _cache["at"] = 0.0


@app.get("/api/cloudwatch")
def cloudwatch(request: Request):
    """Live figures read straight from CloudWatch: key metrics for the last hour,
    alarm states and the latest important log lines (cached 30 s)."""
    api_id = (request.scope.get("aws.event") or {}).get("requestContext", {}).get("apiId", "")
    return cloudwatch_summary(api_id)


@app.get("/api/health")
def health():
    return {"ok": True, "mode": C.MODE, "auth": auth.enabled(), "stream": bool(C.STREAM_NAME)}


@app.get("/api/layout")
def layout():
    return {"checkin": C.CHECKIN_READERS, "sorter": C.SORTER, "chutes": C.CHUTES,
            "flights": [{"flight_id": f["flight_id"], "chute": f["chute"], "dest": f["dest"]} for f in C.FLIGHTS]}


def _flight_view(flights, bags, pax):
    by_pax = {p["passenger_id"]: p for p in pax}
    out = []
    for f in flights:
        fb = [b for b in bags if b["flight_id"] == f["flight_id"]]
        loaded = sum(b["status"] in ("LOADED", "RECONCILED") for b in fb)
        boarded = sum(by_pax.get(b["passenger_id"], {}).get("boarded", False) for b in fb)
        at_risk = sum(b["status"] in ("DELAYED", "MISROUTED") for b in fb)
        out.append({**f, "bags": len(fb), "loaded": loaded, "boarded": boarded, "at_risk": at_risk})
    return out


def _build_dashboard():
    store = get_store()
    bags, flights, pax = store.list_bags(), store.list_flights(), store.list_passengers()
    alerts = store.list_alerts(40)
    counts = {s: 0 for s in STATUSES}
    for b in bags:
        counts[b["status"]] = counts.get(b["status"], 0) + 1
    boarded = {p["passenger_id"] for p in pax if p.get("boarded")}
    view = []
    for b in sorted(bags, key=lambda b: b["last_scan"], reverse=True)[:150]:
        view.append({k: b.get(k) for k in ("tag_id", "passenger_name", "flight_id", "location", "next_reader",
                                            "status", "scans", "last_scan", "route")}
                    | {"passenger_boarded": b["passenger_id"] in boarded})
    return {
        "now": now_ms(), "mode": C.MODE, "stream": bool(C.STREAM_NAME), "sim": simulator.status(), "auth": auth.enabled(),
        "summary": {"total_bags": len(bags), **counts,
                    "open_alerts": sum(not a["resolved"] for a in alerts),
                    "critical_alerts": sum(a["severity"] == "critical" and not a["resolved"] for a in alerts)},
        "flights": _flight_view(flights, bags, pax),
        "bags": view,
        "alerts": alerts,
    }


def _mask(name):
    """'Aarav Shah' -> 'Aarav S.' for the public board; staff see full names."""
    parts = (name or "").split()
    return f"{parts[0]} {parts[-1][0]}." if len(parts) > 1 else (parts[0] if parts else "")


@app.get("/api/dashboard")
def dashboard(x_admin_key: Optional[str] = Header(default=None), authorization: Optional[str] = Header(default=None)):
    """Everything the ops dashboard needs in one call (cached for 1 second).
    Passenger names are shortened unless the caller is staff."""
    if _cache["body"] is None or time.time() - _cache["at"] > 1.0:
        _cache["body"], _cache["at"] = _build_dashboard(), time.time()
    body = {**_cache["body"], "now": now_ms()}
    if auth.enabled() and not auth.is_admin(x_admin_key, authorization):
        body["bags"] = [{**b, "passenger_name": _mask(b.get("passenger_name"))} for b in body["bags"]]
    return body


# ---------------------------------------------------------------- sign-in, customers

@app.get("/api/config")
def client_config():
    """What the browser needs to sign in and to connect for live updates."""
    return {"cognito": {"region": C.COGNITO_REGION, "userPoolId": C.COGNITO_POOL_ID,
                        "clientId": C.COGNITO_CLIENT_ID} if identity.enabled() else None,
            "wsUrl": C.WS_URL or None}


SignedIn = Annotated[identity.User, Depends(identity.require_user)]


@app.get("/api/me")
def me(user: SignedIn):
    if not user.is_staff and identity.PASSENGER_GROUP not in user.groups and C.MODE == "aws":
        try:  # new passengers land in the "passengers" group automatically
            identity.add_to_group(user, identity.PASSENGER_GROUP)
        except Exception as exc:
            log("WARN", "could not add passenger to group", error=type(exc).__name__)
    return customers.view(user)


class CodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=4, max_length=64)


@app.post("/api/staff/verify-code")
def verify_staff_code(body: CodeIn):
    """Checked before a new staff member creates their account (no account is created on a wrong code)."""
    return {"ok": auth.staff_code_ok(body.code)}


@app.post("/api/staff/join")
def join_staff(body: CodeIn, user: SignedIn):
    """A signed-in user with the right staff access code is put straight into the staff group."""
    if not auth.staff_code_ok(body.code):
        raise HTTPException(403, "wrong staff access code")
    if not user.is_staff:
        identity.add_to_group(user, identity.STAFF_GROUP)
        identity.remove_from_group(user, identity.PASSENGER_GROUP)
    return {"ok": True, "refresh_token_needed": True}


class TripIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    flight_id: str = Field(max_length=32)


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag_id: str = Field(max_length=32)
    surname: str = Field(min_length=1, max_length=40)


class AlertsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@app.post("/api/me/trip")
def book_trip(body: TripIn, user: SignedIn):
    """Book a demo trip: one bag checked in now, linked to this account."""
    if not C.ID_RE.match(body.flight_id):
        raise HTTPException(422, "invalid flight id")
    r = simulator.book_trip(body.flight_id, user.name, user.sub)
    if r.get("ok"):
        customers.link(user, r["passenger_id"])
        _invalidate()
    return r


@app.post("/api/me/claim")
def claim_bag(body: ClaimIn, user: SignedIn):
    """Link a bag you already checked in: its tag plus your surname."""
    if not C.ID_RE.match(body.tag_id):
        raise HTTPException(422, "invalid tag id")
    return customers.claim(user, body.tag_id, body.surname)


@app.post("/api/me/alerts")
def email_alerts(body: AlertsIn, user: SignedIn):
    """Switch email alerts about your bags on or off (SNS; you confirm the first email)."""
    return customers.set_email_alerts(user, body.enabled)


@app.get("/api/bags/{tag_id}")
def bag(tag_id: str):
    if not C.ID_RE.match(tag_id):
        raise HTTPException(422, "invalid tag id")
    b = get_store().get_bag(tag_id)
    if not b:
        raise HTTPException(404, "bag not found")
    return b


@app.get("/api/alerts")
def alerts(limit: int = Query(50, ge=1, le=200)):
    return get_store().list_alerts(limit)


@app.post("/api/events", dependencies=[Depends(auth.require_ingest)])
def ingest(events: Union[Event, List[Event]]):
    """Edge gateway ingestion: RFID scans, bag source messages, boarding, gate close."""
    batch = events if isinstance(events, list) else [events]
    if not batch or len(batch) > C.MAX_BATCH:
        raise HTTPException(422, f"send between 1 and {C.MAX_BATCH} events per request")
    payload = [e.model_dump(exclude_none=True) for e in batch]
    raised = publish_events(payload)
    _invalidate()
    return {"accepted": len(payload), "alerts": raised}


admin = [Depends(auth.require_admin)]


@app.post("/api/admin/check", dependencies=admin)
def admin_check():
    return {"ok": True}


@app.post("/api/alerts/{alert_id}/resolve", dependencies=admin)
def resolve(alert_id: str):
    if not C.ID_RE.match(alert_id) or not get_store().resolve_alert(alert_id):
        raise HTTPException(404, "alert not found")
    _invalidate()
    return {"ok": True}


@app.post("/api/flights/{flight_id}/close", dependencies=admin)
def close_flight(flight_id: str):
    if not C.ID_RE.match(flight_id):
        raise HTTPException(422, "invalid flight id")
    r = simulator.inject("close_flight", flight_id)
    _invalidate()
    return r


def _kick_runner():
    """Start the simulator Lambda now instead of waiting for its next minute."""
    if C.MODE == "aws" and C.SIM_FUNCTION_NAME:
        try:
            import boto3
            boto3.client("lambda").invoke(FunctionName=C.SIM_FUNCTION_NAME, InvocationType="Event")
        except Exception as exc:  # the schedule still starts it within a minute
            log("WARN", "could not start simulator now", error=str(exc))


@app.post("/api/sim/start", dependencies=admin)
def sim_start():
    r = simulator.start()
    _kick_runner()
    _invalidate()
    return r


@app.post("/api/sim/stop", dependencies=admin)
def sim_stop():
    _invalidate()
    return simulator.stop()


@app.post("/api/sim/reset", dependencies=admin)
def sim_reset():
    r = simulator.reset()
    _invalidate()
    return r


@app.post("/api/sim/step", dependencies=admin)
def sim_step():
    r = simulator.step()
    _invalidate()
    return r


@app.post("/api/sim/inject/{kind}", dependencies=admin)
def sim_inject(kind: Literal["misroute", "jam", "no_show", "unknown_tag", "clear_jams"],
               flight_id: Optional[str] = None):
    if flight_id is not None and not C.ID_RE.match(flight_id):
        raise HTTPException(422, "invalid flight id")
    r = simulator.inject(kind, flight_id)
    _invalidate()
    return r


# Serve the built dashboard from the same Lambda when it is bundled (AWS deploy),
# so the whole app lives at one URL without CloudFront.
_static = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
if os.path.isdir(_static):
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=_static, html=True), name="dashboard")
