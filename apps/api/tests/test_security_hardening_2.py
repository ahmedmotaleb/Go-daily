"""Regression tests for the second security audit (security/hardening-2).

Each test failed before its fix. The finding ids (S2-…) match
`go-daily-security-audit-2.md`.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.core.time import local_today
from app.models.driver import CompensationMethod
from tests.factories import (
    login_as,
    make_driver,
    make_plan,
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
