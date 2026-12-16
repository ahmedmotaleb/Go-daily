"""One table of every money movement: revenue, fuel, expenses, driver cash."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.core.time import local_today, utcnow
from app.models.driver import Driver
from app.models.fleet import Vehicle
from tests.factories import (
    expense_category_id,
    fuel_type_id,
    login_as,
    make_driver,
    make_vehicle,
)

URL = "/api/v1/finance/movements"


def _day(days_ago: int) -> date:
    return local_today() - timedelta(days=days_ago)


def _post(client: TestClient, h: dict[str, str], path: str, body: dict[str, Any]) -> Any:
    res = client.post(f"/api/v1/{path}", json=body, headers=h)
    assert res.status_code == 201, res.text
    return res.json()


def _seed_with(
    client: TestClient, db: Session, h: dict[str, str], vehicle: Vehicle, driver: Driver
) -> None:
    """Approved revenue 1000, fuel 200 + submitted fuel 50, expenses 30 + repair 300,
    and a 400 cash collection from the driver."""
    when = (utcnow() - timedelta(hours=1)).isoformat()
    common = {"vehicle_id": str(vehicle.id), "driver_id": str(driver.id)}
    _post(
        client,
        h,
        "revenue",
        {
            **common,
            "kind": "FIXED_ROUTE_COLLECTION",
            "occurred_on": _day(0).isoformat(),
            "amount": "1000",
            "loops_count": 4,
            "receipt": {
                "amount": "1000",
                "received_at": when,
                "method": "CASH",
                "received_by": "DRIVER",
            },
            "approve_now": True,
        },
    )
    db_fuel = {
        **common,
        "quantity": "10",
        "occurred_at": when,
    }
    _post(
        client,
        h,
        "fuel",
        {
            **db_fuel,
            "fuel_type_id": fuel_type_id(db, "GASOLINE"),
            "total_amount": "200",
            "approve_now": True,
        },
    )
    _post(
        client,
        h,
        "fuel",
        {**db_fuel, "fuel_type_id": fuel_type_id(db, "GASOLINE"), "total_amount": "50"},
    )
    for code, amount in (("TOLL", "30"), ("REPAIR", "300")):
        _post(
            client,
            h,
            "expenses",
            {
                **common,
                "category_id": expense_category_id(db, code),
                "amount": amount,
                "occurred_at": when,
                "approve_now": True,
            },
        )
    _post(
        client,
        h,
        "cash/collections",
        {"driver_id": str(driver.id), "amount": "400", "note": "تسليم نقدية"},
    )


def test_one_table_with_in_out_and_balance(client: TestClient, db: Session) -> None:
    user, h = login_as(client, db, UserRole.ACCOUNTANT)
    vehicle, driver = make_vehicle(db), make_driver(db)
    _seed_with(client, db, h, vehicle, driver)

    body = client.get(URL, params={"vehicle_id": str(vehicle.id)}, headers=h).json()
    # The cash collection has no close-out, so no vehicle: it is not in this filter.
    kinds = sorted(r["kind"] for r in body["items"])
    assert kinds == ["expense", "expense", "fuel", "fuel", "revenue"]
    totals = {t["kind"]: t for t in body["totals"]}
    assert totals["revenue"]["amount"] == "1000.00"
    assert totals["fuel"]["amount"] == "200.00"  # the submitted 50 does not count
    assert totals["fuel"]["pending_count"] == 1
    assert totals["expense"]["amount"] == "330.00"
    assert body["money_in"] == "1000.00"
    assert body["money_out"] == "530.00"
    assert body["balance"] == "470.00"
    assert body["maintenance"] == "300.00"

    rows = {(r["kind"], r["amount"]): r for r in body["items"]}
    repair = rows[("expense", "300.00")]
    assert repair["direction"] == "out"
    assert repair["expense_group"] == "MAINTENANCE"
    assert repair["vehicle_plate"] == vehicle.plate_number
    assert repair["driver_name"] == driver.full_name
    assert repair["created_by_name"] == user.full_name
    assert rows[("revenue", "1000.00")]["occurred_at"] is None
    assert rows[("revenue", "1000.00")]["direction"] == "in"

    by_driver = client.get(URL, params={"driver_id": str(driver.id)}, headers=h).json()
    cash = [r for r in by_driver["items"] if r["kind"] == "cash_collection"]
    assert len(cash) == 1 and cash[0]["status"] == "RECORDED" and cash[0]["direction"] == "in"
    # Cash handed over is custody coming back, never added to revenue.
    assert {t["kind"]: t["amount"] for t in by_driver["totals"]}["cash_collection"] == "400.00"
    assert by_driver["money_in"] == "1000.00"


def test_kind_status_and_date_filters(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ACCOUNTANT)
    vehicle, driver = make_vehicle(db), make_driver(db)
    _seed_with(client, db, h, vehicle, driver)
    base = {"driver_id": str(driver.id)}

    fuel = client.get(URL, params={**base, "kind": "fuel"}, headers=h).json()
    assert {r["kind"] for r in fuel["items"]} == {"fuel"} and fuel["total"] == 2
    assert [t["kind"] for t in fuel["totals"]] == ["fuel"]
    assert fuel["balance"] is None  # revenue was filtered out

    pending = client.get(URL, params={**base, "status": "SUBMITTED"}, headers=h).json()
    assert pending["total"] == 1 and pending["items"][0]["amount"] == "50.00"

    old = client.get(URL, params={**base, "date_to": _day(2).isoformat()}, headers=h).json()
    assert old["total"] == 0 and old["money_in"] == "0.00"

    bad = client.get(URL, params={"status": "PAID"}, headers=h)
    assert bad.status_code == 422
    backwards = client.get(
        URL,
        params={"date_from": _day(0).isoformat(), "date_to": _day(3).isoformat()},
        headers=h,
    )
    assert backwards.status_code == 422


def test_operations_never_sees_revenue(client: TestClient, db: Session) -> None:
    _, acc = login_as(client, db, UserRole.ACCOUNTANT)
    vehicle, driver = make_vehicle(db), make_driver(db)
    _seed_with(client, db, acc, vehicle, driver)

    _, ops = login_as(client, db, UserRole.OPERATIONS)
    body = client.get(
        URL, params={"driver_id": str(driver.id), "kind": "revenue"}, headers=ops
    ).json()
    assert body["items"] == [] and body["total"] == 0
    assert "revenue" not in body["kinds"]

    body = client.get(URL, params={"driver_id": str(driver.id)}, headers=ops).json()
    assert "revenue" not in {r["kind"] for r in body["items"]}
    assert "revenue" not in {t["kind"] for t in body["totals"]}
    assert body["money_in"] is None and body["balance"] is None
    assert body["money_out"] == "530.00"


def test_drivers_cannot_read_the_table(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.DRIVER)
    assert client.get(URL, headers=h).status_code == 403
