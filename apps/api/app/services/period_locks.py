"""Closed and approved days cannot change (profit sharing).

Every service that creates, edits, approves, rejects or voids a finance
record calls `ensure_open`. It only concerns vehicles with profit terms on
the record's day; any other vehicle passes straight through.

What locks what:
- revenue and shared expenses: an approved day, the driver's closed week, or
  the vehicle's closed month;
- owner maintenance: the vehicle's closed month;
- driver-only charges: the driver's closed week.

Advisory locks make a close wait for writes in progress and the reverse:
writers share, a close is exclusive. The order is always vehicle, then driver.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.errors import ConflictError
from app.core.time import to_local_date, utcnow
from app.models.cash import ShiftCloseout
from app.models.finance import (
    Expense,
    ExpenseScope,
    FuelTransaction,
    RecordSource,
    RevenueEntry,
    RideHailingStatement,
)
from app.models.maintenance import MaintenanceRecord
from app.models.profit import (
    DayLogStatus,
    DayStatus,
    MonthlyCloseVehicle,
    RevenueSource,
    VehicleDayLog,
    VehicleProfitTerms,
    WeeklyDriverClose,
)
from app.models.shift import Shift
from app.models.user import User
from app.services import audit

type Financial = FuelTransaction | Expense | RevenueEntry | RideHailingStatement | MaintenanceRecord

_NAMESPACE = 7318  # any constant not used by another advisory lock


def lock_unit(db: Session, unit_id: uuid.UUID, *, exclusive: bool) -> None:
    """Lock a vehicle or driver for profit figures until the transaction ends."""
    fn = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    db.execute(text(f"SELECT {fn}(:ns, hashtext(:id))"), {"ns": _NAMESPACE, "id": str(unit_id)})


def month_start(day: date) -> date:
    return day.replace(day=1)


def month_closed(db: Session, vehicle_id: uuid.UUID, start: date, end: date | None = None) -> bool:
    return (
        db.scalar(
            select(MonthlyCloseVehicle.id)
            .where(
                MonthlyCloseVehicle.vehicle_id == vehicle_id,
                MonthlyCloseVehicle.is_live,
                MonthlyCloseVehicle.month.between(month_start(start), end or start),
            )
            .limit(1)
        )
        is not None
    )


def week_closed(db: Session, driver_id: uuid.UUID, start: date, end: date | None = None) -> bool:
    return (
        db.scalar(
            select(WeeklyDriverClose.id)
            .where(
                WeeklyDriverClose.driver_id == driver_id,
                WeeklyDriverClose.voided_at.is_(None),
                WeeklyDriverClose.period_start <= (end or start),
                WeeklyDriverClose.period_end >= start,
            )
            .limit(1)
        )
        is not None
    )


def _has_terms(db: Session, vehicle_id: uuid.UUID, start: date, end: date) -> bool:
    return (
        db.scalar(
            select(VehicleProfitTerms.id)
            .where(
                VehicleProfitTerms.vehicle_id == vehicle_id,
                VehicleProfitTerms.effective_from <= end,
                func.coalesce(VehicleProfitTerms.effective_to, end) >= start,
            )
            .limit(1)
        )
        is not None
    )


def _instant_day(db: Session, shift_id: uuid.UUID | None, occurred_at: datetime) -> date:
    started = db.scalar(select(Shift.started_at).where(Shift.id == shift_id)) if shift_id else None
    return to_local_date(started or occurred_at)


def _span(db: Session, r: Financial) -> tuple[date, date, bool]:
    """(first day, last day, spread over a period?)."""
    if isinstance(r, RideHailingStatement):
        return r.period_start, r.period_end, True
    if isinstance(r, RevenueEntry):
        if r.period_start is not None and r.period_end is not None:
            return r.period_start, r.period_end, True
        return r.occurred_on, r.occurred_on, False
    if isinstance(r, MaintenanceRecord):
        day = r.performed_on
        if r.closeout_expense_id is not None:
            linked = db.get(Expense, r.closeout_expense_id)
            if linked is not None:
                day = _instant_day(db, linked.shift_id, linked.occurred_at)
        return day, day, False
    day = _instant_day(db, r.shift_id, r.occurred_at)
    return day, day, False


def record_day(db: Session, record: Financial) -> date:
    return _span(db, record)[0]


def _refuse(message: str, code: str) -> None:
    raise ConflictError(message, code=code)


def ensure_open(db: Session, record: Financial, *, creating: bool = False) -> None:
    """Refuse a change to figures already approved for the day or closed."""
    start, end, spread = _span(db, record)
    if not _has_terms(db, record.vehicle_id, start, end):
        return
    scope = getattr(record, "scope", ExpenseScope.SHARED_OPERATING)
    driver_id: uuid.UUID | None = getattr(record, "driver_id", None)
    lock_unit(db, record.vehicle_id, exclusive=False)
    if driver_id is not None:
        lock_unit(db, driver_id, exclusive=False)
    if scope is not ExpenseScope.DRIVER_ONLY and month_closed(db, record.vehicle_id, start, end):
        _refuse(
            "هذا التاريخ داخل شهر مقفل للمساهمين؛ ألغِ إقفال الشهر أولًا أو سجّل بتاريخ لاحق",
            "month_closed",
        )
    if (
        scope is not ExpenseScope.OWNER_MAINTENANCE
        and driver_id is not None
        and week_closed(db, driver_id, start, end)
    ):
        _refuse(
            "هذا التاريخ داخل أسبوع مقفل للسائق؛ ألغِ إقفال الأسبوع أولًا أو سجّل بتاريخ لاحق",
            "week_closed",
        )
    if scope is not ExpenseScope.SHARED_OPERATING or spread:
        return
    log = db.scalar(
        select(VehicleDayLog)
        .where(VehicleDayLog.vehicle_id == record.vehicle_id, VehicleDayLog.service_date == start)
        .with_for_update(of=VehicleDayLog)
        .execution_options(populate_existing=True)
    )
    if log is None or log.status is not DayLogStatus.APPROVED:
        return
    if creating and getattr(record, "source", None) is RecordSource.DRIVER_APP:
        # A second shift on an approved day: the phone's entry is never lost,
        # the day simply goes back to review.
        back_to_review(db, log, actor=None, reason="سجل جديد من تطبيق السائق")
        return
    _refuse("هذا اليوم معتمد؛ أعد فتح اليوم أولًا ثم عدّل السجل", "day_approved")


def record_closeout(
    db: Session, *, actor: User, vehicle_id: uuid.UUID, day: date, day_off: bool
) -> None:
    """A close-out puts its vehicle-day in the review queue (caller commits).

    Called before the close-out's money is booked: a second shift on an
    approved day sends the day back to review instead of being refused.
    """
    terms = db.scalar(
        select(VehicleProfitTerms).where(
            VehicleProfitTerms.vehicle_id == vehicle_id,
            VehicleProfitTerms.effective_from <= day,
            func.coalesce(VehicleProfitTerms.effective_to, day) >= day,
        )
    )
    if terms is None:
        return
    lock_unit(db, vehicle_id, exclusive=True)
    if month_closed(db, vehicle_id, day):
        _refuse("شهر هذا اليوم مقفل للمساهمين؛ راجع الإدارة", "month_closed")
    status = DayStatus.DAY_OFF if day_off else DayStatus.WORK_SHIFT
    log = db.scalar(
        select(VehicleDayLog).where(
            VehicleDayLog.vehicle_id == vehicle_id, VehicleDayLog.service_date == day
        )
    )
    if log is None:
        db.add(
            VehicleDayLog(
                vehicle_id=vehicle_id,
                service_date=day,
                day_status=status,
                target_amount=terms.daily_target,
            )
        )
        db.flush()
        return
    if log.status is not DayLogStatus.PENDING_REVIEW:
        back_to_review(db, log, actor=actor, reason="تقفيل جديد من السائق")
    log.submitted_at = utcnow()
    other = db.scalar(
        select(ShiftCloseout.id)
        .where(
            ShiftCloseout.vehicle_id == vehicle_id,
            ShiftCloseout.service_date == day,
            ShiftCloseout.voided_at.is_(None),
        )
        .limit(1)
    )
    # With two shifts, one working shift makes it a working day.
    if other is None or not day_off:
        log.day_status = status
    db.flush()  # sessions do not autoflush, and ensure_open re-reads this row


def back_to_review(db: Session, log: VehicleDayLog, *, actor: User | None, reason: str) -> None:
    before = log.status
    log.status = DayLogStatus.PENDING_REVIEW
    log.reviewed_by_id = None
    log.reviewed_at = None
    log.review_note = reason
    audit.record(
        db,
        action="vehicle_day_log.reopened",
        actor=actor,
        entity_type="vehicle_day_log",
        entity_id=log.id,
        changes={"status": {"old": before.value, "new": log.status.value}},
        reason=reason,
    )
    db.flush()


class DriverEnteredDays:
    """Membership test for (vehicle, day) whose income is the driver's close-out."""

    def __init__(self, db: Session, start: date, end: date) -> None:
        self._rows = [
            (vehicle_id, first, last)
            for vehicle_id, first, last in db.execute(
                select(
                    VehicleProfitTerms.vehicle_id,
                    VehicleProfitTerms.effective_from,
                    VehicleProfitTerms.effective_to,
                ).where(
                    VehicleProfitTerms.revenue_source == RevenueSource.DRIVER_ENTERED,
                    VehicleProfitTerms.effective_from <= end,
                    func.coalesce(VehicleProfitTerms.effective_to, end) >= start,
                )
            ).all()
        ]

    def __contains__(self, key: tuple[uuid.UUID, date]) -> bool:
        vehicle_id, day = key
        return any(
            v == vehicle_id and first <= day and (last is None or day <= last)
            for v, first, last in self._rows
        )


def refuse_statement(db: Session, statement: RideHailingStatement) -> None:
    """A platform statement on a driver-entered vehicle would count income twice."""
    clash = db.scalar(
        select(VehicleProfitTerms.id)
        .where(
            VehicleProfitTerms.vehicle_id == statement.vehicle_id,
            VehicleProfitTerms.revenue_source == RevenueSource.DRIVER_ENTERED,
            VehicleProfitTerms.effective_from <= statement.period_end,
            func.coalesce(VehicleProfitTerms.effective_to, statement.period_end)
            >= statement.period_start,
        )
        .limit(1)
    )
    if clash is not None:
        _refuse(
            "إيراد هذه المركبة يُحسب من تقفيل السائق؛ اعتماد الكشف يكرر نفس الإيراد",
            "driver_entered_revenue",
        )
