"""What profit sharing reads: the finance records of a period, one item each.

Rules, in one place:
- a record belongs to the local day its shift started, or its own local day
  when it has no shift;
- only days on which the vehicle has profit terms count;
- day-based revenue and shared expenses count once the record and the
  vehicle's day log are both approved;
- revenue with a service period (contracts, platform statements) is spread
  over its days, net of fees withheld, exact to the piastre;
- an approved maintenance record linked to a close-out expense replaces it;
- a shared expense without a driver belongs to the only driver of that day;
  with no driver or several it is reported, never guessed.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.time import local_day_bounds_utc, to_local_date
from app.models.cash import ShiftCloseout
from app.models.finance import (
    Expense,
    ExpenseCategory,
    ExpenseScope,
    FuelCategory,
    FuelTransaction,
    FuelType,
    PaidBy,
    RecordStatus,
    RevenueEntry,
    RideHailingStatement,
)
from app.models.fleet import Vehicle
from app.models.maintenance import MaintenanceRecord
from app.models.profit import (
    DayLogStatus,
    RevenueSource,
    VehicleDayLog,
    VehicleProfitTerms,
)
from app.models.shift import Shift, ShiftStatus
from app.services import profit_waterfall as wf

ZERO = wf.ZERO
OPEN_STATES = (RecordStatus.SUBMITTED, RecordStatus.APPROVED)


class Kind(StrEnum):
    REVENUE = "REVENUE"
    SHARED = "SHARED"
    OWNER = "OWNER"
    DRIVER = "DRIVER"


SCOPE_KIND = {
    ExpenseScope.SHARED_OPERATING: Kind.SHARED,
    ExpenseScope.OWNER_MAINTENANCE: Kind.OWNER,
    ExpenseScope.DRIVER_ONLY: Kind.DRIVER,
}


@dataclass(frozen=True)
class Item:
    kind: Kind
    vehicle_id: uuid.UUID
    driver_id: uuid.UUID | None
    day: date
    amount: Decimal
    status: RecordStatus
    record: str  # revenue | fuel | expense | maintenance
    record_id: uuid.UUID
    code: str
    label: str
    is_fuel: bool = False
    paid_by: PaidBy | None = None
    notes: str | None = None
    # Part of an amount earned over a period: not tied to that day's review.
    spread: bool = False


@dataclass
class PeriodData:
    start: date
    end: date
    vehicles: dict[uuid.UUID, Vehicle]
    terms: dict[uuid.UUID, list[VehicleProfitTerms]]
    items: list[Item]
    logs: dict[tuple[uuid.UUID, date], VehicleDayLog]
    # Drivers seen on each vehicle-day (shifts, close-outs and records).
    drivers: dict[tuple[uuid.UUID, date], set[uuid.UUID]]
    # Vehicle-days with a shift or a close-out.
    activity: set[tuple[uuid.UUID, date]]
    # Close-out expenses an approved service record stands in for: not counted,
    # but still approved with their day (the driver is owed the money).
    replaced: list[Item] = field(default_factory=list)
    # Close-outs with ride-hailing cash that no approved statement covers.
    uncovered: list[tuple[uuid.UUID, uuid.UUID, date]] = field(default_factory=list)
    # Shifts without a close-out: (vehicle, driver, day, shift).
    waiting: list[tuple[uuid.UUID, uuid.UUID, date, uuid.UUID]] = field(default_factory=list)

    def terms_on(self, vehicle_id: uuid.UUID, day: date) -> VehicleProfitTerms | None:
        for t in self.terms.get(vehicle_id, []):
            if t.effective_from <= day and (t.effective_to is None or day <= t.effective_to):
                return t
        return None

    def counted(self, item: Item) -> bool:
        """Does this item enter the figures?"""
        if item.status is not RecordStatus.APPROVED:
            return False
        if item.spread or item.kind in (Kind.OWNER, Kind.DRIVER):
            return True
        log = self.logs.get((item.vehicle_id, item.day))
        return log is not None and log.status is DayLogStatus.APPROVED


@dataclass(frozen=True)
class Share:
    """One driver on one vehicle under one set of terms."""

    vehicle_id: uuid.UUID
    driver_id: uuid.UUID | None
    terms: VehicleProfitTerms
    split: wf.Split


def ratio(terms: VehicleProfitTerms) -> wf.Ratio:
    return wf.Ratio(terms.driver_numerator, terms.driver_denominator)


def terms_in_force(db: Session, vehicle_id: uuid.UUID, day: date) -> VehicleProfitTerms | None:
    return db.scalar(
        select(VehicleProfitTerms).where(
            VehicleProfitTerms.vehicle_id == vehicle_id,
            VehicleProfitTerms.effective_from <= day,
            func.coalesce(VehicleProfitTerms.effective_to, day) >= day,
        )
    )


def _record_items(
    db: Session, vehicle_ids: list[uuid.UUID], start: date, end: date, replaced: list[Item]
) -> Iterable[Item]:
    lo, hi = local_day_bounds_utc(start)[0], local_day_bounds_utc(end)[1]
    for tx, started, ftype in db.execute(
        select(FuelTransaction, Shift.started_at, FuelType)
        .join(FuelType, FuelType.id == FuelTransaction.fuel_type_id)
        .outerjoin(Shift, Shift.id == FuelTransaction.shift_id)
        .where(
            FuelTransaction.vehicle_id.in_(vehicle_ids),
            FuelTransaction.status.in_(OPEN_STATES),
            func.coalesce(Shift.started_at, FuelTransaction.occurred_at) >= lo,
            func.coalesce(Shift.started_at, FuelTransaction.occurred_at) < hi,
        )
    ).all():
        yield Item(
            Kind.SHARED,
            tx.vehicle_id,
            tx.driver_id,
            to_local_date(started or tx.occurred_at),
            tx.total_amount,
            tx.status,
            "fuel",
            tx.id,
            ftype.code,
            ftype.name_ar,
            is_fuel=ftype.category is FuelCategory.FUEL,
            paid_by=tx.paid_by,
            notes=tx.notes,
        )
    expenses: dict[uuid.UUID, Item] = {}
    for ex, started, category in db.execute(
        select(Expense, Shift.started_at, ExpenseCategory)
        .join(ExpenseCategory, ExpenseCategory.id == Expense.category_id)
        .outerjoin(Shift, Shift.id == Expense.shift_id)
        .where(
            Expense.vehicle_id.in_(vehicle_ids),
            Expense.status.in_(OPEN_STATES),
            func.coalesce(Shift.started_at, Expense.occurred_at) >= lo,
            func.coalesce(Shift.started_at, Expense.occurred_at) < hi,
        )
    ).all():
        expenses[ex.id] = Item(
            SCOPE_KIND[ex.scope],
            ex.vehicle_id,
            ex.driver_id,
            to_local_date(started or ex.occurred_at),
            ex.amount,
            ex.status,
            "expense",
            ex.id,
            category.code,
            category.name_ar,
            paid_by=ex.paid_by,
            notes=ex.notes,
        )
    yield from _maintenance_items(db, vehicle_ids, start, end, expenses, replaced)
    yield from expenses.values()


def _maintenance_items(
    db: Session,
    vehicle_ids: list[uuid.UUID],
    start: date,
    end: date,
    expenses: dict[uuid.UUID, Item],
    replaced: list[Item],
) -> Iterable[Item]:
    """Service records; an approved one takes the place of its linked expense."""
    for r in db.scalars(
        select(MaintenanceRecord).where(
            MaintenanceRecord.vehicle_id.in_(vehicle_ids),
            MaintenanceRecord.status.in_(OPEN_STATES),
            (MaintenanceRecord.performed_on.between(start, end))
            | (MaintenanceRecord.closeout_expense_id.in_(list(expenses))),
        )
    ).all():
        linked = maintenance_expense_day(db, r)
        day, driver_id = linked if linked else (r.performed_on, None)
        if not start <= day <= end:
            continue
        if r.total_cost == 0 and linked is None:
            continue
        if r.closeout_expense_id in expenses and r.status is RecordStatus.APPROVED:
            replaced.append(expenses.pop(r.closeout_expense_id))
        yield Item(
            SCOPE_KIND[r.scope],
            r.vehicle_id,
            driver_id,
            day,
            r.total_cost,
            r.status,
            "maintenance",
            r.id,
            r.type.code,
            r.type.name_ar,
            notes=r.description,
        )


def maintenance_expense_day(
    db: Session, r: MaintenanceRecord
) -> tuple[date, uuid.UUID | None] | None:
    """Day and driver of the live close-out expense a service record covers."""
    if r.closeout_expense_id is None:
        return None
    row = db.execute(
        select(Expense.occurred_at, Expense.driver_id, Shift.started_at)
        .outerjoin(Shift, Shift.id == Expense.shift_id)
        .where(Expense.id == r.closeout_expense_id, Expense.status.in_(OPEN_STATES))
    ).first()
    return (to_local_date(row[2] or row[0]), row[1]) if row else None


def _revenue_items(
    db: Session, vehicle_ids: list[uuid.UUID], start: date, end: date
) -> Iterable[Item]:
    for e in db.scalars(
        select(RevenueEntry).where(
            RevenueEntry.vehicle_id.in_(vehicle_ids),
            RevenueEntry.status.in_(OPEN_STATES),
            func.coalesce(RevenueEntry.period_end, RevenueEntry.occurred_on) >= start,
            func.coalesce(RevenueEntry.period_start, RevenueEntry.occurred_on) <= end,
        )
    ).all():
        net = e.amount - e.fees_withheld
        base = Item(
            Kind.REVENUE,
            e.vehicle_id,
            e.driver_id,
            e.occurred_on,
            net,
            e.status,
            "revenue",
            e.id,
            e.kind.value,
            "إيراد",
            notes=e.notes,
        )
        if e.period_start is None or e.period_end is None:
            yield base
            continue
        days = (e.period_end - e.period_start).days + 1
        for n, part in enumerate(wf.spread_daily(net, days)):
            day = e.period_start + timedelta(days=n)
            if start <= day <= end:
                yield replace(base, day=day, amount=part, spread=True)


def load(
    db: Session, start: date, end: date, vehicle_ids: Iterable[uuid.UUID] | None = None
) -> PeriodData:
    """Everything profit sharing needs for [start, end] (submitted records too)."""
    stmt = select(VehicleProfitTerms).where(
        VehicleProfitTerms.effective_from <= end,
        func.coalesce(VehicleProfitTerms.effective_to, end) >= start,
    )
    if vehicle_ids is not None:
        stmt = stmt.where(VehicleProfitTerms.vehicle_id.in_(list(vehicle_ids)))
    terms: dict[uuid.UUID, list[VehicleProfitTerms]] = defaultdict(list)
    for t in db.scalars(stmt.order_by(VehicleProfitTerms.effective_from)).all():
        terms[t.vehicle_id].append(t)
    ids = list(terms)
    data = PeriodData(
        start=start,
        end=end,
        vehicles={v.id: v for v in db.scalars(select(Vehicle).where(Vehicle.id.in_(ids))).all()},
        terms=dict(terms),
        items=[],
        logs={
            (g.vehicle_id, g.service_date): g
            for g in db.scalars(
                select(VehicleDayLog).where(
                    VehicleDayLog.vehicle_id.in_(ids),
                    VehicleDayLog.service_date.between(start, end),
                )
            ).all()
        },
        drivers=defaultdict(set),
        activity=set(),
    )
    if not ids:
        return data
    replaced: list[Item] = []
    _add_activity(db, data, ids)
    data.replaced = replaced
    items = [
        i
        for i in (
            *_record_items(db, ids, start, end, replaced),
            *_revenue_items(db, ids, start, end),
        )
        if data.terms_on(i.vehicle_id, i.day) is not None
    ]
    for i in items:
        if i.driver_id is not None and i.kind is not Kind.OWNER and not i.spread:
            data.drivers[(i.vehicle_id, i.day)].add(i.driver_id)
    data.items = sorted(
        (_with_driver(data, i) for i in items), key=lambda i: (i.day, i.kind.value, i.label)
    )
    return data


def _with_driver(data: PeriodData, item: Item) -> Item:
    if item.driver_id is not None or item.kind not in (Kind.SHARED, Kind.REVENUE):
        return item
    seen = data.drivers.get((item.vehicle_id, item.day), set())
    return replace(item, driver_id=next(iter(seen))) if len(seen) == 1 else item


def _add_activity(db: Session, data: PeriodData, ids: list[uuid.UUID]) -> None:
    closed_out = select(ShiftCloseout.shift_id).where(ShiftCloseout.voided_at.is_(None))
    for vehicle_id, driver_id, started, shift_id, closed in db.execute(
        select(
            Shift.vehicle_id,
            Shift.driver_id,
            Shift.started_at,
            Shift.id,
            Shift.id.in_(closed_out),
        ).where(
            Shift.vehicle_id.in_(ids),
            Shift.status.in_((ShiftStatus.ACTIVE, ShiftStatus.COMPLETED)),
            Shift.started_at >= local_day_bounds_utc(data.start)[0],
            Shift.started_at < local_day_bounds_utc(data.end)[1],
        )
    ).all():
        assert started is not None  # noqa: S101 - filtered above
        day = to_local_date(started)
        if data.terms_on(vehicle_id, day) is not None:
            data.activity.add((vehicle_id, day))
            data.drivers[(vehicle_id, day)].add(driver_id)
            if not closed:
                data.waiting.append((vehicle_id, driver_id, day, shift_id))
    covered = [
        (s.vehicle_id, s.driver_id, s.period_start, s.period_end)
        for s in db.scalars(
            select(RideHailingStatement).where(
                RideHailingStatement.vehicle_id.in_(ids),
                RideHailingStatement.status == RecordStatus.APPROVED,
                RideHailingStatement.period_start <= data.end,
                RideHailingStatement.period_end >= data.start,
            )
        ).all()
    ]
    for c in db.scalars(
        select(ShiftCloseout).where(
            ShiftCloseout.vehicle_id.in_(ids),
            ShiftCloseout.voided_at.is_(None),
            ShiftCloseout.service_date.between(data.start, data.end),
        )
    ).all():
        terms = data.terms_on(c.vehicle_id, c.service_date)
        if terms is None:
            continue
        data.activity.add((c.vehicle_id, c.service_date))
        data.drivers[(c.vehicle_id, c.service_date)].add(c.driver_id)
        if (
            terms.revenue_source is RevenueSource.PLATFORM_STATEMENT
            and c.ride_hailing_amount
            and not any(
                v == c.vehicle_id and d == c.driver_id and a <= c.service_date <= b
                for v, d, a, b in covered
            )
        ):
            data.uncovered.append((c.vehicle_id, c.driver_id, c.service_date))


def shares(data: PeriodData, driver_id: uuid.UUID | None = None) -> list[Share]:
    """Each driver's split on each vehicle, from the items that count."""
    sums: dict[tuple[uuid.UUID, uuid.UUID | None, uuid.UUID], list[Decimal]] = {}
    terms: dict[uuid.UUID, VehicleProfitTerms] = {}
    for i in data.items:
        if i.kind not in (Kind.REVENUE, Kind.SHARED) or not data.counted(i):
            continue
        if driver_id is not None and i.driver_id != driver_id:
            continue
        t = data.terms_on(i.vehicle_id, i.day)
        assert t is not None  # noqa: S101 - load() keeps only days with terms
        terms[t.id] = t
        pair = sums.setdefault((i.vehicle_id, i.driver_id, t.id), [ZERO, ZERO])
        pair[0 if i.kind is Kind.REVENUE else 1] += i.amount
    return [
        Share(v, d, terms[t], wf.split(gross, shared, ratio(terms[t])))
        for (v, d, t), (gross, shared) in sorted(sums.items(), key=lambda kv: str(kv[0]))
    ]


def total(items: Iterable[Item]) -> Decimal:
    return sum((i.amount for i in items), ZERO)


def issues(data: PeriodData, driver_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """What must be settled before the period can close. Empty means ready."""
    out: list[dict[str, Any]] = []

    def add(
        code: str,
        vehicle_id: uuid.UUID,
        day: date,
        message: str,
        shift_id: uuid.UUID | None = None,
    ) -> None:
        name = data.vehicles[vehicle_id].internal_code
        issue = {
            "code": code,
            "vehicle_id": str(vehicle_id),
            "day": day.isoformat(),
            "message": f"{name} — {day.isoformat()}: {message}",
        }
        if shift_id is not None:
            issue["shift_id"] = str(shift_id)
        if issue not in out:
            out.append(issue)

    def mine(vehicle_id: uuid.UUID, day: date) -> bool:
        return driver_id is None or driver_id in data.drivers.get((vehicle_id, day), set())

    for vehicle_id, driver, day, shift_id in data.waiting:
        if driver_id in (None, driver):
            add("SHIFT_NOT_CLOSED_OUT", vehicle_id, day, "وردية بدون تقفيل", shift_id)
    needs_review = set(data.activity) | {
        (i.vehicle_id, i.day)
        for i in data.items
        if not i.spread and i.kind in (Kind.REVENUE, Kind.SHARED)
    }
    for vehicle_id, day in sorted(needs_review, key=lambda k: (k[1], str(k[0]))):
        log = data.logs.get((vehicle_id, day))
        if mine(vehicle_id, day) and (log is None or log.status is not DayLogStatus.APPROVED):
            add("DAY_NOT_APPROVED", vehicle_id, day, "اليوم لم يُعتمد بعد")
    for i in data.items:
        if driver_id is not None and (
            i.kind is Kind.OWNER
            or (
                i.driver_id != driver_id and not (i.driver_id is None and mine(i.vehicle_id, i.day))
            )
        ):
            continue
        if i.status is RecordStatus.SUBMITTED:
            add("PENDING_RECORD", i.vehicle_id, i.day, f"سجل بانتظار الاعتماد ({i.label})")
        elif i.driver_id is None and i.kind in (Kind.REVENUE, Kind.SHARED):
            add("NO_DRIVER", i.vehicle_id, i.day, f"حدد السائق على السجل ({i.label})")
    for vehicle_id, driver, day in data.uncovered:
        if driver_id in (None, driver):
            add("MISSING_STATEMENT", vehicle_id, day, "نقل ذكي بدون كشف منصة معتمد")
    return out
