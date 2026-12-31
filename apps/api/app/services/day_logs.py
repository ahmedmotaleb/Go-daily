"""Reviewing a vehicle's day: approve, edit and approve, return, reopen.

A day log is the review of everything recorded on one vehicle on one day.
Approving it approves its records together; from then on they are locked
until the day is reopened, which needs any week or month closed over it to be
voided first.

The reviewer corrects the day in one place: a submitted record is edited, an
approved one (after a reopen) is voided and replaced, and a line nobody
recorded is added. Every change keeps who, when, the old and new values and why.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, field_error
from app.core.time import local_day_bounds_utc, local_today, utcnow
from app.models.cash import ShiftCloseout, ShiftCloseoutItem
from app.models.finance import (
    Expense,
    ExpenseScope,
    FuelTransaction,
    PaidBy,
    PaymentMethod,
    ReceivedBy,
    RecordSource,
    RecordStatus,
    RevenueEntry,
    RevenueKind,
)
from app.models.fleet import Vehicle
from app.models.maintenance import MaintenanceRecord
from app.models.profit import DayLogStatus, DayStatus, VehicleDayLog
from app.models.shift import Shift, ShiftStatus
from app.models.user import User
from app.schemas.common import PageParams
from app.schemas.finance import (
    ExpenseCorrection,
    ExpenseCreate,
    FuelCorrection,
    FuelCreate,
    ReceiptIn,
    RevenueCorrection,
    RevenueFields,
)
from app.services import (
    audit,
    cash,
    expenses,
    fuel,
    maintenance,
    period_locks,
    profit_data,
    revenue,
)
from app.services import finance_common as fc
from app.services.common import apply_changes, paginate
from app.services.profit_data import Kind

ENTITY = "vehicle_day_log"
ZERO = Decimal("0.00")
RecordName = Literal["revenue", "fuel", "expense"]
MODELS: dict[str, Any] = {
    "revenue": RevenueEntry,
    "fuel": FuelTransaction,
    "expense": Expense,
    "maintenance": MaintenanceRecord,
}


@dataclass(frozen=True)
class Edit:
    """One field-level change made by the reviewer to a record of the day."""

    record: RecordName
    record_id: uuid.UUID
    amount: Decimal | None = None
    scope: ExpenseScope | None = None
    category_id: uuid.UUID | None = None
    driver_id: uuid.UUID | None = None
    # Leave the line out (an expense or fuel line that should not count).
    reject: bool = False


@dataclass(frozen=True)
class NewLine:
    """An income, fuel or expense line the reviewer adds to the day."""

    record: RecordName
    amount: Decimal
    # Who paid the cost, or who received the income.
    cash_by: PaidBy
    driver_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    scope: ExpenseScope | None = None
    fuel_type_id: uuid.UUID | None = None
    quantity: Decimal | None = None
    notes: str | None = None


def _locked(db: Session, log_id: uuid.UUID) -> VehicleDayLog:
    vehicle_id = db.scalar(select(VehicleDayLog.vehicle_id).where(VehicleDayLog.id == log_id))
    if vehicle_id is None:
        raise NotFoundError("اليوم غير موجود")
    period_locks.lock_unit(db, vehicle_id, exclusive=True)
    return fc.fetch(db, VehicleDayLog, log_id, "اليوم غير موجود", lock=True)


def _ensure_reviewable(log: VehicleDayLog) -> None:
    if log.status is not DayLogStatus.PENDING_REVIEW:
        raise ConflictError("هذا اليوم ليس بانتظار المراجعة", code="invalid_state")


def day_data(db: Session, log: VehicleDayLog) -> profit_data.PeriodData:
    return profit_data.load(db, log.service_date, log.service_date, [log.vehicle_id])


def _record_audit(
    db: Session,
    log: VehicleDayLog,
    actor: User,
    action: str,
    *,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    audit.record(
        db,
        action=f"{ENTITY}.{action}",
        actor=actor,
        entity_type=ENTITY,
        entity_id=log.id,
        reason=reason,
        details={"vehicle_id": log.vehicle_id, "service_date": log.service_date, **(details or {})},
    )


def open_day(
    db: Session,
    *,
    actor: User,
    vehicle_id: uuid.UUID,
    day: date,
    day_status: DayStatus = DayStatus.WORK_SHIFT,
) -> VehicleDayLog:
    """Start the review of a day whose records the office entered itself."""
    if db.get(Vehicle, vehicle_id) is None:
        raise field_error("vehicle_id", "المركبة غير موجودة")
    if day > local_today():
        raise field_error("service_date", "لا يمكن أن يكون التاريخ في المستقبل")
    terms = profit_data.terms_in_force(db, vehicle_id, day)
    if terms is None:
        raise field_error(
            "vehicle_id",
            "لا توجد شروط توزيع أرباح لهذه المركبة في هذا التاريخ",
            code="no_profit_terms",
        )
    period_locks.lock_unit(db, vehicle_id, exclusive=True)
    if period_locks.month_closed(db, vehicle_id, day):
        raise ConflictError("شهر هذا اليوم مقفل", code="month_closed")
    existing = db.scalar(
        select(VehicleDayLog.id).where(
            VehicleDayLog.vehicle_id == vehicle_id, VehicleDayLog.service_date == day
        )
    )
    if existing is not None:
        raise ConflictError(
            "هذا اليوم مسجل بالفعل لهذه المركبة",
            code="duplicate_day",
            details={"log_id": str(existing)},
        )
    log = VehicleDayLog(
        vehicle_id=vehicle_id,
        service_date=day,
        day_status=day_status,
        target_amount=terms.daily_target,
    )
    db.add(log)
    db.flush()
    _record_audit(db, log, actor, "opened")
    db.commit()
    return log


def _ensure_shifts_closed_out(db: Session, log: VehicleDayLog) -> None:
    start, end = local_day_bounds_utc(log.service_date)
    closed = select(ShiftCloseout.shift_id).where(ShiftCloseout.voided_at.is_(None))
    waiting = db.scalar(
        select(Shift.id)
        .where(
            Shift.vehicle_id == log.vehicle_id,
            Shift.status.in_((ShiftStatus.ACTIVE, ShiftStatus.COMPLETED)),
            Shift.started_at >= start,
            Shift.started_at < end,
            Shift.id.not_in(closed),
        )
        .limit(1)
    )
    if waiting is not None:
        raise ConflictError(
            "توجد وردية في هذا اليوم لم تُقفل بعد؛ انتظر السائق أو سجّل التقفيل نيابة عنه",
            code="shift_not_closed_out",
        )


def _approve_records(db: Session, log: VehicleDayLog, actor: User, note: str) -> None:
    data = day_data(db, log)
    for item in (*data.items, *data.replaced):
        if item.spread:
            continue  # reviewed with its own period, not with one of its days
        if item.driver_id is None and item.kind in (Kind.REVENUE, Kind.SHARED):
            raise ConflictError(
                f"حدد السائق على السجل ({item.label}) قبل الاعتماد؛ "
                "في اليوم أكثر من سائق أو لا يوجد سائق",
                code="driver_required",
            )
        if item.status is not RecordStatus.SUBMITTED:
            continue
        record: Any = fc.fetch(
            db, MODELS[item.record], item.record_id, "السجل غير موجود", lock=True
        )
        if isinstance(record, RevenueEntry):
            revenue._approve(db, record, actor, note)
        elif isinstance(record, FuelTransaction):
            fuel._approve(db, record, actor, note)
        elif isinstance(record, Expense):
            expenses._approve(db, record, actor, note)
        else:
            maintenance._approve(db, record, actor, note)
    db.flush()


def _finish(
    db: Session, log: VehicleDayLog, actor: User, *, action: str, reason: str | None
) -> VehicleDayLog:
    _ensure_shifts_closed_out(db, log)
    _approve_records(db, log, actor, "اعتماد اليوم")
    log.status = DayLogStatus.APPROVED
    log.reviewed_by_id = actor.id
    log.reviewed_at = utcnow()
    log.review_note = reason
    _record_audit(db, log, actor, action, reason=reason)
    db.commit()
    db.refresh(log)
    return log


def approve(db: Session, *, actor: User, log_id: uuid.UUID) -> VehicleDayLog:
    log = _locked(db, log_id)
    _ensure_reviewable(log)
    return _finish(db, log, actor, action="approved", reason=None)


def edit_and_approve(
    db: Session,
    *,
    actor: User,
    log_id: uuid.UUID,
    edits: Sequence[Edit],
    reason: str,
    lines: Sequence[NewLine] = (),
    day_status: DayStatus | None = None,
    then_approve: bool = True,
) -> VehicleDayLog:
    """Correct the day's records, add missing ones, then approve it: one transaction.

    With `then_approve` off the day stays in the queue, for a second reviewer
    or for more lines.
    """
    log = _locked(db, log_id)
    _ensure_reviewable(log)
    data = day_data(db, log)
    allowed = {(i.record, i.record_id) for i in data.items if not i.spread}
    for n, edit in enumerate(edits):
        if (edit.record, edit.record_id) not in allowed:
            raise field_error(f"edits.{n}.record_id", "السجل ليس من سجلات هذا اليوم")
        _apply_edit(db, actor, edit, reason)
    drivers = data.drivers.get((log.vehicle_id, log.service_date), set())
    only_driver = next(iter(drivers)) if len(drivers) == 1 else None
    for line in lines:
        _add_line(db, actor, log, line, line.driver_id or only_driver, reason)
    if day_status is not None and day_status is not log.day_status:
        audit.record(
            db,
            action=f"{ENTITY}.updated",
            actor=actor,
            entity_type=ENTITY,
            entity_id=log.id,
            changes={"day_status": {"old": log.day_status.value, "new": day_status.value}},
            reason=reason,
        )
        log.day_status = day_status
    db.flush()
    if then_approve:
        return _finish(db, log, actor, action="edited_and_approved", reason=reason)
    _record_audit(db, log, actor, "edited", reason=reason)
    db.commit()
    db.refresh(log)
    return log


def _apply_edit(db: Session, actor: User, edit: Edit, reason: str) -> None:
    record: Any = fc.fetch(db, MODELS[edit.record], edit.record_id, "السجل غير موجود", lock=True)
    if not isinstance(record, Expense) and (edit.scope is not None or edit.category_id is not None):
        raise field_error("edits", "التصنيف والجهة المتحملة للمصروفات فقط")
    if edit.reject:
        _leave_out(db, actor, record, reason)
        return
    driver_id = _new_driver(record, edit.driver_id)
    amount = _new_amount(record, edit.amount)
    if isinstance(record, RevenueEntry):
        _edit_revenue(db, actor, record, amount, driver_id, reason)
    elif isinstance(record, FuelTransaction):
        _edit_fuel(db, actor, record, amount, driver_id, reason)
    else:
        _edit_expense(db, actor, record, edit, amount, driver_id, reason)


def _leave_out(db: Session, actor: User, record: Any, reason: str) -> None:
    """Take a cost out of the day: rejected, or voided if it was already approved."""
    if isinstance(record, RevenueEntry):
        raise field_error("edits", "لا يُستبعد الإيراد؛ عدّل المبلغ أو أعد اليوم للسائق")
    if record.status is RecordStatus.APPROVED:
        void = expenses._void if isinstance(record, Expense) else fuel._void
        void(db, record, actor, reason)
        return
    fc.reject(record, actor, reason)
    audit.record(
        db,
        action=f"{_entity(record)}.rejected",
        actor=actor,
        entity_type=_entity(record),
        entity_id=record.id,
        reason=reason,
    )


def _entity(record: Any) -> str:
    return {
        RevenueEntry: "revenue_entry",
        FuelTransaction: "fuel_transaction",
        Expense: "expense",
    }[type(record)]


def _new_driver(record: Any, driver_id: uuid.UUID | None) -> uuid.UUID | None:
    if driver_id is None or driver_id == record.driver_id:
        return record.driver_id  # type: ignore[no-any-return]
    if record.shift_id is not None:
        raise field_error("edits", "سائق هذا السجل هو سائق ورديته")
    if isinstance(record, RevenueEntry) and any(
        r.received_by is ReceivedBy.DRIVER for r in revenue.active_receipts(record)
    ):
        raise field_error("edits", "توجد مقبوضات لدى السائق؛ لا يمكن تغيير السائق")
    return driver_id


def _new_amount(record: Any, amount: Decimal | None) -> Decimal:
    before: Decimal = record.total_amount if isinstance(record, FuelTransaction) else record.amount
    if amount is None:
        return before
    if amount <= 0 and not isinstance(record, RevenueEntry):
        raise field_error("edits", "لإلغاء المصروف استبعده بدلًا من كتابة صفر")
    return fc.money(amount)


def _save(
    db: Session, actor: User, record: Any, fields: dict[str, Any], names: Sequence[str], reason: str
) -> None:
    """Edit a submitted record in place, with its audit row."""
    if {"driver_id"} & fields.keys():
        fc.resolve_refs(db, vehicle_id=record.vehicle_id, driver_id=fields["driver_id"])
    changes = apply_changes(record, fields, names)
    fc.ensure_open(record)
    if changes:
        audit.record(
            db,
            action=f"{_entity(record)}.updated",
            actor=actor,
            entity_type=_entity(record),
            entity_id=record.id,
            changes=changes,
            reason=reason,
        )
    db.flush()


def _edit_expense(
    db: Session,
    actor: User,
    record: Expense,
    edit: Edit,
    amount: Decimal,
    driver_id: uuid.UUID | None,
    reason: str,
) -> None:
    category, scope = record.category, edit.scope or record.scope
    if edit.category_id is not None and edit.category_id != record.category_id:
        category = expenses.active_category(db, edit.category_id)
        scope = edit.scope or category.default_scope
    if scope is not record.scope or category.id != record.category_id:
        scope = expenses.resolve_scope(
            db,
            category=category,
            requested=scope if edit.scope else None,
            vehicle_id=record.vehicle_id,
            day=period_locks.record_day(db, record),
        )
    if scope is ExpenseScope.DRIVER_ONLY and driver_id is None:
        raise field_error("edits", "حدد السائق الذي يتحمل المبلغ")
    fields = {
        "amount": amount,
        "category_id": category.id,
        "scope": scope,
        "driver_id": driver_id,
    }
    if all(getattr(record, k) == v for k, v in fields.items()):
        return
    if record.status is RecordStatus.APPROVED:
        kept = {k: getattr(record, k) for k in KEPT["expense"]}
        expenses._correct(
            db,
            actor=actor,
            original=record,
            data=ExpenseCorrection(**kept, **fields, reason=reason),
        )
        return
    record.category = category
    _save(db, actor, record, fields, expenses.AUDITED, reason)


def _edit_fuel(
    db: Session,
    actor: User,
    record: FuelTransaction,
    amount: Decimal,
    driver_id: uuid.UUID | None,
    reason: str,
) -> None:
    same_total = amount == record.total_amount
    if same_total and driver_id == record.driver_id:
        return
    fields = {
        "total_amount": amount,
        "driver_id": driver_id,
        # The unit price no longer matches a changed total.
        "unit_price": record.unit_price if same_total else None,
    }
    if record.status is RecordStatus.APPROVED:
        kept = {k: getattr(record, k) for k in KEPT["fuel"]}
        fuel._correct(
            db, actor=actor, original=record, data=FuelCorrection(**kept, **fields, reason=reason)
        )
        return
    _save(db, actor, record, fields, fuel.AUDITED, reason)


def _edit_revenue(
    db: Session,
    actor: User,
    entry: RevenueEntry,
    amount: Decimal,
    driver_id: uuid.UUID | None,
    reason: str,
) -> None:
    """Change the income and the cash the driver holds for it, together."""
    if amount == entry.amount and driver_id == entry.driver_id:
        return
    held = [r for r in revenue.active_receipts(entry) if r.received_by is ReceivedBy.DRIVER]
    # One receipt for the whole amount, as every close-out makes: it follows the income.
    receipt = held[0] if len(held) == 1 and held[0].amount == entry.amount else None
    if receipt is not None and amount != entry.amount:
        revenue._void_receipt(db, receipt, actor, reason)
        db.flush()
    else:
        receipt = None
        if amount - entry.fees_withheld < revenue.received(entry):
            raise field_error("edits", "المبلغ أقل من المقبوض فعلًا")
    fields = {"amount": amount, "driver_id": driver_id}
    if entry.status is RecordStatus.APPROVED:
        kept = {k: getattr(entry, k) for k in KEPT["revenue"]}
        entry = revenue._correct(
            db,
            actor=actor,
            original=entry,
            data=RevenueCorrection(**kept, **fields, reason=reason),
        )
    else:
        _save(db, actor, entry, fields, revenue.AUDITED, reason)
    if receipt is not None and amount > 0:
        revenue.add_receipt_to(
            db,
            entry,
            ReceiptIn(
                amount=amount,
                received_at=receipt.received_at,
                method=receipt.method,
                received_by=ReceivedBy.DRIVER,
                notes=receipt.notes,
            ),
            actor,
        )


# What a replacement copies from the approved record it corrects.
KEPT: dict[str, tuple[str, ...]] = {
    "expense": (
        "vehicle_id",
        "shift_id",
        "session_id",
        "occurred_at",
        "vendor",
        "payment_method",
        "paid_by",
        "notes",
    ),
    "fuel": (
        "vehicle_id",
        "shift_id",
        "fuel_type_id",
        "quantity",
        "unit",
        "occurred_at",
        "odometer_km",
        "vendor",
        "station_id",
        "payment_method",
        "paid_by",
        "notes",
    ),
    "revenue": (
        "kind",
        "vehicle_id",
        "shift_id",
        "session_id",
        "operation_type_id",
        "occurred_on",
        "loops_count",
        "customer_name",
        "reference",
        "notes",
    ),
}


def _when(
    db: Session, log: VehicleDayLog, driver_id: uuid.UUID | None
) -> tuple[uuid.UUID | None, datetime]:
    """The driver's shift that day, if there is exactly one, and a time inside the day."""
    start, end = local_day_bounds_utc(log.service_date)
    shifts = db.scalars(
        select(Shift).where(
            Shift.vehicle_id == log.vehicle_id,
            Shift.driver_id == driver_id,
            Shift.status == ShiftStatus.COMPLETED,
            Shift.started_at >= start,
            Shift.started_at < end,
        )
    ).all()
    if len(shifts) == 1 and shifts[0].ended_at is not None:
        return shifts[0].id, shifts[0].ended_at
    return None, min(start + timedelta(hours=12), utcnow())


def _join_closeout(db: Session, shift_id: uuid.UUID | None, record: Any) -> None:
    """A cost the driver paid from the collection belongs to his close-out.

    There it comes off the cash he hands over, and goes with the close-out if
    the day is returned to him.
    """
    closeout = cash.live_closeout(db, shift_id) if shift_id else None
    if closeout is None:
        return
    if isinstance(record, Expense):
        position = max((i.position for i in closeout.items), default=-1) + 1
        closeout.items.append(ShiftCloseoutItem(expense_id=record.id, position=position))
    elif record.fuel_type.code == "CNG" and closeout.gas_fuel_id is None:
        closeout.gas_fuel_id = record.id
    elif record.fuel_type.code == "GASOLINE" and closeout.gasoline_fuel_id is None:
        closeout.gasoline_fuel_id = record.id


def _add_line(
    db: Session,
    actor: User,
    log: VehicleDayLog,
    line: NewLine,
    driver_id: uuid.UUID | None,
    reason: str,
) -> None:
    """Record what the driver or the office forgot, as an ordinary submitted record."""
    if driver_id is None:
        raise field_error("lines", "حدد السائق على كل بند مضاف", code="driver_required")
    shift_id, at = _when(db, log, driver_id)
    common: dict[str, Any] = {
        "vehicle_id": log.vehicle_id,
        "driver_id": driver_id,
        "shift_id": shift_id,
        "notes": line.notes,
    }
    record: Any
    if line.record == "revenue":
        record = revenue._new(
            db,
            actor=actor,
            data=RevenueFields(
                kind=RevenueKind.OTHER, occurred_on=log.service_date, amount=line.amount, **common
            ),
        )
    elif line.record == "fuel":
        record = fuel._new(
            db,
            actor=actor,
            data=FuelCreate(
                fuel_type_id=line.fuel_type_id,
                quantity=line.quantity,
                total_amount=line.amount,
                occurred_at=at,
                paid_by=line.cash_by,
                **common,
            ),
            source=RecordSource.ADMIN,
        )
    else:
        record = expenses._new(
            db,
            actor=actor,
            data=ExpenseCreate(
                category_id=line.category_id,
                scope=line.scope,
                amount=line.amount,
                occurred_at=at,
                paid_by=line.cash_by,
                **common,
            ),
        )
    audited = {"revenue": revenue, "fuel": fuel, "expense": expenses}[line.record].AUDITED
    audit.record(
        db,
        action=f"{_entity(record)}.created",
        actor=actor,
        entity_type=_entity(record),
        entity_id=record.id,
        changes=audit.diff({}, audit.snapshot(record, audited)),
        details={"from": ENTITY, "day_log_id": log.id},
        reason=reason,
    )
    if isinstance(record, RevenueEntry):
        by_driver = line.cash_by is PaidBy.DRIVER
        revenue.add_receipt_to(
            db,
            record,
            ReceiptIn(
                amount=line.amount,
                received_at=at,
                method=PaymentMethod.CASH,
                received_by=ReceivedBy.DRIVER if by_driver else ReceivedBy.COMPANY,
            ),
            actor,
        )
    elif line.cash_by is PaidBy.DRIVER:
        _join_closeout(db, shift_id, record)
        db.flush()


def return_to_driver(db: Session, *, actor: User, log_id: uuid.UUID, reason: str) -> VehicleDayLog:
    """Void the day's close-outs so the drivers send them again."""
    log = _locked(db, log_id)
    _ensure_reviewable(log)
    closeouts = db.scalars(
        select(ShiftCloseout).where(
            ShiftCloseout.vehicle_id == log.vehicle_id,
            ShiftCloseout.service_date == log.service_date,
            ShiftCloseout.voided_at.is_(None),
        )
    ).all()
    if not closeouts:
        raise ConflictError("لا يوجد تقفيل من السائق لإعادته", code="nothing_to_return")
    for c in closeouts:
        cash.void_closeout(db, actor=actor, closeout_id=c.id, reason=reason, commit=False)
    log.status = DayLogStatus.REJECTED
    log.reviewed_by_id = actor.id
    log.reviewed_at = utcnow()
    log.review_note = reason
    _record_audit(
        db, log, actor, "returned", reason=reason, details={"closeouts": [c.id for c in closeouts]}
    )
    db.commit()
    db.refresh(log)
    return log


def reopen(db: Session, *, actor: User, log_id: uuid.UUID, reason: str) -> VehicleDayLog:
    """Unlock an approved day that no close covers yet."""
    log = _locked(db, log_id)
    if log.status is not DayLogStatus.APPROVED:
        raise ConflictError("إعادة الفتح للأيام المعتمدة فقط", code="invalid_state")
    if period_locks.month_closed(db, log.vehicle_id, log.service_date):
        raise ConflictError(
            "هذا اليوم داخل شهر مقفل للمساهمين؛ ألغِ إقفال الشهر أولًا", code="month_closed"
        )
    drivers = day_data(db, log).drivers.get((log.vehicle_id, log.service_date), set())
    for driver_id in sorted(drivers, key=str):
        period_locks.lock_unit(db, driver_id, exclusive=False)
        if period_locks.week_closed(db, driver_id, log.service_date):
            raise ConflictError(
                "هذا اليوم داخل أسبوع مقفل للسائق؛ ألغِ إقفال الأسبوع أولًا", code="week_closed"
            )
    period_locks.back_to_review(db, log, actor=actor, reason=reason)
    db.commit()
    db.refresh(log)
    return log


# --- Reading ----------------------------------------------------------------------


def get(db: Session, log_id: uuid.UUID) -> VehicleDayLog:
    return fc.fetch(db, VehicleDayLog, log_id, "اليوم غير موجود")


def list_logs(
    db: Session,
    params: PageParams,
    *,
    status: DayLogStatus | None = None,
    vehicle_id: uuid.UUID | None = None,
    driver_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> tuple[list[VehicleDayLog], int]:
    stmt = select(VehicleDayLog)
    if status:
        stmt = stmt.where(VehicleDayLog.status == status)
    if vehicle_id:
        stmt = stmt.where(VehicleDayLog.vehicle_id == vehicle_id)
    if date_from:
        stmt = stmt.where(VehicleDayLog.service_date >= date_from)
    if date_to:
        stmt = stmt.where(VehicleDayLog.service_date <= date_to)
    if driver_id:
        # Voided close-outs too: a returned day still belongs to its driver.
        stmt = stmt.where(
            select(ShiftCloseout.id)
            .where(
                ShiftCloseout.driver_id == driver_id,
                ShiftCloseout.vehicle_id == VehicleDayLog.vehicle_id,
                ShiftCloseout.service_date == VehicleDayLog.service_date,
            )
            .exists()
        )
    stmt = stmt.order_by(VehicleDayLog.service_date.desc(), VehicleDayLog.submitted_at.desc())
    return paginate(db, stmt, params)


@dataclass
class DayFigures:
    gross_revenue: Decimal = ZERO
    shared_expenses: Decimal = ZERO
    owner_maintenance: Decimal = ZERO
    driver_charges: Decimal = ZERO

    @property
    def operating_remainder(self) -> Decimal:
        return self.gross_revenue - self.shared_expenses


def figures(items: Sequence[profit_data.Item]) -> DayFigures:
    """The day as submitted or approved. The remainder may be negative."""
    sums: dict[Kind, Decimal] = defaultdict(lambda: ZERO)
    for i in items:
        sums[i.kind] += i.amount
    return DayFigures(
        gross_revenue=sums[Kind.REVENUE],
        shared_expenses=sums[Kind.SHARED],
        owner_maintenance=sums[Kind.OWNER],
        driver_charges=sums[Kind.DRIVER],
    )
