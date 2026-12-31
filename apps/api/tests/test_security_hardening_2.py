"""Regression tests for the second security audit (security/hardening-2).

Each test failed before its fix. The finding ids (S2-…) match
`go-daily-security-audit-2.md`.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.permissions import UserRole
from app.core.time import local_today, utcnow
from app.models.driver import CompensationMethod
from tests.factories import (
    login_as,
    make_driver,
    make_driver_account,
    make_plan,
    make_vehicle,
    start_photo,
    vehicle_type_id,
)

API = "/api/v1"


# --- S2-1: manual ledger entries cannot rewrite a finalized settlement period -----------


def _finalized_settlement(client: TestClient, db: Session, h: dict[str, str]) -> Any:
    """A driver whose settlement for the week before last is finalized."""
    driver = make_driver(db)
    make_plan(
        db,
        driver,
        CompensationMethod.DAILY_WAGE,
        effective_from=local_today() - timedelta(days=60),
        daily_wage_amount="300",
    )
    start = local_today() - timedelta(days=14)
    end = local_today() - timedelta(days=8)
    sid = client.post(
        f"{API}/settlements",
        headers=h,
        json={
            "driver_id": str(driver.id),
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
        },
    ).json()["id"]
    assert client.post(f"{API}/settlements/{sid}/review", headers=h).status_code == 200
    assert client.post(f"{API}/settlements/{sid}/finalize", headers=h).status_code == 200
    return driver, start, end


def _manual(day: object, **extra: object) -> dict[str, object]:
    return {
        "entry_type": "BONUS",
        "amount": "150",
        "occurred_on": str(day),
        "description": "مكافأة",
        **extra,
    }


def test_manual_ledger_entry_cannot_be_dated_inside_a_finalized_settlement(
    client: TestClient, db: Session
) -> None:
    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver, start, end = _finalized_settlement(client, db, h)
    url = f"{API}/drivers/{driver.id}/ledger"
    res = client.post(url, headers=h, json=_manual(start + timedelta(days=2)))
    assert res.status_code == 409, res.text
    assert res.json()["error"]["code"] == "period_settled"
    # The day after the settled period is open.
    ok = client.post(url, headers=h, json=_manual(end + timedelta(days=1)))
    assert ok.status_code == 201, ok.text


def test_manual_ledger_entry_in_a_finalized_period_cannot_be_voided(
    client: TestClient, db: Session
) -> None:
    from app.models.finance import LedgerEntryType
    from app.services import driver_ledger

    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    day = local_today() - timedelta(days=10)
    # Posted while the period was still open.
    entry = driver_ledger.post(
        db,
        driver_id=driver.id,
        entry_type=LedgerEntryType.BONUS,
        amount=Decimal("150"),
        occurred_on=day,
        description="مكافأة",
        actor=None,
    )
    db.commit()
    make_plan(
        db,
        driver,
        CompensationMethod.DAILY_WAGE,
        effective_from=local_today() - timedelta(days=60),
        daily_wage_amount="300",
    )
    sid = client.post(
        f"{API}/settlements",
        headers=h,
        json={
            "driver_id": str(driver.id),
            "period_start": (day - timedelta(days=1)).isoformat(),
            "period_end": (day + timedelta(days=1)).isoformat(),
        },
    ).json()["id"]
    assert client.post(f"{API}/settlements/{sid}/review", headers=h).status_code == 200
    assert client.post(f"{API}/settlements/{sid}/finalize", headers=h).status_code == 200
    res = client.post(f"{API}/driver-ledger/{entry.id}/void", headers=h, json={"reason": "خطأ"})
    assert res.status_code == 409, res.text
    assert res.json()["error"]["code"] == "period_settled"


@pytest.mark.parametrize(("offset_days", "code"), [(30, "time_in_future"), (-3650, "time_too_old")])
def test_manual_ledger_entry_dates_are_bounded(
    client: TestClient, db: Session, offset_days: int, code: str
) -> None:
    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    day = local_today() + timedelta(days=offset_days)
    res = client.post(f"{API}/drivers/{driver.id}/ledger", headers=h, json=_manual(day))
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] == code


def test_manual_ledger_entry_with_an_unknown_vehicle_is_refused(
    client: TestClient, db: Session
) -> None:
    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    res = client.post(
        f"{API}/drivers/{driver.id}/ledger",
        headers=h,
        json=_manual(local_today(), vehicle_id=str(uuid.uuid4())),
    )
    assert res.status_code == 404, res.text


# --- S2-2: values PostgreSQL cannot store are a 422, never a 500 ------------------------


def test_nul_character_in_text_input_is_a_validation_error(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ADMIN)
    res = client.get(f"{API}/users", headers=h, params={"q": "a\x00b"})
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] == "invalid_value"
    body = {
        "internal_code": "gd-nul",
        "plate_number": "ن ص ل ١٢٣",
        "vehicle_type_id": vehicle_type_id(db),
        "ownership_status": "OWNED",
        "notes": "ملاحظة\u0000مخفية",
    }
    res = client.post(f"{API}/vehicles", headers=h, json=body)
    assert res.status_code == 422, res.text


def _driver_shift(client: TestClient, db: Session) -> tuple[dict[str, str], str]:
    _, _, h, vehicle = make_driver_account(client, db)
    res = client.post(
        f"{API}/driver/shifts/start",
        headers=h,
        json={
            "vehicle_id": str(vehicle.id),
            "start_odometer_km": 50_000,
            "start_odometer_photo_id": start_photo(client, h),
        },
    )
    assert res.status_code == 201, res.text
    return h, res.json()["id"]


def test_gps_batch_device_counter_is_bounded(client: TestClient, db: Session) -> None:
    h, shift_id = _driver_shift(client, db)
    res = client.post(
        f"{API}/driver/tracking/points",
        headers=h,
        json={
            "batch_id": str(uuid.uuid4()),
            "shift_id": shift_id,
            "points": [
                {
                    "client_point_id": str(uuid.uuid4()),
                    "recorded_at": utcnow().isoformat(),
                    "latitude": 30.05,
                    "longitude": 31.24,
                    "source": "GPS",
                }
            ],
            "device": {"pending_points": 2**40},
        },
    )
    assert res.status_code == 422, res.text


def _tracking_event(shift_id: str, **extra: object) -> dict[str, object]:
    return {
        "client_event_id": str(uuid.uuid4()),
        "event_type": "LOCATION_DISABLED",
        "occurred_at": utcnow().isoformat(),
        "shift_id": shift_id,
        **extra,
    }


def test_tracking_event_details_are_bounded(client: TestClient, db: Session) -> None:
    h, shift_id = _driver_shift(client, db)
    big = {"blob": "x" * 20_000}
    res = client.post(
        f"{API}/driver/tracking/events",
        headers=h,
        json={"events": [_tracking_event(shift_id, details=big)]},
    )
    assert res.status_code == 422, res.text
    small = {"provider": "gps", "enabled": False}
    res = client.post(
        f"{API}/driver/tracking/events",
        headers=h,
        json={"events": [_tracking_event(shift_id, details=small)]},
    )
    assert res.status_code == 200, res.text


# --- S2-3: staff endpoints reject unknown fields; the driver app stays lenient ---------


def test_staff_inputs_reject_unknown_fields(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ADMIN)
    body = {
        "internal_code": "gd-xtra",
        "plate_number": "س ص ع ٤٥٦",
        "vehicle_type_id": vehicle_type_id(db),
        "ownership_status": "OWNED",
        "is_admin": True,
    }
    res = client.post(f"{API}/vehicles", headers=h, json=body)
    assert res.status_code == 422, res.text
    fields = res.json()["error"]["details"]["fields"]
    assert fields[0]["type"] == "extra_forbidden"
    assert fields[0]["loc"][-1] == "is_admin"


def test_every_staff_input_schema_forbids_unknown_fields() -> None:
    """Every request body a staff route accepts is strict (driver-app bodies are not)."""
    from fastapi.routing import APIRoute
    from pydantic import BaseModel

    from tests.test_security import _routes

    lenient: set[str] = set()
    checked = 0
    for _method, path, route in _routes():
        assert isinstance(route, APIRoute)
        if "/driver/" in path or path.endswith("/trackers/{provider}/events"):
            continue
        # Shared with the driver app, which stays lenient (owner decision).
        if path in ("/api/v1/auth/login", "/api/v1/auth/change-password"):
            continue
        body = route.body_field
        if body is None:
            continue
        model = body.field_info.annotation
        # Multipart forms are FastAPI-generated models (Body_*), not JSON bodies.
        if isinstance(model, type) and issubclass(model, BaseModel):
            if model.__name__.startswith("Body_"):
                continue
            checked += 1
            if model.model_config.get("extra") != "forbid":
                lenient.add(f"{path} {model.__name__}")
    assert checked > 100, checked  # the walk really found the staff bodies
    assert sorted(lenient) == []


def test_driver_app_inputs_still_ignore_unknown_fields(client: TestClient, db: Session) -> None:
    h, shift_id = _driver_shift(client, db)
    res = client.post(
        f"{API}/driver/tracking/events",
        headers=h,
        json={"events": [_tracking_event(shift_id, added_in_a_later_app=1)]},
    )
    assert res.status_code == 200, res.text


# --- S2-4: the tracker webhook refuses an oversized body before reading it -------------


@pytest.fixture()
def tracker_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(get_settings(), "tracker_webhook_secret", SecretStr("s2-secret"))
    return "s2-secret"


def test_webhook_refuses_a_declared_oversized_body(client: TestClient, tracker_secret: str) -> None:
    from app.api.routes.trackers import MAX_BODY

    body = b"{" + b" " * (MAX_BODY + 10) + b"}"
    sig = hmac.new(tracker_secret.encode(), body, hashlib.sha256).hexdigest()
    res = client.post(
        f"{API}/trackers/generic/events",
        content=body,
        headers={"x-godaily-signature": f"sha256={sig}", "content-type": "application/json"},
    )
    assert res.status_code == 413, res.text
    assert res.json()["error"]["code"] == "payload_too_large"


def test_webhook_body_is_read_with_a_cap() -> None:
    import asyncio

    from app.api.routes.trackers import read_capped

    class _Request:
        def __init__(self, chunks: list[bytes]) -> None:
            self.headers: dict[str, str] = {}
            self._chunks = chunks
            self.read = 0

        async def stream(self) -> Any:
            for c in self._chunks:
                self.read += len(c)
                yield c

    req = _Request([b"a" * 100] * 1000)
    assert asyncio.run(read_capped(req, 250)) is None  # type: ignore[arg-type]
    assert req.read <= 300  # stopped soon after the cap, not after 100 KB
    ok = _Request([b"ab", b"cd"])
    assert asyncio.run(read_capped(ok, 250)) == b"abcd"  # type: ignore[arg-type]


# --- S2-5: voiding a revenue receipt locks it, so two voids cannot both run ------------


def test_voiding_a_revenue_receipt_locks_the_receipt(client: TestClient, db: Session) -> None:
    from app.core.db import engine
    from tests.test_finance_settlements import _revenue

    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    vehicle = make_vehicle(db)
    entry = _revenue(client, h, str(vehicle.id), str(driver.id), "100", local_today())
    receipt = client.post(
        f"{API}/revenue/{entry['id']}/receipts",
        headers=h,
        json={
            "received_at": utcnow().isoformat(),
            "amount": "50",
            "method": "CASH",
            "received_by": "DRIVER",
        },
    )
    assert receipt.status_code == 201, receipt.text
    receipt_id = receipt.json()["receipts"][-1]["id"]
    seen: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        res = client.post(
            f"{API}/revenue/receipts/{receipt_id}/void", headers=h, json={"reason": "خطأ"}
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert res.status_code == 200, res.text
    assert any("revenue_receipts" in s and "FOR UPDATE" in s for s in seen), seen


# --- S2-6: prune-gps refuses a retention period that would delete recent data ----------


@pytest.mark.parametrize("days", ["-1", "0"])
def test_prune_gps_refuses_a_non_positive_retention(days: str) -> None:
    from app.cli import build_parser

    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["prune-gps", "--older-than-days", days])
    assert exc.value.code == 2


# --- S2-9: production refuses a wildcard CORS origin -----------------------------------


def test_production_refuses_a_wildcard_cors_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "data_encryption_key", SecretStr("x" * 44))
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://app:s3cret@db/godaily")
    monkeypatch.setattr(settings, "cors_origins", "https://admin.example.com,*")
    assert any("CORS_ORIGINS" in p and "*" in p for p in settings.environment_problems())
    monkeypatch.setattr(settings, "cors_origins", "https://admin.example.com")
    assert settings.environment_problems() == []


# --- S2-10: voids cannot change a finalized settlement period --------------------------


def _settle(
    client: TestClient, db: Session, h: dict[str, str], driver: Any, start: Any, end: Any
) -> None:
    """Finalize a settlement of `driver` covering start..end."""
    make_plan(
        db,
        driver,
        CompensationMethod.DAILY_WAGE,
        effective_from=local_today() - timedelta(days=60),
        daily_wage_amount="300",
    )
    sid = client.post(
        f"{API}/settlements",
        headers=h,
        json={
            "driver_id": str(driver.id),
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
        },
    ).json()["id"]
    assert client.post(f"{API}/settlements/{sid}/review", headers=h).status_code == 200
    res = client.post(f"{API}/settlements/{sid}/finalize", headers=h)
    assert res.status_code == 200, res.text


def _refused(res: Any) -> None:
    assert res.status_code == 409, res.text
    assert res.json()["error"]["code"] == "period_settled"


def test_cash_collection_in_a_finalized_period_cannot_be_voided(
    client: TestClient, db: Session
) -> None:
    from tests.test_driver_cash import CLOSE

    driver, _, dh, vehicle = make_driver_account(client, db)
    shift = client.post(
        f"{API}/driver/shifts/start",
        headers=dh,
        json={
            "vehicle_id": str(vehicle.id),
            "start_odometer_km": 50_000,
            "start_odometer_photo_id": start_photo(client, dh),
        },
    ).json()
    closeout = client.post(
        f"{API}/driver/shifts/{shift['id']}/closeout",
        headers=dh,
        json=CLOSE,
    )
    assert closeout.status_code == 201, closeout.text
    _, acc = login_as(client, db, UserRole.ACCOUNTANT)
    collection = client.post(
        f"{API}/cash/collections",
        headers=acc,
        json={"driver_id": str(driver.id), "closeout_id": closeout.json()["id"], "amount": "200"},
    )
    assert collection.status_code == 201, collection.text
    _settle(client, db, acc, driver, local_today(), local_today())
    _refused(
        client.post(
            f"{API}/cash/collections/{collection.json()['id']}/void",
            headers=acc,
            json={"reason": "خطأ"},
        )
    )


def test_driver_receipt_in_a_finalized_period_cannot_be_voided(
    client: TestClient, db: Session
) -> None:
    from tests.test_finance_settlements import _revenue

    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    vehicle = make_vehicle(db)
    day = local_today() - timedelta(days=10)
    entry = _revenue(client, h, str(vehicle.id), str(driver.id), "300", day)
    receipt = client.post(
        f"{API}/revenue/{entry['id']}/receipts",
        headers=h,
        json={
            "received_at": (utcnow() - timedelta(days=10)).isoformat(),
            "amount": "300",
            "method": "CASH",
            "received_by": "DRIVER",
        },
    )
    assert receipt.status_code == 201, receipt.text
    receipt_id = receipt.json()["receipts"][-1]["id"]
    _settle(client, db, h, driver, day - timedelta(days=3), day + timedelta(days=3))
    _refused(
        client.post(f"{API}/revenue/receipts/{receipt_id}/void", headers=h, json={"reason": "خطأ"})
    )


@pytest.mark.parametrize("kind", ["fuel", "expenses"])
def test_approved_driver_paid_cost_in_a_finalized_period_cannot_be_voided(
    client: TestClient, db: Session, kind: str
) -> None:
    from tests.factories import expense_category_id, fuel_type_id

    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    vehicle = make_vehicle(db)
    when = utcnow() - timedelta(days=10)
    body: dict[str, object] = {
        "vehicle_id": str(vehicle.id),
        "driver_id": str(driver.id),
        "occurred_at": when.isoformat(),
        "paid_by": "DRIVER",
        "approve_now": True,
    }
    if kind == "fuel":
        body |= {"fuel_type_id": fuel_type_id(db, "CNG"), "quantity": "30", "total_amount": "210"}
    else:
        body |= {"category_id": expense_category_id(db, "TOLL"), "amount": "20"}
    created = client.post(f"{API}/{kind}", headers=h, json=body)
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "APPROVED"
    record_id = created.json()["id"]
    day = local_today() - timedelta(days=10)
    _settle(client, db, h, driver, day - timedelta(days=3), day + timedelta(days=3))
    _refused(client.post(f"{API}/{kind}/{record_id}/void", headers=h, json={"reason": "خطأ"}))
    # A correction voids the original too, so it is refused the same way.
    _refused(
        client.post(
            f"{API}/{kind}/{record_id}/correct", headers=h, json={**body, "reason": "تصحيح"}
        )
    )


def test_voids_outside_a_finalized_period_still_work(client: TestClient, db: Session) -> None:
    from tests.factories import expense_category_id

    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    vehicle = make_vehicle(db)
    created = client.post(
        f"{API}/expenses",
        headers=h,
        json={
            "vehicle_id": str(vehicle.id),
            "driver_id": str(driver.id),
            "occurred_at": (utcnow() - timedelta(days=2)).isoformat(),
            "paid_by": "DRIVER",
            "approve_now": True,
            "category_id": expense_category_id(db, "TOLL"),
            "amount": "20",
        },
    )
    assert created.status_code == 201, created.text
    # Settled period ends before the expense's day.
    day = local_today() - timedelta(days=10)
    _settle(client, db, h, driver, day - timedelta(days=3), day + timedelta(days=3))
    res = client.post(
        f"{API}/expenses/{created.json()['id']}/void", headers=h, json={"reason": "خطأ"}
    )
    assert res.status_code == 200, res.text


# --- S2-11: resetting a driver's password needs the staff member's own password --------


def _reset(client: TestClient, h: dict[str, str], driver_id: object, **body: object) -> Any:
    return client.post(
        f"{API}/drivers/{driver_id}/account/reset-password",
        headers=h,
        json={"new_password": "Driver-new-pass-77", **body},
    )


def test_driver_password_reset_needs_the_staff_members_password(
    client: TestClient, db: Session
) -> None:
    from tests.factories import DEFAULT_PASSWORD, login

    driver, driver_user, _, _ = make_driver_account(client, db)
    _, ops = login_as(client, db, UserRole.OPERATIONS)

    missing = _reset(client, ops, driver.id)
    assert missing.status_code == 422, missing.text

    wrong = _reset(client, ops, driver.id, current_password="not-my-password")
    assert wrong.status_code == 422, wrong.text
    assert wrong.json()["error"]["details"]["fields"][0]["loc"] == ["current_password"]
    # The driver's password did not change.
    assert login(client, driver_user)

    ok = _reset(client, ops, driver.id, current_password=DEFAULT_PASSWORD)
    assert ok.status_code == 200, ok.text


def test_driver_password_reset_attempts_are_rate_limited(client: TestClient, db: Session) -> None:
    driver, _, _, _ = make_driver_account(client, db)
    _, ops = login_as(client, db, UserRole.OPERATIONS)
    codes = [
        _reset(client, ops, driver.id, current_password="guess").status_code for _ in range(12)
    ]
    assert codes[0] == 422
    assert codes[-1] == 429, codes


# --- S2-12: creating a driver's app account needs the staff member's own password ------


def _create_account(
    client: TestClient, h: dict[str, str], driver_id: object, **body: object
) -> Any:
    return client.post(
        f"{API}/drivers/{driver_id}/account",
        headers=h,
        json={"password": "Driver-first-pass-1", **body},
    )


def test_driver_account_creation_needs_the_staff_members_password(
    client: TestClient, db: Session
) -> None:
    from sqlalchemy import select

    from app.models.audit import AuditLog
    from tests.factories import DEFAULT_PASSWORD

    driver = make_driver(db)
    ops_user, ops = login_as(client, db, UserRole.OPERATIONS)

    missing = _create_account(client, ops, driver.id)
    assert missing.status_code == 422, missing.text

    wrong = _create_account(client, ops, driver.id, current_password="not-my-password")
    assert wrong.status_code == 422, wrong.text
    assert wrong.json()["error"]["details"]["fields"][0]["loc"] == ["current_password"]
    db.expire_all()
    assert make_driver_reloaded(db, driver.id).user_id is None
    failed = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "auth.reauth.failed", AuditLog.actor_user_id == ops_user.id)
        .limit(1)
    )
    assert failed is not None

    ok = _create_account(client, ops, driver.id, current_password=DEFAULT_PASSWORD)
    assert ok.status_code == 201, ok.text
    assert ok.json()["app_account_active"] is True


def test_driver_account_creation_needs_the_2fa_code_when_enrolled(
    client: TestClient, db: Session
) -> None:
    from app.core import totp
    from tests.factories import DEFAULT_PASSWORD

    driver = make_driver(db)
    _, ops = login_as(client, db, UserRole.OPERATIONS)
    secret = client.post(f"{API}/auth/2fa/setup", headers=ops).json()["secret"]
    step = totp.step_at(utcnow())
    enabled = client.post(
        f"{API}/auth/2fa/enable", headers=ops, json={"code": totp.code_for(secret, step)}
    )
    assert enabled.status_code == 200, enabled.text

    no_code = _create_account(client, ops, driver.id, current_password=DEFAULT_PASSWORD)
    assert no_code.status_code == 422 and "code" in no_code.text

    ok = _create_account(
        client,
        ops,
        driver.id,
        current_password=DEFAULT_PASSWORD,
        code=totp.code_for(secret, step + 1),
    )
    assert ok.status_code == 201, ok.text


def test_driver_account_creation_attempts_are_rate_limited(client: TestClient, db: Session) -> None:
    driver = make_driver(db)
    _, ops = login_as(client, db, UserRole.OPERATIONS)
    codes = [
        _create_account(client, ops, driver.id, current_password="guess").status_code
        for _ in range(12)
    ]
    assert codes[0] == 422
    assert codes[-1] == 429, codes


def make_driver_reloaded(db: Session, driver_id: uuid.UUID) -> Any:
    from app.models.driver import Driver

    driver = db.get(Driver, driver_id)
    assert driver is not None
    return driver


# --- S2-7: staff logins are throttled per real client IP and per account ---------------

BFF_SECRET = "test-bff-secret"
VECTOR = "5b4363eed42a7bba6c14d756d2041873b69cab36c914e9df37d97a2007bfa34b"


@pytest.fixture()
def bff_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(get_settings(), "bff_shared_secret", SecretStr(BFF_SECRET))
    return BFF_SECRET


@pytest.fixture()
def small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.routes import auth as auth_routes
    from app.core.ratelimit import SlidingWindowLimiter

    monkeypatch.setattr(auth_routes, "login_limiter", SlidingWindowLimiter(3, 300))
    monkeypatch.setattr(auth_routes, "login_account_limiter", SlidingWindowLimiter(4, 300))


def _signed(ip: str, *, secret: str = BFF_SECRET, at: int | None = None) -> dict[str, str]:
    from app.core.client_ip import signature_header

    return {
        "X-GoDaily-Client-IP": ip,
        "X-GoDaily-Client-Signature": signature_header(ip, secret, at or int(time.time())),
    }


def _bad_login(client: TestClient, phone: str, headers: dict[str, str] | None = None) -> int:
    res = client.post(
        f"{API}/auth/login",
        headers=headers or {},
        json={"phone": phone, "password": "wrong-password", "client": "web"},
    )
    return res.status_code


def test_client_ip_signature_matches_the_shared_test_vector() -> None:
    from app.core.client_ip import signature_header

    assert (
        signature_header("198.51.100.7", BFF_SECRET, 1_700_000_000) == f"t=1700000000,v1={VECTOR}"
    )


def test_signed_client_ips_get_their_own_login_bucket(
    client: TestClient, bff_secret: str, small_limits: None
) -> None:
    phones = [f"0101{n:07d}" for n in range(8)]
    a = [_bad_login(client, phones[i], _signed("198.51.100.7")) for i in range(4)]
    assert a[:3] == [401, 401, 401] and a[3] == 429
    # Another office user, another address: not blocked by the first one's failures.
    assert _bad_login(client, phones[5], _signed("203.0.113.20")) == 401


def test_forged_or_stale_client_ip_headers_are_ignored(
    client: TestClient, bff_secret: str, small_limits: None
) -> None:
    phones = [f"0102{n:07d}" for n in range(8)]
    forged = {"X-GoDaily-Client-IP": "192.0.2.1", "X-GoDaily-Client-Signature": "t=1,v1=00"}
    stale = _signed("192.0.2.2", at=int(time.time()) - 3600)
    wrong_key = _signed("192.0.2.3", secret="not-the-secret")
    # All three fall back to the connection's own address: one shared bucket.
    codes = [
        _bad_login(client, phones[0], forged),
        _bad_login(client, phones[1], stale),
        _bad_login(client, phones[2], wrong_key),
        _bad_login(client, phones[3]),
    ]
    assert codes == [401, 401, 401, 429]


def test_client_ip_header_is_ignored_without_a_configured_secret(
    client: TestClient, small_limits: None
) -> None:
    phones = [f"0103{n:07d}" for n in range(8)]
    codes = [_bad_login(client, phones[i], _signed(f"198.51.100.{i}")) for i in range(4)]
    assert codes[3] == 429


def test_audit_log_records_the_signed_client_ip(
    client: TestClient, db: Session, bff_secret: str
) -> None:
    from sqlalchemy import select

    from app.models.audit import AuditLog

    _bad_login(client, "01040000001", _signed("198.51.100.99"))
    row = db.scalars(
        select(AuditLog)
        .where(AuditLog.action == "auth.login.failed")
        .order_by(AuditLog.occurred_at.desc())
    ).first()
    assert row is not None
    assert str(row.ip_address) == "198.51.100.99"


def test_login_attempts_are_limited_per_account_across_addresses(
    client: TestClient, bff_secret: str, small_limits: None
) -> None:
    phone = "01050000001"
    codes = [_bad_login(client, phone, _signed(f"198.51.100.{10 + i}")) for i in range(5)]
    assert codes[:4] == [401] * 4 and codes[4] == 429, codes
    # Other accounts are not affected.
    assert _bad_login(client, "01050000002", _signed("198.51.100.50")) == 401
