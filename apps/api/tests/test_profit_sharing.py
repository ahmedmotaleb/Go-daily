"""Profit sharing end to end: day review, weekly driver close, monthly distribution."""

from __future__ import annotations

import io
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.permissions import UserRole
from app.core.time import local_today, utcnow, week_start
from app.models.audit import AuditLog
from app.models.driver import CompensationMethod, Driver
from app.models.finance import (
    DriverLedgerEntry,
    Expense,
    LedgerEntryType,
    LedgerSource,
    RecordStatus,
    RevenueEntry,
)
from app.models.fleet import Vehicle
from app.models.profit import MonthlyCloseVehicle
from app.models.user import AuthSession
from app.services import cash, driver_ledger
from tests.factories import (
    expense_category_id,
    fuel_type_id,
    local_noon,
    login_as,
    make_completed_shift,
    make_driver,
    make_driver_account,
    make_plan,
    make_vehicle,
    start_photo,
)

D = Decimal
API = "/api/v1"
DA = f"{API}/driver"
THIS_MONTH = local_today().replace(day=1)
MONTH = (THIS_MONTH - timedelta(days=1)).replace(day=1)
EARLIER = (MONTH - timedelta(days=1)).replace(day=1)
WEEK = week_start(local_today()) - timedelta(days=7)


class Fleet:
    """An admin and shortcuts for the calls these tests repeat."""

    def __init__(self, client: TestClient, db: Session) -> None:
        self.client, self.db = client, db
        self.admin, self.h = login_as(client, db, UserRole.ADMIN)

    def post(self, path: str, body: dict[str, Any] | None = None, status: int = 200) -> Any:
        res = self.client.post(f"{API}{path}", headers=self.h, json=body or {})
        assert res.status_code == status, res.text
        return res.json()

    def refused(self, path: str, body: dict[str, Any] | None = None) -> str:
        res = self.client.post(f"{API}{path}", headers=self.h, json=body or {})
        assert 400 <= res.status_code < 500, res.text
        code: str = res.json()["error"]["code"]
        return code

    def get(self, path: str) -> Any:
        res = self.client.get(f"{API}{path}", headers=self.h)
        assert res.status_code == 200, res.text
        return res.json()

    def vehicle(self, start: date = EARLIER, **terms: Any) -> Vehicle:
        vehicle = make_vehicle(self.db)
        self.post(
            f"/vehicles/{vehicle.id}/profit-terms",
            {"effective_from": start.isoformat(), **terms},
            201,
        )
        return vehicle

    def closeout(
        self,
        driver: Driver,
        vehicle: Vehicle,
        day: date,
        revenue: str,
        *,
        gas: str = "0",
        toll: str = "0",
        items: list[dict[str, Any]] | None = None,
        operation: str = "FIXED_ROUTE",
        **extra: Any,
    ) -> Any:
        shift = make_completed_shift(self.db, driver, vehicle, day=day, operation_code=operation)
        return self.post(
            f"/cash/shifts/{shift.id}/closeout",
            {
                "end_odometer_km": 1_100,
                "collection_amount": revenue,
                "gas_quantity": "10" if D(gas) else "0",
                "gas_amount": gas,
                "toll_amount": toll,
                "maintenance_kind": "NONE",
                "items": items or [],
                **extra,
            },
            201,
        )

    def item(self, code: str, amount: str, **extra: Any) -> dict[str, Any]:
        return {"category_id": expense_category_id(self.db, code), "amount": amount, **extra}

    def log(self, vehicle: Vehicle, day: date) -> Any:
        page = self.get(f"/profit/day-logs?vehicle_id={vehicle.id}&date_from={day}&date_to={day}")
        assert page["total"] == 1
        return page["items"][0]

    def detail(self, vehicle: Vehicle, day: date) -> Any:
        return self.get(f"/profit/day-logs/{self.log(vehicle, day)['id']}")

    def edit(self, vehicle: Vehicle, day: date, **body: Any) -> Any:
        path = f"/profit/day-logs/{self.log(vehicle, day)['id']}/edit-approve"
        return self.post(path, {"reason": "تصحيح اليوم", **body})

    def agree_on_cash(self, driver: Driver, expected: Decimal | None = None) -> None:
        """The cash board asks for exactly the cash the ledger says he holds."""
        entries = self.db.scalars(
            select(DriverLedgerEntry.amount).where(
                DriverLedgerEntry.driver_id == driver.id,
                DriverLedgerEntry.voided_at.is_(None),
                DriverLedgerEntry.entry_type.in_(
                    (
                        LedgerEntryType.CASH_COLLECTED,
                        LedgerEntryType.REIMBURSEMENT,
                        LedgerEntryType.CASH_HANDOVER,
                    )
                ),
            )
        ).all()
        due = -sum(entries, D(0))
        assert cash.outstanding(self.db, driver.id) == due
        assert expected is None or due == expected

    def approve(self, vehicle: Vehicle, day: date) -> Any:
        return self.post(f"/profit/day-logs/{self.log(vehicle, day)['id']}/approve")

    def worked(self, driver: Driver, vehicle: Vehicle, day: date, revenue: str, **kw: Any) -> Any:
        self.closeout(driver, vehicle, day, revenue, **kw)
        return self.approve(vehicle, day)

    def expense(self, vehicle: Vehicle, day: date, code: str, amount: str, **kw: Any) -> Any:
        return self.post(
            "/expenses",
            {
                "vehicle_id": str(vehicle.id),
                "category_id": expense_category_id(self.db, code),
                "amount": amount,
                "occurred_at": local_noon(day).isoformat(),
                "payment_method": "CASH",
                "paid_by": "COMPANY",
                "approve_now": True,
                **kw,
            },
            201,
        )

    def owners(self, unit: dict[str, str], *percents: str, start: date = MONTH) -> list[str]:
        ids = [
            self.post("/shareholders", {"full_name": f"مساهم {uuid.uuid4().hex[:8]}"}, 201)["id"]
            for _ in percents
        ]
        self.post(
            "/profit/ownership",
            {
                **unit,
                "effective_from": start.isoformat(),
                "shares": [
                    {"shareholder_id": i, "percentage": p}
                    for i, p in zip(ids, percents, strict=True)
                ],
            },
            201,
        )
        return ids

    def close_month(self, unit: dict[str, str], month: date = MONTH) -> Any:
        return self.post("/profit/months/close", {**unit, "month": month.isoformat()}, 201)

    def close_week(self, driver: Driver, start: date = WEEK) -> Any:
        return self.post(
            "/profit/weeks/close",
            {"driver_id": str(driver.id), "period_start": start.isoformat()},
            201,
        )

    def ledger(self, driver: Driver) -> list[DriverLedgerEntry]:
        return list(
            self.db.scalars(
                select(DriverLedgerEntry).where(
                    DriverLedgerEntry.driver_id == driver.id,
                    DriverLedgerEntry.source_type.in_(
                        (LedgerSource.WEEKLY_CLOSE, LedgerSource.DRIVER_CHARGE)
                    ),
                    DriverLedgerEntry.voided_at.is_(None),
                )
            ).all()
        )


@pytest.fixture
def fleet(client: TestClient, db: Session) -> Fleet:
    return Fleet(client, db)


def money(value: Any) -> D:
    return D(str(value))


# --- 1. A profitable period, split 1/3 and 2/3 --------------------


def test_profitable_week_splits_one_third_two_thirds(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    day = fleet.worked(driver, vehicle, WEEK, "1500", gas="200", toll="100")
    assert day["status"] == "APPROVED"
    assert money(day["operating_remainder"]) == D("1200.00")
    fleet.worked(driver, vehicle, WEEK + timedelta(days=1), "1000", gas="100")

    week = fleet.close_week(driver)
    assert money(week["gross_revenue"]) == D("2500.00")
    assert money(week["shared_expenses"]) == D("400.00")
    assert money(week["driver_share"]) == D("700.00")
    assert money(week["company_share"]) == D("1400.00")
    assert money(week["net_amount"]) == D("700.00")
    assert len(week["days"]) == 2
    entries = fleet.ledger(driver)
    assert [(e.entry_type, e.amount) for e in entries] == [(LedgerEntryType.EARNING, D("700.00"))]


# --- 2. Loss days --------------------


def test_loss_days_are_summed_not_clamped(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    loss = fleet.worked(driver, vehicle, WEEK, "100", gas="400")
    assert money(loss["operating_remainder"]) == D("-300.00")
    fleet.worked(driver, vehicle, WEEK + timedelta(days=1), "900")
    assert money(fleet.close_week(driver)["driver_share"]) == D("200.00")


def test_a_losing_week_is_debt_that_later_weeks_pay_off(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    before = WEEK - timedelta(days=7)
    fleet.worked(driver, vehicle, before, "0", gas="300")
    fleet.worked(driver, vehicle, WEEK, "900")

    first = fleet.close_week(driver, before)
    assert money(first["net_amount"]) == D("-100.00")
    entry = fleet.ledger(driver)[0]
    assert (entry.entry_type, entry.amount) == (LedgerEntryType.ADJUSTMENT, D("-100.00"))
    base = driver_ledger.balance(db, driver.id)
    second = fleet.close_week(driver)
    assert money(second["net_amount"]) == D("300.00")
    assert driver_ledger.balance(db, driver.id) == base + D("300.00")


# --- 3. Who bears which cost --------------------


def test_each_scope_hits_only_its_own_share(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    fleet.owners(unit, "100")
    day = MONTH + timedelta(days=10)
    # An oil change is shared by its category; the engine repair is the owner's.
    fleet.worked(driver, vehicle, day, "1000", items=[fleet.item("OIL_CHANGE", "100")])
    fleet.expense(vehicle, day, "MAJOR_REPAIR", "150")
    fine = fleet.expense(vehicle, day, "FINE", "90", driver_id=str(driver.id))
    assert fine["scope"] == "DRIVER_ONLY"

    month = fleet.close_month(unit)
    assert money(month["gross_revenue"]) == D("1000.00")
    assert money(month["shared_expenses"]) == D("100.00")
    assert money(month["driver_share"]) == D("300.00")
    assert money(month["company_gross_share"]) == D("600.00")
    assert money(month["owner_maintenance"]) == D("150.00")
    assert money(month["net_profit"]) == D("450.00")
    assert money(month["management_fee"]) == D("45.00")
    assert money(month["distributable_profit"]) == D("405.00")

    week = fleet.close_week(driver, week_start(day))
    assert money(week["driver_share"]) == D("300.00")
    assert money(week["driver_charges"]) == D("90.00")
    assert money(week["net_amount"]) == D("210.00")
    assert {(e.entry_type, e.amount) for e in fleet.ledger(driver)} == {
        (LedgerEntryType.EARNING, D("300.00")),
        (LedgerEntryType.DEDUCTION, D("-90.00")),
    }


def test_a_fine_the_driver_paid_himself_is_not_charged_twice(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    closeout = fleet.closeout(driver, vehicle, WEEK, "900", items=[fleet.item("FINE", "60")])
    # The cash he collected is due in full: the fine came out of his own money.
    assert money(closeout["net_amount"]) == D("900.00")
    fleet.approve(vehicle, WEEK)
    week = fleet.close_week(driver)
    assert money(week["driver_share"]) == D("300.00")
    assert money(week["driver_charges"]) == D("0.00")
    assert money(week["self_paid_charges"]) == D("60.00")
    assert money(week["net_amount"]) == D("300.00")
    reimbursed = db.scalars(
        select(DriverLedgerEntry).where(
            DriverLedgerEntry.driver_id == driver.id,
            DriverLedgerEntry.entry_type == LedgerEntryType.REIMBURSEMENT,
        )
    ).all()
    assert reimbursed == []


def test_a_fine_on_a_vehicle_without_terms_keeps_its_old_meaning(fleet: Fleet, db: Session) -> None:
    vehicle = make_vehicle(db)
    assert fleet.expense(vehicle, WEEK, "FINE", "50")["scope"] == "SHARED_OPERATING"
    res = fleet.client.post(
        f"{API}/expenses",
        headers=fleet.h,
        json={
            "vehicle_id": str(vehicle.id),
            "category_id": expense_category_id(db, "FINE"),
            "amount": "50",
            "scope": "DRIVER_ONLY",
            "occurred_at": local_noon(WEEK).isoformat(),
            "payment_method": "CASH",
            "paid_by": "COMPANY",
        },
    )
    assert res.status_code == 422


# --- 4. Fee, loss carry-forward and the order of months -----------------------------------


def test_no_fee_on_a_loss_and_the_loss_comes_off_the_next_month(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    fleet.owners(unit, "60", "40", start=EARLIER)
    fleet.worked(driver, vehicle, EARLIER + timedelta(days=3), "300")
    fleet.expense(vehicle, EARLIER + timedelta(days=4), "MAJOR_REPAIR", "500")
    fleet.worked(driver, vehicle, MONTH + timedelta(days=3), "1500")

    # The later month waits: the loss must reach it.
    res = fleet.client.post(
        f"{API}/profit/months/close", headers=fleet.h, json={**unit, "month": MONTH.isoformat()}
    )
    assert res.status_code == 409
    issues = res.json()["error"]["details"]["issues"]
    assert "EARLIER_MONTH_OPEN" in {i["code"] for i in issues}

    first = fleet.close_month(unit, EARLIER)
    assert money(first["net_profit"]) == D("-300.00")
    assert money(first["management_fee"]) == 0
    assert money(first["distributable_profit"]) == 0
    assert money(first["loss_carried_forward"]) == D("300.00")

    second = fleet.close_month(unit)
    assert money(second["loss_brought_forward"]) == D("300.00")
    assert money(second["net_profit"]) == D("1000.00")
    assert money(second["management_fee"]) == D("70.00")
    assert money(second["distributable_profit"]) == D("630.00")
    amounts = [money(d["distributable_amount"]) for d in second["distributions"]]
    assert amounts == [D("378.00"), D("252.00")]

    # An earlier month cannot reopen under a later one.
    assert fleet.refused(f"/profit/months/{first['close_id']}/void", {"reason": "مراجعة"}) == (
        "later_month_closed"
    )
    voided = fleet.post(f"/profit/months/{second['close_id']}/void", {"reason": "مراجعة"})
    assert voided["voided_at"]
    again = fleet.close_month(unit)
    assert money(again["distributable_profit"]) == D("630.00")


# --- 5. A vehicle on its own and vehicles in a pool --------------------


def test_pooled_vehicles_are_split_per_vehicle_then_distributed_once(
    fleet: Fleet, db: Session
) -> None:
    alone, a = fleet.vehicle(), fleet.vehicle()
    b = fleet.vehicle(driver_numerator=1, driver_denominator=2)
    driver, second = make_driver(db), make_driver(db)
    pool = fleet.post("/vehicle-pools", {"name": "دمج 1"}, 201)
    for v in (a, b):
        fleet.post(
            f"/vehicle-pools/{pool['id']}/vehicles",
            {"vehicle_id": str(v.id), "effective_from": EARLIER.isoformat()},
        )
    fleet.owners({"pool_id": pool["id"]}, "50", "30", "20")
    fleet.owners({"vehicle_id": str(alone.id)}, "100")
    day = MONTH + timedelta(days=5)
    fleet.worked(driver, a, day, "900")  # company 600
    fleet.worked(second, b, day, "1000")  # company 500
    fleet.worked(driver, alone, day + timedelta(days=1), "300")  # company 200
    fleet.expense(b, day, "MAJOR_REPAIR", "700")  # b alone would lose 200

    pooled = fleet.close_month({"pool_id": pool["id"]})
    assert len(pooled["vehicles"]) == 2
    assert money(pooled["company_gross_share"]) == D("1100.00")
    assert money(pooled["net_profit"]) == D("400.00")
    assert money(pooled["management_fee"]) == D("40.00")
    amounts = [money(d["distributable_amount"]) for d in pooled["distributions"]]
    assert amounts == [D("180.00"), D("108.00"), D("72.00")]

    single = fleet.close_month({"vehicle_id": str(alone.id)})
    assert money(single["distributable_profit"]) == D("180.00")
    # A pooled vehicle has no month of its own.
    assert fleet.refused(
        "/profit/months/close", {"vehicle_id": str(a.id), "month": MONTH.isoformat()}
    )
    # Its closed month cannot move out of the pool either.
    assert (
        fleet.refused(
            f"/vehicle-pools/{pool['id']}/vehicles/{a.id}/remove", {"from_month": MONTH.isoformat()}
        )
        == "closed"
    )


# --- 6. Duplicates, locks and percentages --------------------


def test_one_log_per_vehicle_and_day_even_with_two_drivers(fleet: Fleet, db: Session) -> None:
    vehicle = fleet.vehicle()
    first, second = make_driver(db), make_driver(db)
    fleet.closeout(first, vehicle, WEEK, "900", gas="300")
    fleet.closeout(second, vehicle, WEEK, "300")
    log = fleet.log(vehicle, WEEK)
    assert len(log["drivers"]) == 2
    assert (
        fleet.refused(
            "/profit/day-logs", {"vehicle_id": str(vehicle.id), "service_date": WEEK.isoformat()}
        )
        == "duplicate_day"
    )
    fleet.approve(vehicle, WEEK)
    # Each driver gets a third of his own shift, not of the day.
    assert money(fleet.close_week(first)["driver_share"]) == D("200.00")
    assert money(fleet.close_week(second)["driver_share"]) == D("100.00")
    assert (
        fleet.refused(
            "/profit/weeks/close", {"driver_id": str(first.id), "period_start": WEEK.isoformat()}
        )
        == "already_closed"
    )


def test_approved_and_closed_days_are_locked_everywhere(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    closeout = fleet.closeout(driver, vehicle, WEEK, "900", gas="150", toll="50")
    log = fleet.approve(vehicle, WEEK)
    ids = {r["record"]: r["record_id"] for r in log["records"]}
    reason = {"reason": "تعديل"}
    assert fleet.refused(f"/expenses/{ids['expense']}/void", reason) == "day_approved"
    assert fleet.refused(f"/fuel/{ids['fuel']}/void", reason) == "day_approved"
    assert fleet.refused(f"/cash/closeouts/{closeout['id']}/void", reason) == "day_approved"
    late = {
        "vehicle_id": str(vehicle.id),
        "driver_id": str(driver.id),
        "category_id": expense_category_id(db, "TOLL"),
        "amount": "10",
        "occurred_at": local_noon(WEEK).isoformat(),
        "payment_method": "CASH",
        "paid_by": "COMPANY",
    }
    assert fleet.refused("/expenses", late) == "day_approved"

    # Reopened, it can change; approved again and closed, it cannot.
    fleet.post(f"/profit/day-logs/{log['id']}/reopen", {"reason": "كارتة ناقصة"})
    fleet.post("/expenses", late, 201)
    fleet.approve(vehicle, WEEK)
    week = fleet.close_week(driver)
    assert money(week["shared_expenses"]) == D("210.00")
    assert fleet.refused(f"/profit/day-logs/{log['id']}/reopen", reason) == "week_closed"
    charge = {**late, "category_id": expense_category_id(db, "FINE")}
    assert fleet.refused("/expenses", charge) == "week_closed"
    # The owner's costs are not the driver's: his closed week does not stop them.
    fleet.expense(vehicle, WEEK, "MAJOR_REPAIR", "20")

    fleet.post(f"/profit/weeks/{week['close_id']}/void", {"reason": "خطأ في الأسبوع"})
    assert fleet.ledger(driver) == []
    fleet.post("/expenses", charge, 201)


def test_a_closed_month_locks_its_records(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    fleet.owners(unit, "100")
    day = MONTH + timedelta(days=8)
    log = fleet.worked(driver, vehicle, day, "900")
    fleet.close_month(unit)
    assert (
        fleet.refused(f"/profit/day-logs/{log['id']}/reopen", {"reason": "تعديل"}) == "month_closed"
    )
    late = {
        "vehicle_id": str(vehicle.id),
        "category_id": expense_category_id(db, "MAJOR_REPAIR"),
        "amount": "10",
        "occurred_at": local_noon(day).isoformat(),
        "payment_method": "CASH",
        "paid_by": "COMPANY",
    }
    assert fleet.refused("/expenses", late) == "month_closed"
    # Neither the owners nor the terms of a closed month can change.
    holder = fleet.get("/shareholders")[0]["id"]
    shares = [{"shareholder_id": holder, "percentage": "100"}]
    body = {**unit, "effective_from": MONTH.isoformat(), "shares": shares}
    assert fleet.refused("/profit/ownership", body) == "closed"
    terms = {"effective_from": (day - timedelta(days=1)).isoformat()}
    assert fleet.refused(f"/vehicles/{vehicle.id}/profit-terms", terms) == "closed"


@pytest.mark.parametrize("percents", [("50", "49.99"), ("60", "40.01"), ("100", "100")])
def test_percentages_must_total_exactly_100(
    fleet: Fleet, db: Session, percents: tuple[str, str]
) -> None:
    vehicle = fleet.vehicle()
    ids = [fleet.post("/shareholders", {"full_name": f"م {n}"}, 201)["id"] for n in range(2)]
    shares = [{"shareholder_id": i, "percentage": p} for i, p in zip(ids, percents, strict=True)]
    body = {
        "vehicle_id": str(vehicle.id),
        "effective_from": MONTH.isoformat(),
        "shares": shares,
    }
    res = fleet.client.post(f"{API}/profit/ownership", headers=fleet.h, json=body)
    assert res.status_code == 422
    assert "100" in res.text


def test_the_database_itself_refuses_a_wrong_total(fleet: Fleet, db: Session) -> None:
    vehicle = fleet.vehicle()
    fleet.owners({"vehicle_id": str(vehicle.id)}, "50", "50")
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(DBAPIError), db.begin_nested():
        db.execute(text("UPDATE ownership_shares SET percentage = 40 WHERE percentage = 50"))


# --- Review: edit, return, reject --------------------


def test_edit_and_approve_keeps_an_audit_of_every_field(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.closeout(
        driver, vehicle, WEEK, "900", gas="150", toll="50", items=[fleet.item("WASHING", "30")]
    )
    log = fleet.get(f"/profit/day-logs/{fleet.log(vehicle, WEEK)['id']}")
    by_label = {r["kind"] + r["record"] + str(money(r["amount"])): r for r in log["records"]}
    revenue = by_label["REVENUErevenue900.00"]["record_id"]
    toll = by_label["SHAREDexpense50.00"]["record_id"]
    wash = by_label["SHAREDexpense30.00"]["record_id"]
    out = fleet.post(
        f"/profit/day-logs/{log['id']}/edit-approve",
        {
            "reason": "مراجعة الإيصالات",
            "edits": [
                {"record": "revenue", "record_id": revenue, "amount": "960"},
                {"record": "expense", "record_id": toll, "scope": "OWNER_MAINTENANCE"},
                {"record": "expense", "record_id": wash, "reject": True},
            ],
        },
    )
    assert out["status"] == "APPROVED"
    assert money(out["gross_revenue"]) == D("960.00")
    assert money(out["shared_expenses"]) == D("150.00")
    assert money(out["owner_maintenance"]) == D("50.00")
    row = db.scalar(
        select(AuditLog).where(
            AuditLog.entity_id == revenue, AuditLog.action == "revenue_entry.updated"
        )
    )
    assert row is not None
    assert row.actor_user_id == fleet.admin.id
    assert row.reason == "مراجعة الإيصالات"
    assert row.changes == {"amount": {"old": "900.00", "new": "960.00"}}
    # The cash the driver holds follows the corrected income.
    entry = db.get(RevenueEntry, uuid.UUID(revenue))
    assert entry is not None and entry.status is RecordStatus.APPROVED
    held = [r.amount for r in entry.receipts if r.voided_at is None]
    assert held == [D("960.00")]
    rejected = db.get(Expense, uuid.UUID(wash))
    assert rejected is not None and rejected.status is RecordStatus.REJECTED


def test_edit_needs_a_reason_and_a_record_of_that_day(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.closeout(driver, vehicle, WEEK, "900")
    path = f"/profit/day-logs/{fleet.log(vehicle, WEEK)['id']}/edit-approve"
    assert fleet.refused(path, {"edits": []}) == "validation_error"
    foreign = {"record": "expense", "record_id": str(uuid.uuid4()), "amount": "5"}
    assert fleet.refused(path, {"reason": "سبب", "edits": [foreign]}) == "validation_error"
    assert fleet.log(vehicle, WEEK)["status"] == "PENDING_REVIEW"


def test_returned_day_goes_back_to_the_driver_and_is_sent_again(
    client: TestClient, fleet: Fleet, db: Session
) -> None:
    vehicle = make_vehicle(db, current_odometer_km=50_000)
    fleet.post(f"/vehicles/{vehicle.id}/profit-terms", {"effective_from": EARLIER.isoformat()}, 201)
    _, _, h, _ = make_driver_account(client, db, vehicle=vehicle)
    options = client.get(f"{DA}/closeout-options?vehicle_id={vehicle.id}", headers=h).json()
    assert options["profit_sharing"] and options["driver_entered"]
    assert "OIL_CHANGE" in {c["code"] for c in options["categories"]}
    shift = client.post(
        f"{DA}/shifts/start",
        headers=h,
        json={
            "vehicle_id": str(vehicle.id),
            "start_odometer_km": 50_000,
            "start_odometer_photo_id": start_photo(client, h),
        },
    ).json()
    body = {
        "end_odometer_km": 50_080,
        "collection_amount": "700",
        "toll_amount": "0",
        "maintenance_kind": "NONE",
        "items": [fleet.item("TIRE_REPAIR", "40", notes="تصليح كاوتش")],
    }
    sent = client.post(f"{DA}/shifts/{shift['id']}/closeout", headers=h, json=body)
    assert sent.status_code == 201, sent.text
    line = next(ln for ln in sent.json()["lines"] if ln["key"] == "item")
    photo = client.post(
        f"{DA}/closeouts/{sent.json()['id']}/items/{line['expense_id']}/receipt",
        headers=h,
        files={"file": ("r.png", b"\x89PNG\r\n\x1a\n" + b"r" * 50, "image/png")},
    )
    assert photo.status_code == 201, photo.text
    # Locked for the driver once sent.
    twice = client.post(f"{DA}/shifts/{shift['id']}/closeout", headers=h, json=body)
    assert twice.json()["error"]["code"] == "already_closed_out"

    day = local_today()
    log = fleet.log(vehicle, day)
    detail = fleet.get(f"/profit/day-logs/{log['id']}")
    assert [len(r["attachment_ids"]) for r in detail["records"] if r["record"] == "expense"] == [1]
    fleet.post(f"/profit/day-logs/{log['id']}/return", {"reason": "راجع التحصيل"})
    account = client.get(f"{DA}/account", headers=h).json()
    assert [r["reason"] for r in account["returned"]] == ["راجع التحصيل"]
    assert account["returned"][0]["vehicle_id"] == str(vehicle.id)
    assert account["returned"][0]["asks_ride_hailing"] is False
    # The form opens with what was sent, not empty.
    form = account["returned"][0]["sent"]
    assert money(form["collection_amount"]) == D("700.00")
    assert form["gas_quantity"] is None and form["day_off"] is False
    assert [(i["category"]["code"], money(i["amount"]), i["notes"]) for i in form["items"]] == [
        ("TIRE_REPAIR", D("40.00"), "تصليح كاوتش")
    ]
    assert money(account["outstanding"]) == 0

    again = client.post(
        f"{DA}/shifts/{shift['id']}/closeout",
        headers=h,
        json={**body, "collection_amount": "750"},
    )
    assert again.status_code == 201, again.text
    log = fleet.log(vehicle, day)
    assert log["status"] == "PENDING_REVIEW"
    assert money(log["gross_revenue"]) == D("750.00")
    assert client.get(f"{DA}/account", headers=h).json()["returned"] == []


def test_a_day_off_can_still_carry_money_and_a_working_shift_wins(
    fleet: Fleet, db: Session
) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle(daily_target="900")
    fleet.closeout(driver, vehicle, WEEK, "100", day_off=True)
    log = fleet.log(vehicle, WEEK)
    assert log["day_status"] == "DAY_OFF"
    assert money(log["target_amount"]) == D("900.00")
    fleet.closeout(make_driver(db), vehicle, WEEK, "200")
    assert fleet.log(vehicle, WEEK)["day_status"] == "WORK_SHIFT"


def test_a_day_waits_for_every_shift_to_be_closed_out(fleet: Fleet, db: Session) -> None:
    vehicle = fleet.vehicle()
    fleet.closeout(make_driver(db), vehicle, WEEK, "900")
    make_completed_shift(db, make_driver(db), vehicle, day=WEEK)
    path = f"/profit/day-logs/{fleet.log(vehicle, WEEK)['id']}/approve"
    assert fleet.refused(path) == "shift_not_closed_out"


# --- Correcting mistakes: in review, after approval, after a close ---------------


def test_reviewer_adds_what_the_driver_forgot(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.closeout(driver, vehicle, WEEK, "900")
    held = driver_ledger.balance(db, driver.id)
    out = fleet.edit(
        vehicle,
        WEEK,
        lines=[
            {
                "record": "fuel",
                "amount": "150",
                "cash_by": "DRIVER",
                "fuel_type_id": fuel_type_id(db, "CNG"),
                "quantity": "12",
            },
            {"record": "expense", "cash_by": "DRIVER", **fleet.item("TOLL", "50")},
            {
                "record": "expense",
                "cash_by": "COMPANY",
                **fleet.item("TIRES", "400", scope="OWNER_MAINTENANCE", notes="إطار خلفي"),
            },
            {"record": "revenue", "amount": "100", "cash_by": "DRIVER"},
        ],
    )
    assert out["status"] == "APPROVED"
    assert money(out["gross_revenue"]) == D("1000.00")
    assert money(out["shared_expenses"]) == D("200.00")
    assert money(out["owner_maintenance"]) == D("400.00")
    assert {r["driver"]["id"] for r in out["records"]} == {str(driver.id)}
    assert {r["status"] for r in out["records"]} == {"APPROVED"}
    # He received 100 more and is owed the 200 he paid; the tyre was the company's.
    assert driver_ledger.balance(db, driver.id) == held - D("100.00") + D("200.00")
    fleet.agree_on_cash(driver)
    added = db.scalars(select(AuditLog).where(AuditLog.reason == "تصحيح اليوم")).all()
    assert [a.action for a in added].count("expense.created") == 2
    assert {a.actor_user_id for a in added} == {fleet.admin.id}


def test_added_lines_must_be_complete(fleet: Fleet, db: Session) -> None:
    vehicle = fleet.vehicle()
    fleet.closeout(make_driver(db), vehicle, WEEK, "900")
    path = f"/profit/day-logs/{fleet.log(vehicle, WEEK)['id']}/edit-approve"

    def refused(**line: Any) -> str:
        line = {"cash_by": "COMPANY", "amount": "10", **line}
        return fleet.refused(path, {"reason": "تصحيح", "lines": [line]})

    assert refused(record="expense") == "validation_error"
    assert refused(record="fuel", fuel_type_id=fuel_type_id(db, "CNG")) == "validation_error"
    assert refused(record="revenue", amount="0") == "validation_error"
    # With two drivers that day the line must say whose it is.
    fleet.closeout(make_driver(db), vehicle, WEEK, "300")
    assert refused(record="revenue") == "driver_required"
    assert len(fleet.detail(vehicle, WEEK)["records"]) == 2


def test_changes_can_be_saved_for_a_second_reviewer(fleet: Fleet, db: Session) -> None:
    vehicle = fleet.vehicle()
    fleet.closeout(make_driver(db), vehicle, WEEK, "900")
    line = {"record": "expense", "cash_by": "COMPANY", **fleet.item("TOLL", "60")}
    out = fleet.edit(vehicle, WEEK, lines=[line], approve=False)
    assert out["status"] == "PENDING_REVIEW"
    assert money(out["operating_remainder"]) == D("840.00")
    assert {r["status"] for r in out["records"]} == {"SUBMITTED"}
    assert fleet.approve(vehicle, WEEK)["status"] == "APPROVED"


def test_reopened_day_is_corrected_in_place_of_the_approved_records(
    fleet: Fleet, db: Session
) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.closeout(
        driver,
        vehicle,
        WEEK,
        "900",
        gas="150",
        toll="50",
        items=[fleet.item("TIRE_REPAIR", "80"), fleet.item("WASHING", "30")],
    )
    sent = fleet.detail(vehicle, WEEK)["records"]
    tyre = next(r["record_id"] for r in sent if money(r["amount"]) == D("80.00"))
    photo = fleet.client.post(
        f"{API}/attachments",
        headers=fleet.h,
        data={"owner_type": "expense", "owner_id": tyre},
        files={"file": ("r.png", b"\x89PNG\r\n\x1a\n" + b"t" * 50, "image/png")},
    )
    assert photo.status_code == 201, photo.text
    fleet.approve(vehicle, WEEK)
    log = fleet.log(vehicle, WEEK)
    fleet.post(f"/profit/day-logs/{log['id']}/reopen", {"reason": "خطأ في الأرقام"})
    before = fleet.detail(vehicle, WEEK)
    assert {r["status"] for r in before["records"]} == {"APPROVED"}
    ids = {(r["record"], money(r["amount"])): r["record_id"] for r in before["records"]}
    wash = ids[("expense", D("30.00"))]

    out = fleet.edit(
        vehicle,
        WEEK,
        edits=[
            {"record": "revenue", "record_id": ids[("revenue", D("900.00"))], "amount": "1000"},
            {"record": "fuel", "record_id": ids[("fuel", D("150.00"))], "amount": "160"},
            {"record": "expense", "record_id": tyre, "amount": "90", "scope": "OWNER_MAINTENANCE"},
            {"record": "expense", "record_id": wash, "reject": True},
            # Sent as it is, like every untouched row of the form: nothing happens to it.
            {"record": "expense", "record_id": ids[("expense", D("50.00"))], "amount": "50"},
        ],
    )
    assert out["status"] == "APPROVED"
    assert money(out["gross_revenue"]) == D("1000.00")
    assert money(out["shared_expenses"]) == D("210.00")
    assert money(out["owner_maintenance"]) == D("90.00")
    assert len(out["records"]) == 4
    assert ids[("expense", D("50.00"))] in {r["record_id"] for r in out["records"]}

    old = db.get(Expense, uuid.UUID(tyre), populate_existing=True)
    new = db.scalar(select(Expense).where(Expense.corrects_id == uuid.UUID(tyre)))
    assert old is not None and new is not None
    assert (old.status, old.amount) == (RecordStatus.VOIDED, D("80.00"))
    assert (new.status, new.amount) == (RecordStatus.APPROVED, D("90.00"))
    row = db.scalar(
        select(AuditLog).where(
            AuditLog.entity_id == str(new.id), AuditLog.action == "expense.corrected"
        )
    )
    assert row is not None and row.changes is not None and row.reason == "تصحيح اليوم"
    assert row.changes["amount"] == {"old": "80.00", "new": "90.00"}
    assert row.changes["scope"] == {"old": "SHARED_OPERATING", "new": "OWNER_MAINTENANCE"}
    # The receipt sent with the first version is still in front of the reviewer.
    shown = next(r for r in out["records"] if r["record_id"] == str(new.id))
    assert len(shown["attachment_ids"]) == 1

    # Collected 1000, paid 160 + 90 + 50 himself: 700 to hand over, on both sides.
    assert driver_ledger.balance(db, driver.id) == D("-700.00")
    fleet.agree_on_cash(driver)
    # Once more, and down to nothing.
    fleet.post(f"/profit/day-logs/{log['id']}/reopen", {"reason": "مرة أخرى"})
    revenue = next(r for r in out["records"] if r["record"] == "revenue")["record_id"]
    zero = fleet.edit(
        vehicle, WEEK, edits=[{"record": "revenue", "record_id": revenue, "amount": "0"}]
    )
    assert money(zero["operating_remainder"]) == D("-210.00")
    assert driver_ledger.balance(db, driver.id) == D("300.00")
    fleet.agree_on_cash(driver)


def test_reopened_day_can_go_back_to_the_driver(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.worked(driver, vehicle, WEEK, "900", gas="100", items=[fleet.item("WASHING", "30")])
    log = fleet.log(vehicle, WEEK)
    fleet.post(f"/profit/day-logs/{log['id']}/reopen", {"reason": "مراجعة"})
    fleet.edit(
        vehicle,
        WEEK,
        approve=False,
        lines=[{"record": "expense", "cash_by": "DRIVER", **fleet.item("TOLL", "20")}],
        edits=[
            {
                "record": "revenue",
                "record_id": next(
                    r["record_id"]
                    for r in fleet.detail(vehicle, WEEK)["records"]
                    if r["record"] == "revenue"
                ),
                "amount": "950",
            }
        ],
    )
    fleet.post(f"/profit/day-logs/{log['id']}/return", {"reason": "أعد الإرسال"})
    assert fleet.detail(vehicle, WEEK)["records"] == []
    assert driver_ledger.balance(db, driver.id) == D("0")
    fleet.agree_on_cash(driver)


def test_closed_periods_are_undone_fixed_and_closed_again(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle(start=MONTH)
    unit = {"vehicle_id": str(vehicle.id)}
    fleet.owners(unit, "60", "40")
    day = MONTH + timedelta(days=10)
    fleet.worked(driver, vehicle, day, "900")
    base = driver_ledger.balance(db, driver.id)
    log = fleet.log(vehicle, day)
    path = f"/profit/day-logs/{log['id']}"
    week = fleet.close_week(driver, week_start(day))
    month = fleet.close_month(unit)
    line = month["distributions"][0]
    amount = line["distributable_amount"]
    fleet.post(
        f"/profit/distributions/{line['id']}/allocate",
        {"paid_out_amount": "0", "reinvested_amount": amount},
    )

    # Each layer says what stands in the way, from the outside in.
    assert fleet.refused(f"{path}/reopen", {"reason": "خطأ"}) == "month_closed"
    void_month = f"/profit/months/{month['close_id']}/void"
    assert fleet.refused(void_month, {"reason": "خطأ"}) == "allocated"
    fleet.post(
        f"/profit/distributions/{line['id']}/allocate",
        {"paid_out_amount": None, "reinvested_amount": None},
    )
    fleet.post(void_month, {"reason": "خطأ"})
    assert fleet.refused(f"{path}/reopen", {"reason": "خطأ"}) == "week_closed"
    fleet.post(f"/profit/weeks/{week['close_id']}/void", {"reason": "خطأ"})

    # Nothing of either close is left in any live figure.
    assert fleet.ledger(driver) == []
    assert driver_ledger.balance(db, driver.id) == base
    summary = fleet.get(f"/profit/reinvestment?month={MONTH}")
    assert money(summary["total_reinvested"]) == 0
    assert money(summary["month_distributable"]) == 0
    invested = fleet.get(f"/shareholders/{line['shareholder']['id']}/reinvestments")
    assert sum(money(e["amount"]) for e in invested) == 0
    live = db.scalars(
        select(MonthlyCloseVehicle).where(
            MonthlyCloseVehicle.vehicle_id == vehicle.id, MonthlyCloseVehicle.is_live
        )
    ).all()
    assert live == []

    fleet.post(f"{path}/reopen", {"reason": "خطأ في الإيراد"})
    revenue = fleet.detail(vehicle, day)["records"][0]["record_id"]
    fleet.edit(vehicle, day, edits=[{"record": "revenue", "record_id": revenue, "amount": "1200"}])

    again = fleet.close_week(driver, week_start(day))
    assert money(again["net_amount"]) == D("400.00")
    assert [e.amount for e in fleet.ledger(driver)] == [D("400.00")]
    closed = fleet.close_month(unit)
    assert money(closed["company_gross_share"]) == D("800.00")
    assert money(closed["distributable_profit"]) == D("720.00")
    assert [money(d["distributable_amount"]) for d in closed["distributions"]] == [
        D("432.00"),
        D("288.00"),
    ]
    assert all(d["allocated_at"] is None for d in closed["distributions"])
    # The voided closes stay readable, as history.
    assert money(fleet.get(f"/profit/months/{month['close_id']}")["company_gross_share"]) == D(
        "600.00"
    )


def test_a_paid_week_can_be_voided_and_only_the_difference_is_due(
    fleet: Fleet, db: Session
) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    day = WEEK - timedelta(days=7)
    fleet.worked(driver, vehicle, day, "900")
    fleet.post("/cash/collections", {"driver_id": str(driver.id), "amount": "900"}, 201)
    week = fleet.close_week(driver, day)
    pay = {"paid_on": local_today().isoformat(), "method": "CASH"}
    fleet.post(f"/profit/weeks/{week['close_id']}/pay", {**pay, "amount": "300"})
    fleet.post(f"/profit/weeks/{week['close_id']}/void", {"reason": "إيراد ناقص"})
    # The money was really paid, so it stays: he now owes it.
    assert driver_ledger.balance(db, driver.id) == D("-300.00")
    log = fleet.log(vehicle, day)
    fleet.post(f"/profit/day-logs/{log['id']}/reopen", {"reason": "إيراد ناقص"})
    line = {"record": "revenue", "amount": "300", "cash_by": "COMPANY"}
    fleet.edit(vehicle, day, lines=[line])
    again = fleet.close_week(driver, day)
    assert money(again["net_amount"]) == D("400.00")
    assert driver_ledger.balance(db, driver.id) == D("100.00")
    path = f"/profit/weeks/{again['close_id']}/pay"
    assert fleet.refused(path, {**pay, "amount": "100.01"}) == "payment_exceeds_due"
    fleet.post(path, {**pay, "amount": "100"})
    assert driver_ledger.balance(db, driver.id) == D("0.00")


def test_office_enters_a_day_with_no_shift_at_all(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    opened = fleet.post(
        "/profit/day-logs",
        {"vehicle_id": str(vehicle.id), "service_date": WEEK.isoformat()},
        201,
    )
    assert opened["records"] == []
    res = fleet.client.post(
        f"{API}/profit/day-logs",
        headers=fleet.h,
        json={"vehicle_id": str(vehicle.id), "service_date": WEEK.isoformat()},
    )
    assert res.status_code == 409
    assert res.json()["error"]["details"]["log_id"] == opened["id"]
    who = {"driver_id": str(driver.id)}
    fleet.edit(
        vehicle,
        WEEK,
        lines=[
            {"record": "revenue", "amount": "600", "cash_by": "DRIVER", **who},
            {"record": "expense", "cash_by": "DRIVER", **fleet.item("TOLL", "60"), **who},
        ],
    )
    week = fleet.close_week(driver)
    assert money(week["driver_share"]) == D("180.00")
    # Without a close-out the toll is owed to him separately, as for any office entry.
    assert cash.outstanding(db, driver.id) == D("600.00")
    assert driver_ledger.balance(db, driver.id) == D("-540.00") + D("180.00")


def test_office_closes_out_a_forgotten_shift(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    shift = make_completed_shift(db, driver, vehicle, day=WEEK)
    week = next(
        w
        for w in fleet.get(f"/profit/weeks?period_start={WEEK}")
        if w["driver"]["id"] == str(driver.id)
    )
    missing = next(i for i in week["issues"] if i["code"] == "SHIFT_NOT_CLOSED_OUT")
    assert missing["shift_id"] == str(shift.id)
    fleet.post(
        f"/cash/shifts/{shift.id}/closeout",
        {"end_odometer_km": 1_100, "collection_amount": "0", "toll_amount": "0"},
        201,
    )
    detail = fleet.detail(vehicle, WEEK)
    assert detail["waiting_shifts"] == []
    # Nothing was collected, so there is no income record to edit: it is added.
    fleet.edit(vehicle, WEEK, lines=[{"record": "revenue", "amount": "300", "cash_by": "DRIVER"}])
    assert money(fleet.close_week(driver)["driver_share"]) == D("100.00")
    fleet.agree_on_cash(driver, D("300.00"))


def test_two_shifts_returned_twice_never_collide(
    client: TestClient, fleet: Fleet, db: Session
) -> None:
    vehicle = fleet.vehicle()
    drivers = [make_driver_account(client, db) for _ in range(2)]
    shifts = [
        make_completed_shift(db, account[0], vehicle, day=local_today()) for account in drivers
    ]
    for attempt in range(3):
        for (_, _, h, *_), shift in zip(drivers, shifts, strict=True):
            sent = client.post(
                f"{DA}/shifts/{shift.id}/closeout",
                headers={**h, "Idempotency-Key": uuid.uuid4().hex},
                json={
                    "end_odometer_km": 1_100,
                    "collection_amount": str(500 + attempt),
                    "gas_quantity": "5",
                    "gas_amount": "50",
                    "toll_amount": "10",
                    "items": [fleet.item("WASHING", "20")],
                    "client_entry_id": uuid.uuid4().hex,
                },
            )
            assert sent.status_code == 201, sent.text
        log = fleet.log(vehicle, local_today())
        assert log["status"] == "PENDING_REVIEW"
        assert money(log["gross_revenue"]) == D(2 * (500 + attempt))
        assert money(log["shared_expenses"]) == D("160.00")
        if attempt < 2:
            fleet.post(f"/profit/day-logs/{log['id']}/return", {"reason": f"مرة {attempt}"})
            for _, _, h, *_ in drivers:
                returned = client.get(f"{DA}/account", headers=h).json()["returned"]
                assert [r["reason"] for r in returned] == [f"مرة {attempt}"]
    assert fleet.approve(vehicle, local_today())["status"] == "APPROVED"
    for account in drivers:
        fleet.agree_on_cash(account[0])


def test_the_reviewer_names_the_driver_of_an_office_record(fleet: Fleet, db: Session) -> None:
    first, second, vehicle = make_driver(db), make_driver(db), fleet.vehicle()
    fleet.closeout(first, vehicle, WEEK, "900")
    fleet.closeout(second, vehicle, WEEK, "600")
    toll = fleet.expense(vehicle, WEEK, "TOLL", "30")
    log = fleet.log(vehicle, WEEK)
    assert fleet.refused(f"/profit/day-logs/{log['id']}/approve") == "driver_required"
    edit = {"record": "expense", "record_id": toll["id"], "driver_id": str(second.id)}
    out = fleet.edit(vehicle, WEEK, edits=[edit])
    remainders = {d["driver"]["id"]: money(d["operating_remainder"]) for d in out["by_driver"]}
    assert remainders == {str(first.id): D("900.00"), str(second.id): D("570.00")}


def test_a_period_with_nothing_in_it_is_empty_not_an_error(fleet: Fleet, db: Session) -> None:
    vehicle = fleet.vehicle(start=MONTH)
    unit = {"vehicle_id": str(vehicle.id)}
    preview = next(
        m for m in fleet.get(f"/profit/months?month={MONTH}") if m["vehicle_id"] == str(vehicle.id)
    )
    assert "NO_OWNERS" in {i["code"] for i in preview["issues"]}
    fleet.owners(unit, "33.33", "33.33", "33.34")
    closed = fleet.close_month(unit)
    assert money(closed["distributable_profit"]) == 0
    assert [money(d["distributable_amount"]) for d in closed["distributions"]] == [0, 0, 0]
    far = date(2020, 1, 4)
    assert fleet.get(f"/profit/weeks?period_start={far}") == []
    assert fleet.get("/profit/months?month=2020-01-01") == []
    driver = make_driver(db)
    body = {"driver_id": str(driver.id), "period_start": WEEK.isoformat()}
    assert fleet.refused("/profit/weeks/close", body) == "no_data"


# --- Revenue source --------------------


def test_driver_entered_ride_hailing_needs_no_statement(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.worked(driver, vehicle, WEEK, "900", operation="RIDE_HAILING")
    assert money(fleet.close_week(driver)["driver_share"]) == D("300.00")


def test_statement_vehicle_waits_for_its_statement(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle(revenue_source="PLATFORM_STATEMENT")
    fleet.worked(driver, vehicle, WEEK, "900", operation="RIDE_HAILING")
    week = next(w for w in fleet.get(f"/profit/weeks?period_start={WEEK}") if w["close_id"] is None)
    assert not week["can_close"]
    assert "MISSING_STATEMENT" in {i["code"] for i in week["issues"]}
    body = {"driver_id": str(driver.id), "period_start": WEEK.isoformat()}
    assert fleet.refused("/profit/weeks/close", body) == "period_not_ready"


# --- Closing rules --------------------


def test_a_week_with_an_unreviewed_day_cannot_close(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.closeout(driver, vehicle, WEEK, "900")
    body = {"driver_id": str(driver.id), "period_start": WEEK.isoformat()}
    assert fleet.refused("/profit/weeks/close", body) == "period_not_ready"
    running = {**body, "period_start": (WEEK + timedelta(days=7)).isoformat()}
    assert fleet.refused("/profit/weeks/close", running) == "period_not_over"
    midweek = {**body, "period_start": (WEEK + timedelta(days=1)).isoformat()}
    assert fleet.refused("/profit/weeks/close", midweek) == "not_week_start"


def test_a_driver_on_a_salary_plan_is_not_paid_twice(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    make_plan(
        db,
        driver,
        CompensationMethod.DAILY_WAGE,
        effective_from=EARLIER,
        daily_wage_amount=D("200"),
    )
    fleet.worked(driver, vehicle, WEEK, "900")
    week = fleet.get(f"/profit/weeks?period_start={WEEK}")[0]
    assert "OTHER_COMPENSATION" in {i["code"] for i in week["issues"]}


def test_payment_is_capped_by_the_whole_ledger(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.worked(driver, vehicle, WEEK, "900")
    week = fleet.close_week(driver)
    path = f"/profit/weeks/{week['close_id']}/pay"
    pay = {"amount": "300", "paid_on": local_today().isoformat(), "method": "CASH"}
    # He still holds the 900 he collected.
    assert fleet.refused(path, pay) == "payment_exceeds_due"
    fleet.post("/cash/collections", {"driver_id": str(driver.id), "amount": "900"}, 201)
    paid = fleet.post(path, pay)
    assert money(paid["paid_amount"]) == D("300.00")
    assert money(paid["ledger_balance"]) == 0
    assert fleet.refused(path, {**pay, "amount": "1"}) == "payment_exceeds_due"


def test_voiding_a_close_needs_a_recent_password(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.worked(driver, vehicle, WEEK, "900")
    week = fleet.close_week(driver)
    for session in db.scalars(select(AuthSession)).all():
        session.created_at = utcnow() - timedelta(hours=5)
        session.reauthenticated_at = None
    db.commit()
    path = f"/profit/weeks/{week['close_id']}/void"
    assert fleet.refused(path, {"reason": "سبب"}) == "reauth_required"


def test_each_owner_list_applies_to_its_own_months(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    old = fleet.owners(unit, "100", start=EARLIER)
    new = fleet.owners(unit, "70", "30", start=MONTH)
    fleet.worked(driver, vehicle, EARLIER + timedelta(days=2), "900")
    fleet.worked(driver, vehicle, MONTH + timedelta(days=2), "900")
    first, second = fleet.close_month(unit, EARLIER), fleet.close_month(unit)
    assert [d["shareholder"]["id"] for d in first["distributions"]] == old
    assert [d["shareholder"]["id"] for d in second["distributions"]] == new


# --- Paid out and reinvested --------------------


def test_allocation_splits_and_feeds_the_invested_total(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    holder, _ = fleet.owners(unit, "50", "50")
    fleet.worked(driver, vehicle, MONTH + timedelta(days=2), "3000")
    month = fleet.close_month(unit)  # company 2000, fee 200, 900 each
    line = next(d for d in month["distributions"] if d["shareholder"]["id"] == holder)
    path = f"/profit/distributions/{line['id']}/allocate"
    wrong = {"paid_out_amount": "500", "reinvested_amount": "399.99"}
    assert fleet.refused(path, wrong) == "allocation_total"
    fleet.post(path, {"paid_out_amount": "0", "reinvested_amount": "900"})
    fleet.post(path, {"paid_out_amount": "600", "reinvested_amount": "300"})

    summary = fleet.get(f"/profit/reinvestment?month={MONTH}")
    row = next(r for r in summary["shareholders"] if r["shareholder"]["id"] == holder)
    assert money(row["month_reinvested"]) == D("300.00")
    assert money(row["total_paid_out"]) == D("600.00")
    assert money(row["total_reinvested"]) == D("300.00")
    assert money(summary["month_unallocated"]) == D("900.00")
    ledger = fleet.get(f"/shareholders/{holder}/reinvestments")
    assert [money(e["amount"]) for e in ledger] == [D("900.00"), D("-600.00")]
    assert money(ledger[-1]["balance"]) == D("300.00")

    void = f"/profit/months/{month['close_id']}/void"
    assert fleet.refused(void, {"reason": "تعديل"}) == "allocated"
    fleet.post(path, {"paid_out_amount": None, "reinvested_amount": None})
    fleet.post(void, {"reason": "تعديل"})
    assert money(fleet.get(f"/profit/reinvestment?month={MONTH}")["total_reinvested"]) == 0


def test_the_reinvestment_ledger_is_append_only(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    fleet.owners(unit, "100")
    fleet.worked(driver, vehicle, MONTH + timedelta(days=2), "300")
    line = fleet.close_month(unit)["distributions"][0]
    fleet.post(
        f"/profit/distributions/{line['id']}/allocate",
        {"paid_out_amount": "0", "reinvested_amount": line["distributable_amount"]},
    )
    for sql in (
        "UPDATE shareholder_reinvestment_entries SET amount = 1",
        "DELETE FROM shareholder_reinvestment_entries",
    ):
        with pytest.raises((DBAPIError, IntegrityError)), db.begin_nested():
            db.execute(text(sql))


# --- Permissions --------------------


def test_roles(client: TestClient, fleet: Fleet, db: Session) -> None:
    _, accountant = login_as(client, db, UserRole.ACCOUNTANT)
    _, operations = login_as(client, db, UserRole.OPERATIONS)
    assert client.get(f"{API}/profit/months", headers=accountant).status_code == 200
    created = client.post(f"{API}/shareholders", headers=accountant, json={"full_name": "س"})
    assert created.status_code == 403
    for path in ("months", "weeks", "day-logs", "reinvestment"):
        assert client.get(f"{API}/profit/{path}", headers=operations).status_code == 403


# --- Reports --------------------


def test_reports_agree_with_the_closes(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    unit = {"vehicle_id": str(vehicle.id)}
    holder = fleet.owners(unit, "100")[0]
    day = MONTH + timedelta(days=9)
    fleet.worked(driver, vehicle, day, "1200", gas="300")
    fleet.expense(vehicle, day, "MAJOR_REPAIR", "100")
    last = THIS_MONTH - timedelta(days=1)
    span = f"date_from={MONTH}&date_to={last}&vehicle_id={vehicle.id}"

    before = fleet.get(f"/reports/vehicle_profit_statement?{span}")["rows"][0]
    assert before["state"] == "جاهز للإقفال"
    month = fleet.close_month(unit)
    after = fleet.get(f"/reports/vehicle_profit_statement?{span}")["rows"][0]
    assert {**before, "state": "مقفل"} == after
    assert money(after["distributable"]) == money(month["distributable_profit"]) == D("450.00")

    partial = f"date_from={day}&date_to={day}&vehicle_id={vehicle.id}"
    row = fleet.get(f"/reports/vehicle_profit_statement?{partial}")["rows"][0]
    assert row["state"] == "استرشادي" and money(row["net"]) == D("500.00")

    settlement = fleet.get(f"/reports/driver_profit_settlement?{span}&driver_id={driver.id}")
    assert money(settlement["totals"]["operating_remainder"]) == D("900.00")
    assert money(settlement["summaries"][0]["rows"][0]["share"]) == D("300.00")

    kpis = fleet.get(f"/reports/fleet_kpis?{span}")
    row = kpis["rows"][0]
    assert (row["worked"], row["off"], row["fuel_ratio"]) == (1, 0, "25.00%")
    assert money(row["average"]) == D("1200.00")
    assert money(kpis["summaries"][1]["totals"]["amount"]) == D("100.00")

    line = month["distributions"][0]["id"]
    fleet.post(
        f"/profit/distributions/{line}/allocate",
        {"paid_out_amount": "50", "reinvested_amount": "400"},
    )
    statement = fleet.get(f"/reports/shareholder_statement?{span}&shareholder_id={holder}")
    assert money(statement["rows"][0]["reinvested"]) == D("400.00")
    assert money(statement["summaries"][0]["rows"][0]["invested_ever"]) == D("400.00")


def test_excel_export_keeps_numbers_and_every_table(fleet: Fleet, db: Session) -> None:
    driver, vehicle = make_driver(db), fleet.vehicle()
    fleet.worked(driver, vehicle, WEEK, "900")
    res = fleet.client.get(
        f"{API}/reports/driver_profit_settlement/xlsx"
        f"?date_from={WEEK}&date_to={WEEK + timedelta(days=6)}&driver_id={driver.id}",
        headers=fleet.h,
    )
    assert res.status_code == 200, res.text
    book = load_workbook(io.BytesIO(res.content))
    assert len(book.sheetnames) == 3
    sheet = book.worksheets[0]
    assert sheet["E2"].value == 900 and sheet["E2"].number_format == "#,##0.00"
    assert sheet.sheet_view.rightToLeft
