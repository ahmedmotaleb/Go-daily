"""Synthetic load dataset for performance measurement ONLY.

Fills a throw-away database (never a real one) with a year of fleet activity
so slow queries show up. Refuses to run unless the database name ends with
"_perf". Usage (from apps/api):

    DATABASE_URL=postgresql+psycopg://.../godaily_perf uv run alembic upgrade head
    DATABASE_URL=postgresql+psycopg://.../godaily_perf uv run python -m perf.seed_perf
"""

from __future__ import annotations

import random
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import insert, select, text

from app.core.db import SessionLocal, engine
from app.core.permissions import UserRole
from app.core.security import hash_password
from app.core.text import plate_key
from app.core.time import local_day_bounds_utc, local_today, utcnow
from app.models.assignment import DriverVehicleAssignment
from app.models.audit import AuditLog
from app.models.driver import Driver, EmploymentStatus
from app.models.exceptions import OperationalException
from app.models.finance import (
    Expense,
    ExpenseCategory,
    FuelTransaction,
    FuelType,
    RevenueEntry,
)
from app.models.fleet import Vehicle, VehicleType
from app.models.notifications import Notification
from app.models.operations import OperationType
from app.models.shift import OperationSession, Shift
from app.models.tracking import GpsPoint, VehicleLatestPosition
from app.models.user import User

PERF_PASSWORD = "Perf-pass-2026!"
ADMIN_PHONE = "01099990001"
VEHICLES = 60
DRIVERS = 80
DAYS = 365
SHIFTS_PER_DAY = 45
GPS_DAYS = 45
GPS_POINTS_PER_SHIFT = 300
AUDIT_ROWS = 100_000
EXCEPTIONS = 3_000
CHUNK = 5_000

rng = random.Random(20261203)


def _bulk(db, model, rows):  # type: ignore[no-untyped-def]
    for i in range(0, len(rows), CHUNK):
        db.execute(insert(model), rows[i : i + CHUNK])


def main() -> None:
    # Not an assert: `python -O` strips those, and this creates known-password users.
    if not (engine.url.database and engine.url.database.endswith("_perf")):
        raise SystemExit("seed_perf refuses any database whose name does not end with _perf")
    now = utcnow()
    today = local_today()
    with SessionLocal() as db:
        if db.scalar(select(User.id).where(User.phone == ADMIN_PHONE)):
            print("already seeded")
            return
        pw = hash_password(PERF_PASSWORD)
        users = []
        for i, role in enumerate(
            [UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.OPERATIONS, UserRole.ACCOUNTANT]
        ):
            users.append(
                {
                    "id": uuid.uuid4(),
                    "full_name": f"perf {role.value}",
                    "phone": f"0109999000{i + 1}",
                    "role": role,
                    "password_hash": pw,
                    "is_active": True,
                }
            )
        _bulk(db, User, users)
        admin_id = users[1]["id"]
        microbus = db.scalar(select(VehicleType.id).where(VehicleType.code == "MICROBUS"))
        vehicles = []
        for n in range(VEHICLES):
            plate = f"ب ف ر {2000 + n}"
            vehicles.append(
                {
                    "id": uuid.uuid4(),
                    "internal_code": f"PF-{n:04d}",
                    "plate_number": plate,
                    "plate_key": plate_key(plate),
                    "vehicle_type_id": microbus,
                    "is_active": True,
                    "current_odometer_km": 120_000 + n * 100,
                    "license_expires_on": today + timedelta(days=rng.randint(-20, 400)),
                }
            )
        _bulk(db, Vehicle, vehicles)
        drivers = [
            {
                "id": uuid.uuid4(),
                "full_name": f"سائق اختبار أداء {n}",
                "phone": f"0128888{n:04d}",
                "employment_status": EmploymentStatus.ACTIVE,
                "license_expires_on": today + timedelta(days=rng.randint(-20, 400)),
            }
            for n in range(DRIVERS)
        ]
        _bulk(db, Driver, drivers)
        start = now - timedelta(days=DAYS + 5)
        _bulk(
            db,
            DriverVehicleAssignment,
            [
                {
                    "driver_id": drivers[i]["id"],
                    "vehicle_id": vehicles[i]["id"],
                    "role": "PRIMARY",
                    "starts_at": start,
                }
                for i in range(VEHICLES)
            ],
        )
        op_types = dict(db.execute(select(OperationType.code, OperationType.id)))
        fuel_types = dict(db.execute(select(FuelType.code, FuelType.id)))
        cats = list(db.scalars(select(ExpenseCategory.id)))
        db.commit()

        shifts, sessions, revenue, fuel, expenses, gps, latest = [], [], [], [], [], [], []
        for d in range(DAYS, -1, -1):
            day = today - timedelta(days=d)
            day_start = local_day_bounds_utc(day)[0]
            chosen = rng.sample(range(VEHICLES), SHIFTS_PER_DAY)
            for vi in chosen:
                drv = drivers[vi if rng.random() < 0.85 else VEHICLES + rng.randrange(20)]
                veh = vehicles[vi]
                started = day_start + timedelta(hours=5, minutes=rng.randint(0, 180))
                live = d == 0 and rng.random() < 0.8
                ended = None if live else started + timedelta(hours=rng.randint(6, 10))
                if ended is not None and ended > now:
                    ended = None
                    live = True
                if started > now:
                    continue
                sid = uuid.uuid4()
                shifts.append(
                    {
                        "id": sid,
                        "driver_id": drv["id"],
                        "vehicle_id": veh["id"],
                        "status": "ACTIVE" if live else "COMPLETED",
                        "started_at": started,
                        "ended_at": ended,
                        "start_odometer_km": 100_000,
                        "end_odometer_km": None if live else 100_000 + rng.randint(80, 250),
                    }
                )
                op = rng.choice(["FIXED_ROUTE", "FIXED_ROUTE", "SCHOOL_ROUTE", "RIDE_HAILING"])
                sessions.append(
                    {
                        "shift_id": sid,
                        "operation_type_id": op_types[op],
                        "status": "ACTIVE" if live else "COMPLETED",
                        "started_at": started,
                        "ended_at": ended,
                    }
                )
                status = "APPROVED" if d > 3 else rng.choice(["SUBMITTED", "APPROVED"])
                if not live and op == "FIXED_ROUTE":
                    revenue.append(
                        {
                            "kind": "FIXED_ROUTE_COLLECTION",
                            "vehicle_id": veh["id"],
                            "driver_id": drv["id"],
                            "shift_id": sid,
                            "operation_type_id": op_types[op],
                            "occurred_on": day,
                            "amount": Decimal(rng.randint(800, 2500)),
                            "status": status,
                            "source": "ADMIN",
                            "created_by_id": admin_id,
                        }
                    )
                if not live and rng.random() < 0.5:
                    q = Decimal(rng.randint(20, 60))
                    fuel.append(
                        {
                            "vehicle_id": veh["id"],
                            "driver_id": drv["id"],
                            "shift_id": sid,
                            "fuel_type_id": fuel_types["CNG"],
                            "quantity": q,
                            "unit": "CUBIC_METER",
                            "unit_price": Decimal("7.000"),
                            "total_amount": q * 7,
                            "occurred_at": started + timedelta(hours=3),
                            "payment_method": "CASH",
                            "paid_by": "DRIVER",
                            "status": status,
                            "source": "ADMIN",
                            "created_by_id": admin_id,
                        }
                    )
                if not live and rng.random() < 0.15:
                    expenses.append(
                        {
                            "vehicle_id": veh["id"],
                            "driver_id": drv["id"],
                            "shift_id": sid,
                            "category_id": rng.choice(cats),
                            "amount": Decimal(rng.randint(20, 900)),
                            "occurred_at": started + timedelta(hours=2),
                            "payment_method": "CASH",
                            "paid_by": "COMPANY",
                            "status": status,
                            "source": "ADMIN",
                            "created_by_id": admin_id,
                        }
                    )
                if d < GPS_DAYS:
                    end_t = ended or now
                    step = (end_t - started) / GPS_POINTS_PER_SHIFT
                    lat, lng = 30.0 + rng.random() * 0.2, 31.2 + rng.random() * 0.2
                    last = None
                    for p in range(GPS_POINTS_PER_SHIFT):
                        lat += (rng.random() - 0.5) * 0.002
                        lng += (rng.random() - 0.5) * 0.002
                        last = {
                            "id": uuid.uuid4(),
                            "shift_id": sid,
                            "driver_id": drv["id"],
                            "vehicle_id": veh["id"],
                            "client_point_id": uuid.uuid4(),
                            "recorded_at": started + step * p,
                            "received_at": started + step * p,
                            "latitude": lat,
                            "longitude": lng,
                            "accuracy_m": 8.0,
                            "speed_mps": rng.random() * 15,
                            "source": "GPS",
                            "quality": "VALID",
                        }
                        gps.append(last)
                    if live and last:
                        latest.append(
                            {
                                "vehicle_id": veh["id"],
                                "shift_id": sid,
                                "driver_id": drv["id"],
                                "point_id": last["id"],
                                "recorded_at": last["recorded_at"],
                                "received_at": last["received_at"],
                                "latitude": last["latitude"],
                                "longitude": last["longitude"],
                                "accuracy_m": 8.0,
                                "speed_mps": 3.0,
                            }
                        )
        for model, rows in [
            (Shift, shifts),
            (OperationSession, sessions),
            (RevenueEntry, revenue),
            (FuelTransaction, fuel),
            (Expense, expenses),
        ]:
            _bulk(db, model, rows)
            db.commit()
            print(model.__tablename__, len(rows))
        _bulk(db, GpsPoint, gps)
        _bulk(db, VehicleLatestPosition, latest)
        db.commit()
        print("gps_points", len(gps))

        exc = []
        for n in range(EXCEPTIONS):
            sh = rng.choice(shifts)
            exc.append(
                {
                    "rule_code": rng.choice(["LONG_SHIFT", "FUEL_SPIKE", "GPS_GAP", "ODO_JUMP"]),
                    "severity": rng.choice(["INFO", "LOW", "MEDIUM", "HIGH"]),
                    "label": "REVIEW_REQUIRED",
                    "summary": "حالة اختبار أداء",
                    "evidence": {"n": n},
                    "occurred_at": sh["started_at"],
                    "vehicle_id": sh["vehicle_id"],
                    "driver_id": sh["driver_id"],
                    "shift_id": sh["id"],
                    "dedupe_key": f"perf:{n}",
                    "status": rng.choice(
                        ["OPEN", "OPEN", "UNDER_REVIEW", "EXPLAINED", "DISMISSED"]
                    ),
                }
            )
        _bulk(db, OperationalException, exc)
        audit = [
            {
                "occurred_at": now - timedelta(minutes=n * 5),
                "actor_user_id": admin_id,
                "actor_role": "ADMIN",
                "action": rng.choice(["shift.start", "fuel.create", "revenue.approve"]),
                "entity_type": "shift",
                "entity_id": str(rng.choice(shifts)["id"]),
            }
            for n in range(AUDIT_ROWS)
        ]
        _bulk(db, AuditLog, audit)
        notes = [
            {
                "user_id": u["id"],
                "kind": "EXCEPTION",
                "severity": "WARNING",
                "title": "تنبيه اختبار أداء",
                "dedupe_key": f"perf:{u['id']}:{n}",
                "created_at": now - timedelta(hours=n),
                "read_at": None if n < 30 else now,
            }
            for u in users
            for n in range(2_000)
        ]
        _bulk(db, Notification, notes)
        db.commit()
    with engine.connect() as conn:
        conn.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM ANALYZE"))
    print("done")


if __name__ == "__main__":
    main()
