"""Layer 2: the monthly shareholder distribution.

For a calendar month and a vehicle or a pool: the company's share of each
vehicle, less owner maintenance, less losses brought forward, less the
management fee; the rest goes to the owners by percentage. It is computed
from the month's own approved days, not from the weekly closes, so weeks that
cross a month end need no splitting. Nothing here touches the driver ledger.
"""

from __future__ import annotations

import uuid
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, field_error
from app.core.time import local_today, utcnow
from app.models.fleet import Vehicle
from app.models.profit import (
    MonthlyCloseVehicle,
    MonthlyShareholderClose,
    OwnershipVersion,
    ShareholderDistribution,
    ShareholderReinvestmentEntry,
    VehiclePool,
    VehiclePoolMember,
    VehicleProfitTerms,
)
from app.models.user import AuthSession, User
from app.services import audit, ownership, period_locks, profit_data, reauth
from app.services import finance_common as fc
from app.services import profit_waterfall as wf
from app.services.ownership import Unit
from app.services.profit_data import Kind, PeriodData

ENTITY = "monthly_shareholder_close"
ZERO = wf.ZERO


@dataclass(frozen=True)
class VehicleFigures:
    vehicle_id: uuid.UUID
    name: str
    gross_revenue: Decimal
    shared_expenses: Decimal
    driver_share: Decimal
    company_share: Decimal
    owner_maintenance: Decimal

    @property
    def operating_remainder(self) -> Decimal:
        return self.gross_revenue - self.shared_expenses


@dataclass
class MonthPreview:
    unit: Unit
    unit_name: str
    month: date
    vehicles: list[VehicleFigures]
    result: wf.MonthResult
    version: OwnershipVersion | None
    # (shareholder id, name, percentage, amount)
    distribution: list[tuple[uuid.UUID, str, Decimal, Decimal]]
    maintenance: list[dict[str, Any]]
    issues: list[dict[str, Any]] = field(default_factory=list)

    def _sum(self, name: str) -> Decimal:
        return sum((getattr(v, name) for v in self.vehicles), ZERO)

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
    def fee_percent(self) -> Decimal:
        return self.version.management_fee_percent if self.version else ZERO


def month_end(month: date) -> date:
    return month.replace(day=monthrange(month.year, month.month)[1])


def previous_month(month: date) -> date:
    return (month - timedelta(days=1)).replace(day=1)


def next_month(month: date) -> date:
    return month_end(month) + timedelta(days=1)


def _check_month(month: date) -> None:
    if month.day != 1:
        raise field_error("month", "اختر أول يوم في الشهر", code="not_month_start")


def vehicle_figures(data: PeriodData, vehicle_ids: Iterable[uuid.UUID]) -> list[VehicleFigures]:
    """Split each vehicle at its own ratio, driver by driver."""
    shares = profit_data.shares(data)
    out = []
    for vehicle_id in vehicle_ids:
        if vehicle_id not in data.vehicles:
            continue
        mine = [s.split for s in shares if s.vehicle_id == vehicle_id]
        out.append(
            VehicleFigures(
                vehicle_id=vehicle_id,
                name=data.vehicles[vehicle_id].internal_code,
                gross_revenue=sum((s.gross_revenue for s in mine), ZERO),
                shared_expenses=sum((s.shared_expenses for s in mine), ZERO),
                driver_share=sum((s.driver_share for s in mine), ZERO),
                company_share=sum((s.company_share for s in mine), ZERO),
                owner_maintenance=profit_data.total(
                    i
                    for i in data.items
                    if i.kind is Kind.OWNER and i.vehicle_id == vehicle_id and data.counted(i)
                ),
            )
        )
    return out


def unit_vehicles(db: Session, unit: Unit, month: date) -> list[uuid.UUID]:
    if unit.pool_id is not None:
        found = [m.vehicle_id for m in ownership.members(db, unit.pool_id, month)]
        return sorted(found, key=str)
    assert unit.vehicle_id is not None  # noqa: S101 - Unit holds exactly one
    return [] if ownership.pool_of(db, unit.vehicle_id, month) else [unit.vehicle_id]


def unit_name(db: Session, unit: Unit) -> str:
    if unit.pool_id is not None:
        pool = db.get(VehiclePool, unit.pool_id)
        if pool is None:
            raise NotFoundError("المجموعة غير موجودة")
        return pool.name
    vehicle = db.get(Vehicle, unit.vehicle_id)
    if vehicle is None:
        raise NotFoundError("المركبة غير موجودة")
    return vehicle.internal_code


def live_close(db: Session, unit: Unit, month: date) -> MonthlyShareholderClose | None:
    return db.scalar(
        select(MonthlyShareholderClose).where(
            unit.where(MonthlyShareholderClose),
            MonthlyShareholderClose.month == month,
            MonthlyShareholderClose.voided_at.is_(None),
        )
    )


def _last_close_before(db: Session, unit: Unit, month: date) -> MonthlyShareholderClose | None:
    return db.scalar(
        select(MonthlyShareholderClose)
        .where(
            unit.where(MonthlyShareholderClose),
            MonthlyShareholderClose.month < month,
            MonthlyShareholderClose.voided_at.is_(None),
        )
        .order_by(MonthlyShareholderClose.month.desc())
        .limit(1)
    )


def _is_active(db: Session, unit: Unit, month: date) -> bool:
    """Has the unit something to close in this month (owners, a vehicle and terms)?"""
    if ownership.ownership_in(db, unit, month) is None:
        return False
    ids = unit_vehicles(db, unit, month)
    return bool(ids) and (
        db.scalar(
            select(VehicleProfitTerms.id)
            .where(
                VehicleProfitTerms.vehicle_id.in_(ids),
                VehicleProfitTerms.effective_from <= month_end(month),
                func.coalesce(VehicleProfitTerms.effective_to, month) >= month,
            )
            .limit(1)
        )
        is not None
    )


def _unclosed_before(db: Session, unit: Unit, month: date) -> date | None:
    """The first earlier month still open: losses only move through closed months."""
    first = db.scalar(
        select(func.min(OwnershipVersion.effective_from)).where(unit.where(OwnershipVersion))
    )
    last = _last_close_before(db, unit, month)
    cursor = next_month(last.month) if last else first
    while cursor is not None and cursor < month:
        if _is_active(db, unit, cursor):
            return cursor
        cursor = next_month(cursor)
    return None


def preview(db: Session, unit: Unit, month: date) -> MonthPreview:
    _check_month(month)
    ids = unit_vehicles(db, unit, month)
    data = profit_data.load(db, month, month_end(month), ids)
    vehicles = vehicle_figures(data, ids)
    version = ownership.ownership_in(db, unit, month)
    last = _last_close_before(db, unit, month)
    result = wf.month_result(
        company_gross_share=sum((v.company_share for v in vehicles), ZERO),
        owner_maintenance=sum((v.owner_maintenance for v in vehicles), ZERO),
        loss_brought_forward=last.loss_carried_forward if last else ZERO,
        fee_percent=version.management_fee_percent if version else ZERO,
    )
    holders = list(version.shares) if version else []
    amounts = (
        wf.distribute(result.distributable_profit, [s.percentage for s in holders])
        if holders
        else []
    )
    issues = profit_data.issues(data)
    if version is None:
        issues.append(_issue("NO_OWNERS", "لا توجد نسب ملكية لهذا الشهر"))
    if not vehicles:
        issues.append(_issue("NO_VEHICLES", "لا توجد مركبة بشروط توزيع أرباح في هذا الشهر"))
    waiting = _unclosed_before(db, unit, month)
    if waiting is not None:
        issues.append(
            _issue("EARLIER_MONTH_OPEN", f"أقفل شهر {waiting:%Y-%m} أولًا (ترحيل الخسائر بالترتيب)")
        )
    return MonthPreview(
        unit=unit,
        unit_name=unit_name(db, unit),
        month=month,
        vehicles=vehicles,
        result=result,
        version=version,
        distribution=[
            (s.shareholder_id, s.shareholder.full_name, s.percentage, amount)
            for s, amount in zip(holders, amounts, strict=True)
        ],
        maintenance=[
            {
                "day": i.day,
                "vehicle": data.vehicles[i.vehicle_id].internal_code,
                "label": i.label,
                "amount": i.amount,
                "notes": i.notes,
            }
            for i in data.items
            if i.kind is Kind.OWNER and data.counted(i)
        ],
        issues=issues,
    )


def _issue(code: str, message: str) -> dict[str, Any]:
    return {"code": code, "vehicle_id": None, "day": None, "message": message}


def units_in(db: Session, month: date) -> list[Unit]:
    """Every pool and standalone profit-share vehicle of a month."""
    end = month_end(month)
    with_terms = db.scalars(
        select(VehicleProfitTerms.vehicle_id)
        .where(
            VehicleProfitTerms.effective_from <= end,
            func.coalesce(VehicleProfitTerms.effective_to, end) >= month,
        )
        .distinct()
    ).all()
    pooled = {
        m.vehicle_id: m.pool_id
        for m in db.scalars(
            select(VehiclePoolMember).where(
                VehiclePoolMember.effective_from <= month,
                func.coalesce(VehiclePoolMember.effective_to, month) >= month,
            )
        ).all()
    }
    pools = sorted({pooled[v] for v in with_terms if v in pooled}, key=str)
    alone = sorted((v for v in with_terms if v not in pooled), key=str)
    return [Unit(pool_id=p) for p in pools] + [Unit(vehicle_id=v) for v in alone]


def close(db: Session, *, actor: User, unit: Unit, month: date) -> MonthlyShareholderClose:
    _check_month(month)
    if month_end(month) >= local_today():
        raise field_error("month", "الشهر لم ينتهِ بعد", code="period_not_over")
    if unit.pool_id is not None:
        period_locks.lock_unit(db, unit.pool_id, exclusive=True)
    # Writers of these vehicles' records wait, or are waited for.
    for vehicle_id in unit_vehicles(db, unit, month):
        period_locks.lock_unit(db, vehicle_id, exclusive=True)
    if live_close(db, unit, month) is not None:
        raise ConflictError("هذا الشهر مقفل بالفعل", code="already_closed")
    p = preview(db, unit, month)
    if p.issues:
        raise ConflictError(
            "لا يمكن إقفال الشهر قبل حل النقاط المعلقة",
            code="period_not_ready",
            details={"issues": p.issues},
        )
    r = p.result
    record = MonthlyShareholderClose(
        vehicle_id=unit.vehicle_id,
        pool_id=unit.pool_id,
        month=month,
        gross_revenue=p.gross_revenue,
        shared_expenses=p.shared_expenses,
        operating_remainder=p.operating_remainder,
        driver_share=p.driver_share,
        company_gross_share=r.company_gross_share,
        owner_maintenance=r.owner_maintenance,
        net_profit=r.net_profit,
        loss_brought_forward=r.loss_brought_forward,
        management_fee_percent=p.fee_percent,
        management_fee=r.management_fee,
        distributable_profit=r.distributable_profit,
        loss_carried_forward=r.loss_carried_forward,
        snapshot=audit.to_jsonable(
            {
                "unit": p.unit_name,
                "vehicles": [
                    {**v.__dict__, "operating_remainder": v.operating_remainder} for v in p.vehicles
                ],
                "owner_maintenance": p.maintenance,
                "shareholders": [
                    {"id": i, "name": n, "percentage": pct, "amount": a}
                    for i, n, pct, a in p.distribution
                ],
            }
        ),
        closed_by_id=actor.id,
    )
    record.vehicles = [
        MonthlyCloseVehicle(
            vehicle_id=v.vehicle_id,
            month=month,
            gross_revenue=v.gross_revenue,
            shared_expenses=v.shared_expenses,
            driver_share=v.driver_share,
            company_share=v.company_share,
            owner_maintenance=v.owner_maintenance,
        )
        for v in p.vehicles
    ]
    record.distributions = [
        ShareholderDistribution(
            shareholder_id=holder,
            percentage=percentage,
            position=n,
            distributable_amount=amount,
        )
        for n, (holder, _, percentage, amount) in enumerate(p.distribution)
    ]
    db.add(record)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        raise ConflictError("هذا الشهر مقفل بالفعل", code="already_closed") from exc
    _audit(db, actor, record, "closed")
    db.commit()
    db.refresh(record)
    return record


def _audit(
    db: Session,
    actor: User,
    record: MonthlyShareholderClose,
    action: str,
    reason: str | None = None,
) -> None:
    audit.record(
        db,
        action=f"{ENTITY}.{action}",
        actor=actor,
        entity_type="vehicle_pool" if record.pool_id else "vehicle",
        entity_id=record.pool_id or record.vehicle_id,
        reason=reason,
        details={
            "close_id": record.id,
            "month": record.month,
            "net_profit": record.net_profit,
            "distributable_profit": record.distributable_profit,
            "loss_carried_forward": record.loss_carried_forward,
        },
    )


def get(db: Session, close_id: uuid.UUID) -> MonthlyShareholderClose:
    return fc.fetch(db, MonthlyShareholderClose, close_id, "إقفال الشهر غير موجود")


def void(
    db: Session, *, actor: User, close_id: uuid.UUID, reason: str, session: AuthSession
) -> MonthlyShareholderClose:
    """Reopen a month. Later months and recorded payouts must be undone first."""
    found = get(db, close_id)
    unit = Unit(vehicle_id=found.vehicle_id, pool_id=found.pool_id)
    period_locks.lock_unit(db, unit.id, exclusive=True)
    for vehicle in sorted(found.vehicles, key=lambda v: str(v.vehicle_id)):
        period_locks.lock_unit(db, vehicle.vehicle_id, exclusive=True)
    record = fc.fetch(db, MonthlyShareholderClose, close_id, "إقفال الشهر غير موجود", lock=True)
    if record.voided_at is not None:
        raise ConflictError("إقفال الشهر ملغي بالفعل", code="invalid_state")
    later = db.scalar(
        select(MonthlyShareholderClose.id)
        .where(
            unit.where(MonthlyShareholderClose),
            MonthlyShareholderClose.voided_at.is_(None),
            MonthlyShareholderClose.month > record.month,
        )
        .limit(1)
    )
    if later is not None:
        raise ConflictError("ألغِ إقفال الأشهر التالية أولًا", code="later_month_closed")
    if db.scalar(
        select(ShareholderDistribution.id)
        .where(
            ShareholderDistribution.close_id == record.id,
            ShareholderDistribution.allocated_at.is_not(None),
        )
        .limit(1)
    ):
        raise ConflictError(
            "سُجل صرف أو إعادة استثمار لهذا الشهر؛ ألغِ التوزيع المسجل أولًا", code="allocated"
        )
    reauth.require(session)
    record.voided_at = utcnow()
    record.voided_by_id = actor.id
    record.void_reason = reason
    for line in record.vehicles:
        line.is_live = False
    _audit(db, actor, record, "voided", reason)
    db.commit()
    return record


# --- Paid out or reinvested ---------------------------------------------------------


def allocate(
    db: Session,
    *,
    actor: User,
    distribution_id: uuid.UUID,
    paid_out: Decimal | None,
    reinvested: Decimal | None,
    note: str | None,
) -> ShareholderDistribution:
    """Say what became of a shareholder's amount; both None undoes it.

    The reinvestment ledger gets the difference as a new entry, so its history
    shows every change and its sum is always the invested total.
    """
    # Voiding locks the close first; so does this, to serialise with it.
    close_id = db.scalar(
        select(ShareholderDistribution.close_id).where(
            ShareholderDistribution.id == distribution_id
        )
    )
    if close_id is None:
        raise NotFoundError("سطر التوزيع غير موجود")
    parent = fc.fetch(db, MonthlyShareholderClose, close_id, "إقفال الشهر غير موجود", lock=True)
    if parent.voided_at is not None:
        raise ConflictError("إقفال هذا الشهر ملغي", code="invalid_state")
    line = fc.fetch(
        db, ShareholderDistribution, distribution_id, "سطر التوزيع غير موجود", lock=True
    )
    if (paid_out is None) != (reinvested is None):
        raise field_error("paid_out_amount", "أدخل المبلغين معًا")
    if paid_out is not None and reinvested is not None:
        if paid_out < 0 or reinvested < 0:
            raise field_error("paid_out_amount", "المبلغ لا يكون سالبًا")
        if paid_out + reinvested != line.distributable_amount:
            raise field_error(
                "reinvested_amount",
                f"المنصرف + المعاد استثماره يجب أن يساوي {line.distributable_amount} ج.م",
                code="allocation_total",
            )
    elif line.allocated_at is None:
        raise ConflictError("لا يوجد توزيع مسجل لإلغائه", code="invalid_state")
    before = {"paid_out_amount": line.paid_out_amount, "reinvested_amount": line.reinvested_amount}
    delta = (reinvested or ZERO) - (line.reinvested_amount or ZERO)
    line.paid_out_amount = paid_out
    line.reinvested_amount = reinvested
    line.allocation_note = note
    line.allocated_by_id = actor.id if paid_out is not None else None
    line.allocated_at = utcnow() if paid_out is not None else None
    if delta != 0:
        db.add(
            ShareholderReinvestmentEntry(
                shareholder_id=line.shareholder_id,
                distribution_id=line.id,
                amount=delta,
                note=note,
                created_by_id=actor.id,
            )
        )
    audit.record(
        db,
        action="shareholder_distribution.allocated",
        actor=actor,
        entity_type="shareholder",
        entity_id=line.shareholder_id,
        reason=note,
        changes={
            k: {"old": before[k], "new": v}
            for k, v in (("paid_out_amount", paid_out), ("reinvested_amount", reinvested))
            if before[k] != v
        },
        details={"distribution_id": line.id, "close_id": parent.id, "month": parent.month},
    )
    db.commit()
    db.refresh(line)
    return line


@dataclass
class HolderTotals:
    earned: Decimal = ZERO
    paid_out: Decimal = ZERO
    reinvested: Decimal = ZERO
    unallocated: Decimal = ZERO


def holder_totals(
    db: Session, *, upto: date | None = None, since: date | None = None
) -> dict[uuid.UUID, HolderTotals]:
    """Per shareholder, over live closes of months in [since, upto]."""
    stmt = (
        select(ShareholderDistribution)
        .join(
            MonthlyShareholderClose, MonthlyShareholderClose.id == ShareholderDistribution.close_id
        )
        .where(MonthlyShareholderClose.voided_at.is_(None))
    )
    if upto is not None:
        stmt = stmt.where(MonthlyShareholderClose.month <= upto)
    if since is not None:
        stmt = stmt.where(MonthlyShareholderClose.month >= since)
    out: dict[uuid.UUID, HolderTotals] = {}
    for d in db.scalars(stmt).all():
        t = out.setdefault(d.shareholder_id, HolderTotals())
        t.earned += d.distributable_amount
        t.paid_out += d.paid_out_amount or ZERO
        t.reinvested += d.reinvested_amount or ZERO
        if d.allocated_at is None:
            t.unallocated += d.distributable_amount
    return out


def reinvested_balances(db: Session) -> dict[uuid.UUID, Decimal]:
    """«إجمالي الرقم المستثمر», from the append-only ledger."""
    return {
        holder: Decimal(total)
        for holder, total in db.execute(
            select(
                ShareholderReinvestmentEntry.shareholder_id,
                func.sum(ShareholderReinvestmentEntry.amount),
            ).group_by(ShareholderReinvestmentEntry.shareholder_id)
        ).all()
    }
