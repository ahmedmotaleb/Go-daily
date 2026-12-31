"""Layer 1: the weekly driver settlement of profit-share vehicles.

For each driver and week (Saturday to Friday): the driver's part of his own
operating remainder on each vehicle, less the fines and accidents the company
paid for him. The result goes to the driver ledger, positive or negative, so
a bad week is carried by the running balance and offsets later payouts.

Shareholders are not involved here; see monthly_closes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, field_error
from app.core.time import local_today, utcnow, week_start
from app.models.driver import Driver, DriverCompensationPlan
from app.models.finance import (
    POSTED_SETTLEMENTS,
    DriverSettlement,
    LedgerEntryType,
    LedgerSource,
    PaidBy,
    PaymentMethod,
    RecordStatus,
)
from app.models.profit import WeeklyDriverClose, WeeklyDriverCloseLine
from app.models.user import AuthSession, User
from app.services import audit, driver_ledger, period_locks, profit_data, reauth
from app.services import finance_common as fc
from app.services import profit_waterfall as wf
from app.services.profit_data import Item, Kind, PeriodData, Share

ENTITY = "weekly_driver_close"
ZERO = wf.ZERO


@dataclass
class WeekPreview:
    driver: Driver
    period_start: date
    period_end: date
    shares: list[Share]
    days: list[dict[str, Any]]
    charges: list[Item]
    issues: list[dict[str, Any]]
    vehicles: dict[uuid.UUID, str]

    def _sum(self, name: str) -> Decimal:
        return sum((getattr(s.split, name) for s in self.shares), ZERO)

    @property
    def gross_revenue(self) -> Decimal:
        return self._sum("gross_revenue")

    @property
    def shared_expenses(self) -> Decimal:
        return self._sum("shared_expenses")

    @property
    def operating_remainder(self) -> Decimal:
        return self._sum("operating_remainder")

    @property
    def driver_share(self) -> Decimal:
        return self._sum("driver_share")

    @property
    def company_share(self) -> Decimal:
        return self._sum("company_share")

    @property
    def driver_charges(self) -> Decimal:
        """Only what the company paid: a fine he paid himself already cost him."""
        return profit_data.total(i for i in self.charges if i.paid_by is not PaidBy.DRIVER)

    @property
    def self_paid_charges(self) -> Decimal:
        return profit_data.total(i for i in self.charges if i.paid_by is PaidBy.DRIVER)

    @property
    def net_amount(self) -> Decimal:
        return self.driver_share - self.driver_charges


def day_rows(data: PeriodData, driver_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """The daily breakdown: one row per vehicle, day and driver, losses included."""
    rows: dict[tuple[date, uuid.UUID, uuid.UUID | None], dict[str, Any]] = {}
    for i in data.items:
        if i.kind is Kind.OWNER or not data.counted(i):
            continue
        if driver_id is not None and i.driver_id != driver_id:
            continue
        log = data.logs.get((i.vehicle_id, i.day))
        row = rows.setdefault(
            (i.day, i.vehicle_id, i.driver_id),
            {
                "day": i.day,
                "vehicle_id": i.vehicle_id,
                "vehicle": data.vehicles[i.vehicle_id].internal_code,
                "driver_id": i.driver_id,
                "day_status": log.day_status.value if log else None,
                "gross_revenue": ZERO,
                "shared_expenses": ZERO,
                "driver_charges": ZERO,
            },
        )
        key = {
            Kind.REVENUE: "gross_revenue",
            Kind.SHARED: "shared_expenses",
            Kind.DRIVER: "driver_charges",
        }[i.kind]
        row[key] += i.amount
    for row in rows.values():
        row["operating_remainder"] = row["gross_revenue"] - row["shared_expenses"]
    return [rows[k] for k in sorted(rows, key=lambda k: (k[0], str(k[1]), str(k[2])))]


def _check_week(start: date) -> date:
    if week_start(start) != start:
        raise field_error("period_start", "يبدأ الأسبوع يوم السبت", code="not_week_start")
    return start + timedelta(days=6)


def preview(db: Session, driver: Driver, data: PeriodData) -> WeekPreview:
    issues = profit_data.issues(data, driver.id)
    issues += _other_pay(db, driver.id, data.start, data.end)
    return WeekPreview(
        driver=driver,
        period_start=data.start,
        period_end=data.end,
        shares=profit_data.shares(data, driver.id),
        days=day_rows(data, driver.id),
        charges=[
            i
            for i in data.items
            if i.kind is Kind.DRIVER
            and i.driver_id == driver.id
            and i.status is RecordStatus.APPROVED
        ],
        issues=issues,
        vehicles={v.id: v.internal_code for v in data.vehicles.values()},
    )


def _other_pay(db: Session, driver_id: uuid.UUID, start: date, end: date) -> list[dict[str, Any]]:
    """A salary or percentage for the same days would pay the driver twice."""
    plan = db.scalar(
        select(DriverCompensationPlan.id)
        .where(
            DriverCompensationPlan.driver_id == driver_id,
            DriverCompensationPlan.effective_from <= end,
            func.coalesce(DriverCompensationPlan.effective_to, end) >= start,
        )
        .limit(1)
    )
    settled = db.scalar(
        select(DriverSettlement.id)
        .where(
            DriverSettlement.driver_id == driver_id,
            DriverSettlement.status.in_(POSTED_SETTLEMENTS),
            DriverSettlement.period_start <= end,
            DriverSettlement.period_end >= start,
        )
        .limit(1)
    )
    if plan is None and settled is None:
        return []
    return [
        {
            "code": "OTHER_COMPENSATION",
            "vehicle_id": None,
            "day": None,
            "message": "للسائق خطة أجر أو تسوية أخرى في هذه الفترة؛ أنهِها حتى لا يُدفع له مرتين",
        }
    ]


def week_previews(
    db: Session, start: date, driver_id: uuid.UUID | None = None
) -> list[WeekPreview]:
    """Every driver with profit-share work or charges in the week."""
    data = profit_data.load(db, start, _check_week(start))
    ids = {d for seen in data.drivers.values() for d in seen}
    ids |= {i.driver_id for i in data.items if i.driver_id and i.kind is not Kind.OWNER}
    if driver_id is not None:
        ids &= {driver_id}
    drivers = db.scalars(select(Driver).where(Driver.id.in_(ids)).order_by(Driver.full_name)).all()
    return [preview(db, d, data) for d in drivers]


def live(db: Session, driver_id: uuid.UUID, start: date) -> WeeklyDriverClose | None:
    return db.scalar(
        select(WeeklyDriverClose).where(
            WeeklyDriverClose.driver_id == driver_id,
            WeeklyDriverClose.period_start == start,
            WeeklyDriverClose.voided_at.is_(None),
        )
    )


def close(
    db: Session, *, actor: User, driver_id: uuid.UUID, period_start: date
) -> WeeklyDriverClose:
    period_end = _check_week(period_start)
    if period_end >= local_today():
        raise field_error("period_start", "الأسبوع لم ينتهِ بعد", code="period_not_over")
    # Writers of this driver's records wait, or are waited for.
    period_locks.lock_unit(db, driver_id, exclusive=True)
    if not driver_ledger.lock_driver(db, driver_id):
        raise field_error("driver_id", "السائق غير موجود")
    if period_locks.week_closed(db, driver_id, period_start, period_end):
        raise ConflictError("هذا الأسبوع مقفل بالفعل للسائق", code="already_closed")
    found = week_previews(db, period_start, driver_id)
    if not found:
        raise ConflictError("لا يوجد عمل للسائق على مركبات التوزيع في هذا الأسبوع", code="no_data")
    week = found[0]
    if week.issues:
        raise ConflictError(
            "لا يمكن إقفال الأسبوع قبل حل النقاط المعلقة",
            code="period_not_ready",
            details={"issues": week.issues},
        )
    record = WeeklyDriverClose(
        driver_id=driver_id,
        period_start=period_start,
        period_end=period_end,
        gross_revenue=week.gross_revenue,
        shared_expenses=week.shared_expenses,
        operating_remainder=week.operating_remainder,
        driver_share=week.driver_share,
        company_share=week.company_share,
        driver_charges=week.driver_charges,
        net_amount=week.net_amount,
        snapshot=_snapshot(week),
        closed_by_id=actor.id,
    )
    record.lines = [
        WeeklyDriverCloseLine(
            vehicle_id=s.vehicle_id,
            terms_id=s.terms.id,
            gross_revenue=s.split.gross_revenue,
            shared_expenses=s.split.shared_expenses,
            driver_share=s.split.driver_share,
            company_share=s.split.company_share,
        )
        for s in week.shares
    ]
    db.add(record)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        raise ConflictError("هذا الأسبوع مقفل بالفعل للسائق", code="already_closed") from exc
    _post(db, actor, record)
    _audit(db, actor, record, "closed")
    db.commit()
    db.refresh(record)
    return record


def _snapshot(week: WeekPreview) -> dict[str, Any]:
    snapshot: dict[str, Any] = audit.to_jsonable(
        {
            "driver": week.driver.full_name,
            "days": week.days,
            "charges": [charge_row(i, week.vehicles) for i in week.charges],
            "self_paid_charges": week.self_paid_charges,
            "shares": [share_row(s, week.vehicles) for s in week.shares],
        }
    )
    return snapshot


def charge_row(i: Item, names: dict[uuid.UUID, str]) -> dict[str, Any]:
    return {
        "day": i.day,
        "vehicle": names[i.vehicle_id],
        "label": i.label,
        "amount": i.amount,
        "paid_by": i.paid_by.value if i.paid_by else PaidBy.COMPANY.value,
        "notes": i.notes,
    }


def share_row(s: Share, names: dict[uuid.UUID, str]) -> dict[str, Any]:
    return {
        "vehicle_id": s.vehicle_id,
        "vehicle": names[s.vehicle_id],
        "driver_ratio": f"{s.terms.driver_numerator}/{s.terms.driver_denominator}",
        "gross_revenue": s.split.gross_revenue,
        "shared_expenses": s.split.shared_expenses,
        "operating_remainder": s.split.operating_remainder,
        "driver_share": s.split.driver_share,
        "company_share": s.split.company_share,
    }


def _post(db: Session, actor: User, record: WeeklyDriverClose) -> None:
    """Share and charges are two ledger entries, so the statement shows both."""
    label = f"أسبوع {record.period_start.isoformat()} — {record.period_end.isoformat()}"
    common: dict[str, Any] = {
        "driver_id": record.driver_id,
        "occurred_on": record.period_end,
        "actor": actor,
        "source_id": record.id,
        "period": (record.period_start, record.period_end),
    }
    if record.driver_share > 0:
        driver_ledger.post(
            db,
            entry_type=LedgerEntryType.EARNING,
            amount=record.driver_share,
            description=f"نصيب السائق — {label}",
            source_type=LedgerSource.WEEKLY_CLOSE,
            **common,
        )
    elif record.driver_share < 0:
        driver_ledger.post(
            db,
            entry_type=LedgerEntryType.ADJUSTMENT,
            amount=-record.driver_share,
            direction="DEBIT",
            description=f"نصيب السائق من عجز التشغيل — {label}",
            reason="باقي التشغيل سالب",
            source_type=LedgerSource.WEEKLY_CLOSE,
            **common,
        )
    if record.driver_charges > 0:
        driver_ledger.post(
            db,
            entry_type=LedgerEntryType.DEDUCTION,
            amount=record.driver_charges,
            description=f"مخالفات وحوادث على السائق — {label}",
            source_type=LedgerSource.DRIVER_CHARGE,
            **common,
        )


def _audit(
    db: Session, actor: User, record: WeeklyDriverClose, action: str, reason: str | None = None
) -> None:
    audit.record(
        db,
        action=f"{ENTITY}.{action}",
        actor=actor,
        entity_type="driver",
        entity_id=record.driver_id,
        reason=reason,
        details={
            "close_id": record.id,
            "period_start": record.period_start,
            "period_end": record.period_end,
            "driver_share": record.driver_share,
            "driver_charges": record.driver_charges,
            "net_amount": record.net_amount,
        },
    )


def _locked(db: Session, close_id: uuid.UUID) -> WeeklyDriverClose:
    driver_id = db.scalar(
        select(WeeklyDriverClose.driver_id).where(WeeklyDriverClose.id == close_id)
    )
    if driver_id is None:
        raise NotFoundError("إقفال الأسبوع غير موجود")
    period_locks.lock_unit(db, driver_id, exclusive=True)
    driver_ledger.lock_driver(db, driver_id)
    record = fc.fetch(db, WeeklyDriverClose, close_id, "إقفال الأسبوع غير موجود", lock=True)
    if record.voided_at is not None:
        raise ConflictError("إقفال الأسبوع ملغي بالفعل", code="invalid_state")
    return record


def void(
    db: Session, *, actor: User, close_id: uuid.UUID, reason: str, session: AuthSession
) -> WeeklyDriverClose:
    """Take the week's entries off the ledger. Payments already made stay on it."""
    record = _locked(db, close_id)
    reauth.require(session)
    for source in (LedgerSource.WEEKLY_CLOSE, LedgerSource.DRIVER_CHARGE):
        driver_ledger.void_source(db, source, record.id, actor, reason)
    record.voided_at = utcnow()
    record.voided_by_id = actor.id
    record.void_reason = reason
    _audit(db, actor, record, "voided", reason)
    db.commit()
    return record


def pay(
    db: Session,
    *,
    actor: User,
    close_id: uuid.UUID,
    amount: Decimal,
    paid_on: date,
    method: PaymentMethod,
    reference: str | None,
    session: AuthSession,
) -> WeeklyDriverClose:
    """Record a payout made outside the system.

    The limit is what the company owes the driver now, on the whole ledger: an
    earlier negative week, an advance or cash he still holds comes off first.
    """
    record = _locked(db, close_id)
    fc.check_day(paid_on, "paid_on")
    if paid_on <= record.period_end:
        raise field_error("paid_on", "تاريخ الدفع بعد نهاية الأسبوع")
    amount = fc.money(amount)
    due = min(record.net_amount - record.paid_amount, driver_ledger.balance(db, record.driver_id))
    if amount > due:
        raise field_error(
            "amount",
            f"المستحق للسائق الآن بعد العهدة والمديونيات السابقة ({max(due, ZERO)} ج.م)",
            code="payment_exceeds_due",
        )
    reauth.require_for_amount(session, record.paid_amount + amount)
    label = f"{record.period_start.isoformat()} — {record.period_end.isoformat()}"
    driver_ledger.post(
        db,
        driver_id=record.driver_id,
        entry_type=LedgerEntryType.PAYMENT,
        amount=amount,
        occurred_on=paid_on,
        description=f"صرف أسبوع {label} ({method.value}{' ' + reference if reference else ''})",
        actor=actor,
    )
    record.paid_amount += amount
    record.paid_on = paid_on
    _audit(db, actor, record, "paid", f"{amount} — {method.value}")
    db.commit()
    return record
