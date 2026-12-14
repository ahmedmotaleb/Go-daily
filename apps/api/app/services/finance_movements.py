"""One list of every money movement: revenue, fuel, expenses, driver cash.

Read-only view over the existing records (nothing is copied or derived), so
each row still has one owner record with its own review workflow. A reader
sees only the kinds their role may read; the others are left out of the rows
and of the totals. Totals count APPROVED records only (cash collections have
no review step: every collection that is not voided counts).

Cash collections are driver custody coming back to the company, not revenue:
they are a separate kind with their own total and are never added to revenue
(RevenueEntry stays the single revenue source).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import Date, Numeric, String, case, cast, func, literal, null, select, union_all
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.permissions import Permission, has_permission
from app.core.time import local_day_bounds_utc
from app.models.cash import CashCollection, ShiftCloseout
from app.models.driver import Driver
from app.models.finance import (
    Expense,
    ExpenseCategory,
    ExpenseGroup,
    FuelTransaction,
    FuelType,
    RecordStatus,
    RevenueEntry,
)
from app.models.fleet import Vehicle
from app.models.user import User
from app.schemas.common import PageParams

ZERO = Decimal("0.00")


class MovementKind(StrEnum):
    REVENUE = "revenue"
    FUEL = "fuel"
    EXPENSE = "expense"
    CASH_COLLECTION = "cash_collection"


# Money in or out of the company. A cash collection is money in hand, not revenue.
DIRECTION = {
    MovementKind.REVENUE: "in",
    MovementKind.CASH_COLLECTION: "in",
    MovementKind.FUEL: "out",
    MovementKind.EXPENSE: "out",
}

READ_PERMISSION = {
    MovementKind.REVENUE: Permission.REVENUE_READ,
    MovementKind.FUEL: Permission.FUEL_READ,
    MovementKind.EXPENSE: Permission.EXPENSES_READ,
    MovementKind.CASH_COLLECTION: Permission.CASH_READ,
}

# Cash collections are recorded by the manager who received the money: no review.
RECORDED = "RECORDED"
COUNTED_STATUSES = (RecordStatus.APPROVED.value, RECORDED)
STATUSES = frozenset({*(s.value for s in RecordStatus), RECORDED})


@dataclass(frozen=True)
class MovementFilters:
    kinds: frozenset[MovementKind] = frozenset(MovementKind)
    vehicle_id: uuid.UUID | None = None
    driver_id: uuid.UUID | None = None
    status: str | None = None
    date_from: date | None = None
    date_to: date | None = None


@dataclass
class MovementResult:
    rows: list[dict[str, Any]]
    total: int
    kinds: list[MovementKind]
    totals: dict[MovementKind, Decimal] = field(default_factory=dict)
    pending: dict[MovementKind, int] = field(default_factory=dict)
    # Approved expenses in the MAINTENANCE group (part of the expense total):
    # the partners' sheet takes maintenance after the driver's share.
    maintenance: Decimal = ZERO

    @property
    def money_in(self) -> Decimal | None:
        """Approved revenue. None when the reader may not see revenue."""
        return self.totals.get(MovementKind.REVENUE)

    @property
    def money_out(self) -> Decimal:
        return self.totals.get(MovementKind.FUEL, ZERO) + self.totals.get(
            MovementKind.EXPENSE, ZERO
        )

    @property
    def balance(self) -> Decimal | None:
        """Revenue minus fuel and expenses; only for a reader who sees all three."""
        if any(
            k not in self.totals
            for k in (MovementKind.REVENUE, MovementKind.FUEL, MovementKind.EXPENSE)
        ):
            return None
        return self.totals[MovementKind.REVENUE] - self.money_out


def readable_kinds(user: User) -> list[MovementKind]:
    return [k for k in MovementKind if has_permission(user.role, READ_PERMISSION[k])]


def _local_day(column: Any) -> Any:
    """Business day (local timezone) of a timestamptz column, in SQL."""
    return cast(func.timezone(get_settings().app_timezone, column), Date)


def _revenue(f: MovementFilters) -> Any:
    stmt = select(
        literal(MovementKind.REVENUE.value).label("kind"),
        RevenueEntry.id.label("id"),
        RevenueEntry.occurred_on.label("day"),
        RevenueEntry.created_at.label("sort_at"),
        RevenueEntry.vehicle_id.label("vehicle_id"),
        RevenueEntry.driver_id.label("driver_id"),
        RevenueEntry.amount.label("amount"),
        cast(RevenueEntry.status, String).label("status"),
        cast(RevenueEntry.kind, String).label("detail"),
        cast(null(), Numeric(14, 3)).label("quantity"),
        cast(null(), String).label("unit"),
        cast(null(), String).label("expense_group"),
        RevenueEntry.created_by_id.label("created_by_id"),
    )
    if f.date_from:
        stmt = stmt.where(RevenueEntry.occurred_on >= f.date_from)
    if f.date_to:
        stmt = stmt.where(RevenueEntry.occurred_on <= f.date_to)
    return _common(stmt, f, RevenueEntry.vehicle_id, RevenueEntry.driver_id)


def _fuel(f: MovementFilters) -> Any:
    stmt = select(
        literal(MovementKind.FUEL.value).label("kind"),
        FuelTransaction.id.label("id"),
        _local_day(FuelTransaction.occurred_at).label("day"),
        FuelTransaction.occurred_at.label("sort_at"),
        FuelTransaction.vehicle_id.label("vehicle_id"),
        FuelTransaction.driver_id.label("driver_id"),
        FuelTransaction.total_amount.label("amount"),
        cast(FuelTransaction.status, String).label("status"),
        FuelType.name_ar.label("detail"),
        FuelTransaction.quantity.label("quantity"),
        cast(FuelTransaction.unit, String).label("unit"),
        cast(null(), String).label("expense_group"),
        FuelTransaction.created_by_id.label("created_by_id"),
    ).join(FuelType, FuelType.id == FuelTransaction.fuel_type_id)
    stmt = _timestamp_range(stmt, FuelTransaction.occurred_at, f)
    return _common(stmt, f, FuelTransaction.vehicle_id, FuelTransaction.driver_id)


def _expense(f: MovementFilters) -> Any:
    stmt = select(
        literal(MovementKind.EXPENSE.value).label("kind"),
        Expense.id.label("id"),
        _local_day(Expense.occurred_at).label("day"),
        Expense.occurred_at.label("sort_at"),
        Expense.vehicle_id.label("vehicle_id"),
        Expense.driver_id.label("driver_id"),
        Expense.amount.label("amount"),
        cast(Expense.status, String).label("status"),
        ExpenseCategory.name_ar.label("detail"),
        cast(null(), Numeric(14, 3)).label("quantity"),
        cast(null(), String).label("unit"),
        cast(ExpenseCategory.pnl_group, String).label("expense_group"),
        Expense.created_by_id.label("created_by_id"),
    ).join(ExpenseCategory, ExpenseCategory.id == Expense.category_id)
    stmt = _timestamp_range(stmt, Expense.occurred_at, f)
    return _common(stmt, f, Expense.vehicle_id, Expense.driver_id)


def _cash(f: MovementFilters) -> Any:
    status = case(
        (CashCollection.voided_at.is_(None), literal(RECORDED)),
        else_=literal(RecordStatus.VOIDED.value),
    )
    # The vehicle comes from the close-out the money was recorded against
    # (none for an older remainder).
    stmt = select(
        literal(MovementKind.CASH_COLLECTION.value).label("kind"),
        CashCollection.id.label("id"),
        _local_day(CashCollection.collected_at).label("day"),
        CashCollection.collected_at.label("sort_at"),
        ShiftCloseout.vehicle_id.label("vehicle_id"),
        CashCollection.driver_id.label("driver_id"),
        CashCollection.amount.label("amount"),
        status.label("status"),
        CashCollection.note.label("detail"),
        cast(null(), Numeric(14, 3)).label("quantity"),
        cast(null(), String).label("unit"),
        cast(null(), String).label("expense_group"),
        CashCollection.collected_by_id.label("created_by_id"),
    ).outerjoin(ShiftCloseout, ShiftCloseout.id == CashCollection.closeout_id)
    stmt = _timestamp_range(stmt, CashCollection.collected_at, f)
    if f.vehicle_id:
        stmt = stmt.where(ShiftCloseout.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(CashCollection.driver_id == f.driver_id)
    return stmt


def _timestamp_range(stmt: Any, column: Any, f: MovementFilters) -> Any:
    if f.date_from:
        stmt = stmt.where(column >= local_day_bounds_utc(f.date_from)[0])
    if f.date_to:
        stmt = stmt.where(column < local_day_bounds_utc(f.date_to)[1])
    return stmt


def _common(stmt: Any, f: MovementFilters, vehicle_col: Any, driver_col: Any) -> Any:
    if f.vehicle_id:
        stmt = stmt.where(vehicle_col == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(driver_col == f.driver_id)
    return stmt


BUILDERS = {
    MovementKind.REVENUE: _revenue,
    MovementKind.FUEL: _fuel,
    MovementKind.EXPENSE: _expense,
    MovementKind.CASH_COLLECTION: _cash,
}


def list_movements(
    db: Session, user: User, params: PageParams, filters: MovementFilters
) -> MovementResult:
    allowed = readable_kinds(user)
    kinds = [k for k in allowed if k in filters.kinds]
    result = MovementResult(rows=[], total=0, kinds=allowed)
    if not kinds:
        return result
    union = union_all(*(BUILDERS[k](filters) for k in kinds)).subquery("movements")

    # Totals and pending counts ignore the status filter: the cards always show
    # what counts (approved / recorded) and what still waits for review.
    for kind, amount, pending in db.execute(
        select(
            union.c.kind,
            func.coalesce(
                func.sum(case((union.c.status.in_(COUNTED_STATUSES), union.c.amount), else_=0)), 0
            ),
            func.count().filter(union.c.status == RecordStatus.SUBMITTED.value),
        ).group_by(union.c.kind)
    ).all():
        result.totals[MovementKind(kind)] = Decimal(amount).quantize(ZERO)
        result.pending[MovementKind(kind)] = int(pending)
    for kind in kinds:
        result.totals.setdefault(kind, ZERO)
        result.pending.setdefault(kind, 0)
    if MovementKind.EXPENSE in kinds:
        result.maintenance = Decimal(
            db.scalar(
                select(func.coalesce(func.sum(union.c.amount), 0)).where(
                    union.c.kind == MovementKind.EXPENSE.value,
                    union.c.status == RecordStatus.APPROVED.value,
                    union.c.expense_group == ExpenseGroup.MAINTENANCE.value,
                )
            )
            or 0
        ).quantize(ZERO)

    page = select(union)
    if filters.status:
        page = page.where(union.c.status == filters.status)
    result.total = db.scalar(select(func.count()).select_from(page.subquery())) or 0
    rows = db.execute(
        page.order_by(union.c.day.desc(), union.c.sort_at.desc(), union.c.id.desc())
        .offset(params.offset)
        .limit(params.page_size)
    ).mappings()
    result.rows = [dict(r) for r in rows]
    _attach_names(db, result.rows)
    return result


def _lookup(db: Session, id_col: Any, name_col: Any, ids: set[Any]) -> dict[Any, str]:
    if not ids:
        return {}
    return dict(db.execute(select(id_col, name_col).where(id_col.in_(ids))).all())


def _attach_names(db: Session, rows: list[dict[str, Any]]) -> None:
    plates = _lookup(
        db, Vehicle.id, Vehicle.plate_number, {r["vehicle_id"] for r in rows if r["vehicle_id"]}
    )
    names = _lookup(
        db, Driver.id, Driver.full_name, {r["driver_id"] for r in rows if r["driver_id"]}
    )
    users = _lookup(
        db, User.id, User.full_name, {r["created_by_id"] for r in rows if r["created_by_id"]}
    )
    for r in rows:
        r["vehicle_plate"] = plates.get(r["vehicle_id"])
        r["driver_name"] = names.get(r["driver_id"])
        r["created_by_name"] = users.get(r.pop("created_by_id"))
        r["direction"] = DIRECTION[MovementKind(r["kind"])]
        sort_at: datetime = r.pop("sort_at")
        # Revenue is dated by day only (its sort key is when it was entered).
        r["occurred_at"] = None if r["kind"] == MovementKind.REVENUE.value else sort_at
