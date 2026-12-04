"""FastAPI service: ingestion endpoint for the edge, read API for the dashboard,
and simulator controls. Runs locally with uvicorn or on Lambda through Mangum."""
import asyncio
import os
from typing import List, Optional, Union

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from . import config as C
from . import engine, simulator
from .store import get_store
from .transport import now_ms, publish_events

app = FastAPI(title="CloudNex Baggage Tracker", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

@app.middleware("http")
async def no_cache_html(request, call_next):
    """The dashboard's index.html must never be cached, so a refresh always loads the latest build
    (its JS/CSS files have hashed names and can be cached)."""
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


STATUSES = ["IN_TRANSIT", "DELAYED", "MISROUTED", "LOADED", "RECONCILED", "OFFLOADED", "LEFT_BEHIND", "HELD"]


class Event(BaseModel):
    type: str
    ts: Optional[int] = None
    tag_id: Optional[str] = None
    reader_id: Optional[str] = None
    passenger_id: Optional[str] = None
    passenger_name: Optional[str] = None
    flight_id: Optional[str] = None


@app.on_event("startup")
async def _startup():
    if C.MODE == "local":
        simulator.reset()

        async def sweeper():
            while True:
                await asyncio.sleep(3)
                engine.sweep(get_store(), now_ms())

        asyncio.create_task(sweeper())


@app.get("/api/health")
def health():
    return {"ok": True, "mode": C.MODE}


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


@app.get("/api/dashboard")
def dashboard():
    """Everything the ops dashboard needs in one call."""
    store = get_store()
    bags, flights, pax = store.list_bags(), store.list_flights(), store.list_passengers()
    alerts = store.list_alerts(40)
    counts = {s: 0 for s in STATUSES}
    for b in bags:
        counts[b["status"]] = counts.get(b["status"], 0) + 1
    boarded = {p["passenger_id"] for p in pax if p.get("boarded")}
    for b in bags:
        b["passenger_boarded"] = b["passenger_id"] in boarded
    bags.sort(key=lambda b: b["last_scan"], reverse=True)
    return {
        "now": now_ms(), "mode": C.MODE,
        "summary": {"total_bags": len(bags), **counts,
                    "open_alerts": sum(not a["resolved"] for a in alerts),
                    "critical_alerts": sum(a["severity"] == "critical" and not a["resolved"] for a in alerts)},
        "flights": _flight_view(flights, bags, pax),
        "bags": bags[:150],
        "alerts": alerts,
    }


@app.get("/api/bags/{tag_id}")
def bag(tag_id: str):
    b = get_store().get_bag(tag_id)
    if not b:
        raise HTTPException(404, "bag not found")
    return b


@app.get("/api/alerts")
def alerts(limit: int = 50):
    return get_store().list_alerts(limit)


@app.post("/api/alerts/{alert_id}/resolve")
def resolve(alert_id: str):
    get_store().resolve_alert(alert_id)
    return {"ok": True}


@app.post("/api/events")
def ingest(events: Union[Event, List[Event]]):
    """Edge gateway ingestion: RFID scans, bag source messages, boarding, gate close."""
    batch = events if isinstance(events, list) else [events]
    payload = [e.model_dump(exclude_none=True) for e in batch]
    alerts = publish_events(payload)
    return {"accepted": len(payload), "alerts": alerts}


@app.post("/api/sim/reset")
def sim_reset():
    return simulator.reset()


@app.post("/api/sim/step")
def sim_step():
    return simulator.step()


@app.post("/api/sim/inject/{kind}")
def sim_inject(kind: str, flight_id: Optional[str] = None):
    return simulator.inject(kind, flight_id)


@app.post("/api/flights/{flight_id}/close")
def close_flight(flight_id: str):
    return simulator.inject("close_flight", flight_id)


# Serve the built dashboard from the same Lambda when it is bundled (AWS deploy),
# so the whole app lives at one URL without CloudFront.
_static = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
if os.path.isdir(_static):
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=_static, html=True), name="dashboard")
