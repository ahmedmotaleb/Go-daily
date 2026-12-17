"""Partners, ownership versions and the net-income split (the partners' sheet)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.core.time import local_today
from app.models.fleet import Vehicle
from app.services.partners import periods
from tests.factories import (
    expense_category_id,
    fuel_type_id,
    local_noon,
    login_as,
    make_vehicle,
)

API = "/api/v1/partners"


def _last_month() -> tuple[date, date]:
    end = local_today().replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def _post(client: TestClient, h: dict[str, str], path: str, body: dict[str, Any]) -> Any:
    res = client.post(f"/api/v1/{path}", json=body, headers=h)
    assert res.status_code == 201, res.text
    return res.json()


def _partner(client: TestClient, h: dict[str, str], name: str) -> str:
    return str(_post(client, h, "partners", {"name": name})["id"])


def _money(client: TestClient, db: Session, h: dict[str, str], vehicle: Vehicle, day: date) -> None:
    """Bus B in the test: revenue 3000, fuel 300, repair (maintenance) 100."""
    common = {"vehicle_id": str(vehicle.id), "approve_now": True}
    _post(
        client,
        h,
        "revenue",
        {**common, "kind": "OTHER", "occurred_on": day.isoformat(), "amount": "3000"},
    )
    when = local_noon(day).isoformat()
    _post(
        client,
        h,
        "fuel",
        {
            **common,
            "fuel_type_id": fuel_type_id(db, "GASOLINE"),
            "quantity": "20",
            "total_amount": "300",
            "occurred_at": when,
        },
    )
    _post(
        client,
        h,
        "expenses",
        {
            **common,
            "category_id": expense_category_id(db, "REPAIR"),
            "amount": "100",
            "occurred_at": when,
        },
    )


def test_split_follows_the_sheet(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ADMIN)
    start, end = _last_month()
    day = start + timedelta(days=5)
    bus_a, bus_b = make_vehicle(db), make_vehicle(db)
    _money(client, db, h, bus_b, day)
    _post(
        client,
        h,
        "revenue",
        {
            "vehicle_id": str(bus_a.id),
            "kind": "OTHER",
            "occurred_on": day.isoformat(),
            "amount": "1000",
            "approve_now": True,
        },
    )
    direct, big, small = (_partner(client, h, n) for n in ("شريك مباشر", "شريك أ", "شريك ب"))
    _post(
        client,
        h,
        "partners/ownership-versions",
        {
            "effective_from": (start - timedelta(days=30)).isoformat(),
            "driver_share_percent": "33.33",
            "management_fee_percent": "10",
            "fee_remainder_partner_id": big,
            "stakes": [
                {"partner_id": direct, "vehicle_id": str(bus_a.id), "percent": "58.06"},
                {"partner_id": big, "percent": "60"},
                {"partner_id": small, "percent": "40"},
            ],
            "fixed_fees": [{"partner_id": small, "monthly_amount": "100"}],
        },
    )

    body = client.get(
        f"{API}/distribution",
        params={"date_from": start.isoformat(), "date_to": end.isoformat()},
        headers=h,
    ).json()
    [period] = body["periods"]
    rows = {r["vehicle"]["id"]: r for r in period["vehicles"]}
    b = rows[str(bus_b.id)]
    assert b["net_after_expenses"] == "2700.00"  # 3000 - 300 fuel; repair comes later
    assert b["driver_share"] == "899.91"  # 33.33% of 2700
    assert b["maintenance"] == "100.00"
    assert b["net_income"] == "1700.09"
    a = rows[str(bus_a.id)]
    assert a["net_income"] == "666.70"
    assert a["direct"][0]["amount"] == "387.09"  # 58.06% of bus A, paid directly
    assert a["to_pool"] == "279.61"
    assert period["pool"] == "1979.70"
    assert period["management_fee"] == "197.97"  # 10% of the pool
    assert period["fixed_fees"][0]["amount"] == "100.00"
    assert period["fee_remainder"]["amount"] == "97.97"
    assert period["distributable"] == "1781.73"
    shares = {p["partner"]["id"]: p["amount"] for p in period["partners"]}
    assert shares == {big: "1069.04", small: "712.69"}
    totals = {p["partner"]["id"]: p["total"] for p in body["partners"]}
    assert totals[direct] == "387.09"
    assert totals[small] == "812.69"  # dividend + fixed fee
    assert totals[big] == "1167.01"  # dividend + rest of the fee


def test_a_new_version_mid_month_cuts_the_month(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ADMIN)
    start, end = _last_month()
    cut = start + timedelta(days=20)
    one, two = _partner(client, h, "شريك ج"), _partner(client, h, "شريك د")

    def version(day: date, fee: str) -> Any:
        return _post(
            client,
            h,
            "partners/ownership-versions",
            {
                "effective_from": day.isoformat(),
                "driver_share_percent": "33.33",
                "management_fee_percent": "10",
                "stakes": [{"partner_id": one, "percent": "100"}],
                "fixed_fees": [{"partner_id": two, "monthly_amount": fee}],
            },
        )

    version(start - timedelta(days=60), "500")
    later = version(cut, "300")
    _money(client, db, h, make_vehicle(db), start + timedelta(days=2))
    _money(client, db, h, make_vehicle(db), cut + timedelta(days=1))
    params = {"date_from": start.isoformat(), "date_to": end.isoformat()}
    body = client.get(f"{API}/distribution", params=params, headers=h).json()
    first, second = body["periods"]
    assert (first["start"], first["end"]) == (start.isoformat(), (cut - timedelta(1)).isoformat())
    assert second["version_id"] == later["id"]
    assert first["fixed_fees"][0]["amount"] != "0.00"
    assert second["fixed_fees"] == []  # the month's fixed fee was paid in the first part

    # Voiding the later version brings back one period with the first rates.
    res = client.post(
        f"{API}/ownership-versions/{later['id']}/void", json={"reason": "تاريخ خاطئ"}, headers=h
    )
    assert res.status_code == 200, res.text
    body = client.get(f"{API}/distribution", params=params, headers=h).json()
    assert len(body["periods"]) == 1


def test_version_rules(client: TestClient, db: Session) -> None:
    _, h = login_as(client, db, UserRole.ADMIN)
    one = _partner(client, h, "شريك هـ")
    base = {
        "effective_from": "2026-01-01",
        "driver_share_percent": "33.33",
        "management_fee_percent": "10",
    }
    res = client.post(
        f"{API}/ownership-versions",
        json={**base, "stakes": [{"partner_id": one, "percent": "90"}]},
        headers=h,
    )
    assert res.status_code == 422 and res.json()["error"]["code"] == "pool_not_100"
    ok = {**base, "stakes": [{"partner_id": one, "percent": "100"}]}
    assert client.post(f"{API}/ownership-versions", json=ok, headers=h).status_code == 201
    again = client.post(f"{API}/ownership-versions", json=ok, headers=h)
    assert again.status_code == 409
    dup = client.post(API, json={"name": "شريك هـ"}, headers=h)
    assert dup.status_code == 422 and dup.json()["error"]["code"] == "duplicate_name"


def test_permissions(client: TestClient, db: Session) -> None:
    _, acc = login_as(client, db, UserRole.ACCOUNTANT)
    assert client.get(API, headers=acc).status_code == 200
    assert client.post(API, json={"name": "شريك و"}, headers=acc).status_code == 403
    _, ops = login_as(client, db, UserRole.OPERATIONS)
    assert client.get(API, headers=ops).status_code == 403


def test_periods_are_months_cut_at_version_starts() -> None:
    got = periods(date(2026, 8, 15), date(2026, 10, 10), [date(2026, 9, 24), date(2026, 1, 1)])
    assert got == [
        (date(2026, 8, 15), date(2026, 8, 31)),
        (date(2026, 9, 1), date(2026, 9, 23)),
        (date(2026, 9, 24), date(2026, 9, 30)),
        (date(2026, 10, 1), date(2026, 10, 10)),
    ]
