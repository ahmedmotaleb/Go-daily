"""Whole-body validation errors must reach the user in Arabic, not as a generic message."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from tests.factories import login_as, make_driver


def test_a_body_level_rule_becomes_the_message(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    driver = make_driver(db)
    today = date.today()
    res = client.post(
        "/api/v1/settlements",
        headers=h,
        json={
            "driver_id": str(driver.id),
            "period_start": today.isoformat(),
            "period_end": (today + timedelta(days=200)).isoformat(),
        },
    )
    assert res.status_code == 422
    err = res.json()["error"]
    assert err["code"] == "validation_error"
    # The rule itself is the message the form shows, without Pydantic's English prefix.
    assert err["message"] == "فترة التسوية لا تتجاوز ثلاثة أشهر"
    assert all("Value error" not in f["msg"] for f in err["details"]["fields"])


def test_field_errors_keep_the_generic_message_and_arabic_details(
    client: TestClient, db: Session
) -> None:
    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    res = client.post(
        "/api/v1/settlements",
        headers=h,
        json={"driver_id": 5, "period_start": "x", "period_end": "2026-01-01"},
    )
    assert res.status_code == 422
    err = res.json()["error"]
    assert err["message"] == "البيانات المدخلة غير صحيحة"
    msgs = {tuple(f["loc"]): f["msg"] for f in err["details"]["fields"]}
    assert msgs[("body", "driver_id")] == "معرّف غير صحيح"
    assert msgs[("body", "period_start")] == "تاريخ غير صحيح"
