"""Airport layout, flights and timing rules used by the engine and the simulator.

Times are in seconds of real time. The demo runs on a compressed clock so a full
flight cycle (check-in -> gate close) fits into a few minutes.
"""
import os

MODE = os.getenv("APP_MODE", "local")  # "local" (in-memory) or "aws"
TABLE_NAME = os.getenv("TABLE_NAME", "")
STREAM_NAME = os.getenv("STREAM_NAME", "")
ALERT_TOPIC_ARN = os.getenv("ALERT_TOPIC_ARN", "")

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

# Boarding opens this many seconds before departure; bags arriving at the
# chute after "bag cut-off" are flagged as at risk.
BOARDING_WINDOW = 150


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
