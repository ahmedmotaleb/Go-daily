"""Time every staff GET endpoint against the perf database (see seed_perf.py).

Prints, per endpoint, the median wall time over a few runs and the number of
SQL statements one request issues. Usage (from apps/api):

    DATABASE_URL=.../godaily_perf uv run python -m perf.bench_api [--runs 5] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import event, select, text

from app.core.db import SessionLocal, engine
from app.core.time import local_today
from app.main import app
from app.models.driver import Driver
from app.models.exceptions import OperationalException
from app.models.fleet import Vehicle
from app.models.shift import Shift
from app.models.user import User
from perf.seed_perf import ADMIN_PHONE, PERF_PASSWORD

_count = 0
REPORTS = [
    "daily_operations",
    "route_loops",
    "school_runs",
    "expected_collection",
    "revenue_reconciliation",
    "fuel_efficiency",
    "fuel_baselines",
    "ride_hailing",
    "revenue",
    "expenses",
    "fuel",
    "driver_statements",
    "vehicle_profitability",
    "gps_odometer",
    "exceptions",
    "maintenance",
]


@event.listens_for(engine, "before_cursor_execute")
def _counter(*_: Any) -> None:
    global _count
    _count += 1


SKIP = re.compile(r"^/api/v1/(driver/|auth/2fa|files)|/export|\.csv|/download|/qr|/photo|/content")


def ids() -> dict[str, str]:
    with SessionLocal() as db:
        shift = db.scalar(
            select(Shift.id).where(Shift.status == "COMPLETED").order_by(Shift.started_at.desc())
        )
        return {
            "vehicle": str(db.scalar(select(Vehicle.id).limit(1))),
            "driver": str(db.scalar(select(Driver.id).limit(1))),
            "shift": str(shift),
            "exception": str(db.scalar(select(OperationalException.id).limit(1))),
            "user": str(db.scalar(select(User.id).where(User.phone == ADMIN_PHONE))),
        }


def fill(path: str, known: dict[str, str]) -> str | None:
    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        for key, value in known.items():
            if key in name or key in path.split("{", maxsplit=1)[0]:
                return value
        raise KeyError(name)

    try:
        return re.sub(r"\{([^}]+)\}", sub, path)
    except KeyError:
        return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--json")
    parser.add_argument("--only")
    args = parser.parse_args()
    assert engine.url.database and engine.url.database.endswith("_perf")
    known = ids()
    client = TestClient(app, raise_server_exceptions=False)
    res = client.post(
        "/api/v1/auth/login",
        json={"phone": ADMIN_PHONE, "password": PERF_PASSWORD, "client": "web"},
    )
    res.raise_for_status()
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    results: dict[str, dict[str, float | int]] = {}
    paths = [p for p, ops in app.openapi()["paths"].items() if "get" in ops]
    targets: list[tuple[str, str | None]] = []
    for path in paths:
        if not SKIP.search(path):
            targets.append((path, fill(path, known)))
    today = local_today()
    month, quarter, year = (
        f"date_from={today - timedelta(days=d)}&date_to={today}" for d in (30, 90, 365)
    )
    vid = known["vehicle"]
    targets += [
        (f"/api/v1/profitability/vehicles?{year}", None),
        (f"/api/v1/profitability/vehicles?{month}", None),
        (f"/api/v1/profitability/vehicles/{vid}/series?{year}", None),
        (f"/api/v1/ride-hailing/reconciliation?{quarter}", None),
    ]
    for code in REPORTS:
        targets.append((f"/api/v1/reports/{code}?{quarter}", None))
    for path, url in targets:
        url = url or path
        if "{" in url or (args.only and args.only not in path):
            continue
        if url is None:
            continue
        global _count
        times, queries, status = [], 0, 0
        for _ in range(args.runs):
            _count = 0
            t0 = time.perf_counter()
            r = client.get(url, headers=headers)
            times.append((time.perf_counter() - t0) * 1000)
            queries, status = _count, r.status_code
        results[path] = {
            "ms": round(statistics.median(times), 1),
            "queries": queries,
            "status": status,
            "bytes": len(r.content),
        }
    for path, v in sorted(results.items(), key=lambda kv: -float(kv[1]["ms"])):
        print(f"{v['ms']:9.1f} ms {v['queries']:5d} q {v['status']} {v['bytes']:8d} B  {path}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump(results, f, indent=1)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


if __name__ == "__main__":
    main()
