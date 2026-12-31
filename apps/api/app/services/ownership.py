"""Profit terms, shareholders, pools and who owns what, all versioned by date.

Terms may start on any day. Ownership and pool membership start on the first
of a month, so a monthly close never spans two lists of owners. Nothing here
can change a month or week that is already closed.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, field_error
from app.models.cash import ShiftCloseout
from app.models.fleet import Vehicle
from app.models.profit import (
    MonthlyShareholderClose,
    OwnershipShare,
    OwnershipVersion,
    RevenueSource,
    Shareholder,
    VehiclePool,
    VehiclePoolMember,
    VehicleProfitTerms,
    WeeklyDriverClose,
    WeeklyDriverCloseLine,
)
from app.models.user import User
from app.services import audit, period_locks
from app.services.common import apply_changes

HUNDRED = Decimal("100")
ZERO = Decimal("0.00")


@dataclass(frozen=True)
class Unit:
    """What a month is closed for: a vehicle on its own, or a pool."""

    vehicle_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if (self.vehicle_id is None) == (self.pool_id is None):
            raise field_error("vehicle_id", "اختر مركبة أو مجموعة، واحدة فقط")

    @property
    def id(self) -> uuid.UUID:
        found = self.vehicle_id or self.pool_id
        assert found is not None  # noqa: S101 - __post_init__
        return found

    def where(self, model: Any) -> Any:
        if self.vehicle_id is not None:
            return model.vehicle_id == self.vehicle_id
        return model.pool_id == self.pool_id


def _current(model: Any, day: date) -> Any:
    return (model.effective_from <= day) & (func.coalesce(model.effective_to, day) >= day)


def _first_of_month(day: date, field: str) -> None:
    if day.day != 1:
        raise field_error(field, "يبدأ التغيير من أول يوم في الشهر", code="must_start_month")


def _day_before(day: date) -> date:
    return day - timedelta(days=1)


# --- Profit terms -----------------------------------------------------------------


def list_terms(db: Session, vehicle_id: uuid.UUID) -> list[VehicleProfitTerms]:
    return list(
        db.scalars(
            select(VehicleProfitTerms)
            .where(VehicleProfitTerms.vehicle_id == vehicle_id)
            .order_by(VehicleProfitTerms.effective_from.desc())
        ).all()
    )


def _lock_vehicle(db: Session, vehicle_id: uuid.UUID) -> None:
    period_locks.lock_unit(db, vehicle_id, exclusive=True)
    if db.scalar(select(Vehicle.id).where(Vehicle.id == vehicle_id)) is None:
        raise NotFoundError("المركبة غير موجودة")


def _ensure_not_closed(db: Session, vehicle_id: uuid.UUID, start: date) -> None:
    """Terms from `start` on would change figures already closed."""
    week = db.scalar(
        select(WeeklyDriverClose.id)
        .join(WeeklyDriverCloseLine, WeeklyDriverCloseLine.close_id == WeeklyDriverClose.id)
        .where(
            WeeklyDriverCloseLine.vehicle_id == vehicle_id,
            WeeklyDriverClose.voided_at.is_(None),
            WeeklyDriverClose.period_end >= start,
        )
        .limit(1)
    )
    if week is not None or period_locks.month_closed(db, vehicle_id, start, date.max):
        raise field_error(
            "effective_from", "توجد فترة مقفلة بعد هذا التاريخ؛ اختر تاريخًا بعدها", code="closed"
        )


def set_terms(
    db: Session,
    *,
    actor: User,
    vehicle_id: uuid.UUID,
    effective_from: date,
    driver_numerator: int,
    driver_denominator: int,
    revenue_source: RevenueSource,
    daily_target: Decimal | None,
) -> VehicleProfitTerms:
    """New terms from a date on; the previous ones end the day before."""
    _lock_vehicle(db, vehicle_id)
    _ensure_not_closed(db, vehicle_id, effective_from)
    latest = db.scalar(
        select(VehicleProfitTerms)
        .where(VehicleProfitTerms.vehicle_id == vehicle_id)
        .order_by(VehicleProfitTerms.effective_from.desc())
        .limit(1)
    )
    if latest is not None and latest.effective_from >= effective_from:
        raise field_error("effective_from", "يجب أن يكون بعد بداية الشروط الحالية", code="overlap")
    active = latest is not None and (
        latest.effective_to is None or latest.effective_to >= effective_from
    )
    before = latest.revenue_source if latest and active else RevenueSource.PLATFORM_STATEMENT
    if before is not revenue_source and _ride_hailing_since(db, vehicle_id, effective_from):
        # Their income was already booked under the other rule.
        raise field_error(
            "effective_from",
            "توجد تقفيلات نقل ذكي بعد هذا التاريخ سُجل إيرادها بالقاعدة السابقة؛ اختر تاريخًا بعدها",
            code="revenue_source_in_use",
        )
    if latest is not None and active:
        latest.effective_to = _day_before(effective_from)
        db.flush()
    terms = VehicleProfitTerms(
        vehicle_id=vehicle_id,
        driver_numerator=driver_numerator,
        driver_denominator=driver_denominator,
        revenue_source=revenue_source,
        daily_target=daily_target,
        effective_from=effective_from,
        created_by_id=actor.id,
    )
    db.add(terms)
    db.flush()
    audit.record(
        db,
        action="vehicle_profit_terms.set",
        actor=actor,
        entity_type="vehicle",
        entity_id=vehicle_id,
        details={
            "driver_ratio": f"{driver_numerator}/{driver_denominator}",
            "revenue_source": revenue_source.value,
            "daily_target": daily_target,
            "effective_from": effective_from,
        },
    )
    db.commit()
    return terms


def _ride_hailing_since(db: Session, vehicle_id: uuid.UUID, start: date) -> bool:
    return (
        db.scalar(
            select(ShiftCloseout.id)
            .where(
                ShiftCloseout.vehicle_id == vehicle_id,
                ShiftCloseout.voided_at.is_(None),
                ShiftCloseout.service_date >= start,
                ShiftCloseout.ride_hailing_amount > 0,
            )
            .limit(1)
        )
        is not None
    )


def end_terms(
    db: Session, *, actor: User, vehicle_id: uuid.UUID, last_day: date
) -> VehicleProfitTerms:
    """The vehicle leaves profit sharing after `last_day`."""
    _lock_vehicle(db, vehicle_id)
    _ensure_not_closed(db, vehicle_id, last_day + timedelta(days=1))
    terms = db.scalar(
        select(VehicleProfitTerms).where(
            VehicleProfitTerms.vehicle_id == vehicle_id,
            VehicleProfitTerms.effective_to.is_(None),
        )
    )
    if terms is None:
        raise NotFoundError("لا توجد شروط توزيع سارية لهذه المركبة")
    if last_day < terms.effective_from:
        raise field_error("last_day", "قبل بداية الشروط الحالية")
    if terms.revenue_source is RevenueSource.DRIVER_ENTERED and _ride_hailing_since(
        db, vehicle_id, last_day + timedelta(days=1)
    ):
        raise field_error("last_day", "توجد تقفيلات بعد هذا التاريخ سُجل إيرادها بالقاعدة الحالية")
    terms.effective_to = last_day
    audit.record(
        db,
        action="vehicle_profit_terms.ended",
        actor=actor,
        entity_type="vehicle",
        entity_id=vehicle_id,
        details={"last_day": last_day},
    )
    db.commit()
    return terms


# --- Shareholders and pools -------------------------------------------------------


def _save_named(db: Session, field: str, message: str) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        raise field_error(field, message, code="duplicate_name") from exc


def save_shareholder(
    db: Session, *, actor: User, fields: dict[str, Any], shareholder_id: uuid.UUID | None = None
) -> Shareholder:
    audited = ("full_name", "phone", "notes", "is_active")
    holder = Shareholder() if shareholder_id is None else db.get(Shareholder, shareholder_id)
    if holder is None:
        raise NotFoundError("المساهم غير موجود")
    if fields.get("is_active") is False and holder.id and _owns_now(db, holder.id):
        raise ConflictError("المساهم له نسبة سارية؛ عدّل الملكية أولًا", code="holds_shares")
    changes = apply_changes(holder, fields, audited)
    db.add(holder)
    _save_named(db, "full_name", "يوجد مساهم بنفس الاسم")
    audit.record(
        db,
        action="shareholder.created" if shareholder_id is None else "shareholder.updated",
        actor=actor,
        entity_type="shareholder",
        entity_id=holder.id,
        changes=changes,
    )
    db.commit()
    return holder


def _owns_now(db: Session, shareholder_id: uuid.UUID) -> bool:
    return (
        db.scalar(
            select(OwnershipShare.id)
            .join(OwnershipVersion, OwnershipVersion.id == OwnershipShare.version_id)
            .where(
                OwnershipShare.shareholder_id == shareholder_id,
                OwnershipVersion.effective_to.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def save_pool(
    db: Session, *, actor: User, fields: dict[str, Any], pool_id: uuid.UUID | None = None
) -> VehiclePool:
    pool = VehiclePool() if pool_id is None else db.get(VehiclePool, pool_id)
    if pool is None:
        raise NotFoundError("المجموعة غير موجودة")
    if (
        fields.get("is_active") is False
        and pool.id
        and db.scalar(
            select(VehiclePoolMember.id)
            .where(VehiclePoolMember.pool_id == pool.id, VehiclePoolMember.effective_to.is_(None))
            .limit(1)
        )
    ):
        raise ConflictError("أخرج المركبات من المجموعة أولًا", code="pool_has_vehicles")
    changes = apply_changes(pool, fields, ("name", "notes", "is_active"))
    db.add(pool)
    _save_named(db, "name", "توجد مجموعة بنفس الاسم")
    audit.record(
        db,
        action="vehicle_pool.created" if pool_id is None else "vehicle_pool.updated",
        actor=actor,
        entity_type="vehicle_pool",
        entity_id=pool.id,
        changes=changes,
    )
    db.commit()
    return pool


def members(db: Session, pool_id: uuid.UUID, month: date | None = None) -> list[VehiclePoolMember]:
    stmt = select(VehiclePoolMember).where(VehiclePoolMember.pool_id == pool_id)
    if month is not None:
        stmt = stmt.where(_current(VehiclePoolMember, month))
    return list(db.scalars(stmt.order_by(VehiclePoolMember.effective_from)).all())


def pool_of(db: Session, vehicle_id: uuid.UUID, month: date) -> uuid.UUID | None:
    return db.scalar(
        select(VehiclePoolMember.pool_id).where(
            VehiclePoolMember.vehicle_id == vehicle_id, _current(VehiclePoolMember, month)
        )
    )


def _ensure_unit_open(db: Session, unit: Unit, month: date, field: str) -> None:
    if db.scalar(
        select(MonthlyShareholderClose.id)
        .where(
            unit.where(MonthlyShareholderClose),
            MonthlyShareholderClose.voided_at.is_(None),
            MonthlyShareholderClose.month >= month,
        )
        .limit(1)
    ):
        raise field_error(field, "هذا الشهر أو شهر بعده مقفل بالفعل", code="closed")


def add_member(
    db: Session, *, actor: User, pool_id: uuid.UUID, vehicle_id: uuid.UUID, effective_from: date
) -> VehiclePoolMember:
    """«دمج»: the vehicle settles with the pool from this month on."""
    _first_of_month(effective_from, "effective_from")
    period_locks.lock_unit(db, pool_id, exclusive=True)
    _lock_vehicle(db, vehicle_id)
    pool = db.get(VehiclePool, pool_id)
    if pool is None or not pool.is_active:
        raise NotFoundError("المجموعة غير موجودة أو غير مفعلة")
    _ensure_unit_open(db, Unit(pool_id=pool_id), effective_from, "effective_from")
    _ensure_vehicle_month_open(db, vehicle_id, effective_from)
    member = VehiclePoolMember(
        pool_id=pool_id,
        vehicle_id=vehicle_id,
        effective_from=effective_from,
        created_by_id=actor.id,
    )
    db.add(member)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:
        raise field_error(
            "vehicle_id", "المركبة في مجموعة أخرى في هذه الفترة", code="already_pooled"
        ) from exc
    _audit_member(db, actor, member, "added", {"effective_from": effective_from})
    db.commit()
    return member


def _ensure_vehicle_month_open(db: Session, vehicle_id: uuid.UUID, month: date) -> None:
    if period_locks.month_closed(db, vehicle_id, month, date.max):
        raise field_error("effective_from", "شهر من هذه الأشهر مقفل للمركبة", code="closed")


def _audit_member(
    db: Session, actor: User, member: VehiclePoolMember, what: str, details: dict[str, Any]
) -> None:
    audit.record(
        db,
        action=f"vehicle_pool.vehicle_{what}",
        actor=actor,
        entity_type="vehicle_pool",
        entity_id=member.pool_id,
        details={"vehicle_id": member.vehicle_id, **details},
    )


def remove_member(
    db: Session, *, actor: User, pool_id: uuid.UUID, vehicle_id: uuid.UUID, from_month: date
) -> VehiclePoolMember:
    """The vehicle settles on its own again from `from_month`."""
    _first_of_month(from_month, "from_month")
    period_locks.lock_unit(db, pool_id, exclusive=True)
    _lock_vehicle(db, vehicle_id)
    _ensure_unit_open(db, Unit(pool_id=pool_id), from_month, "from_month")
    member = db.scalar(
        select(VehiclePoolMember).where(
            VehiclePoolMember.pool_id == pool_id,
            VehiclePoolMember.vehicle_id == vehicle_id,
            VehiclePoolMember.effective_to.is_(None),
        )
    )
    if member is None:
        raise NotFoundError("المركبة ليست في هذه المجموعة")
    if from_month <= member.effective_from:
        raise field_error("from_month", "يجب أن يكون بعد شهر الانضمام")
    member.effective_to = _day_before(from_month)
    _audit_member(db, actor, member, "removed", {"from_month": from_month})
    db.commit()
    return member


# --- Ownership --------------------------------------------------------------------


def ownership_in(db: Session, unit: Unit, month: date) -> OwnershipVersion | None:
    return db.scalar(
        select(OwnershipVersion).where(
            unit.where(OwnershipVersion), _current(OwnershipVersion, month)
        )
    )


def versions(db: Session, unit: Unit) -> list[OwnershipVersion]:
    return list(
        db.scalars(
            select(OwnershipVersion)
            .where(unit.where(OwnershipVersion))
            .order_by(OwnershipVersion.effective_from.desc())
        ).all()
    )


def set_ownership(
    db: Session,
    *,
    actor: User,
    unit: Unit,
    effective_from: date,
    management_fee_percent: Decimal,
    shares: Sequence[tuple[uuid.UUID, Decimal]],
) -> OwnershipVersion:
    """Replace the owners from a month on. The percentages must total 100.00."""
    _first_of_month(effective_from, "effective_from")
    if len({holder for holder, _ in shares}) != len(shares):
        raise field_error("shares", "المساهم مكرر", code="duplicate_shareholder")
    total = sum((p for _, p in shares), Decimal(0))
    if total != HUNDRED:
        raise field_error(
            "shares", f"مجموع النسب {total}%، ويجب أن يساوي 100.00%", code="shares_total"
        )
    period_locks.lock_unit(db, unit.id, exclusive=True)
    if db.get(Vehicle if unit.vehicle_id else VehiclePool, unit.id) is None:
        raise NotFoundError("المركبة أو المجموعة غير موجودة")
    active = set(
        db.scalars(
            select(Shareholder.id).where(
                Shareholder.id.in_([h for h, _ in shares]), Shareholder.is_active
            )
        ).all()
    )
    if len(active) != len(shares):
        raise field_error("shares", "مساهم غير موجود أو غير مفعل")
    _ensure_unit_open(db, unit, effective_from, "effective_from")
    history = versions(db, unit)
    latest = history[0] if history else None
    if latest is not None and latest.effective_from > effective_from:
        raise field_error("effective_from", "توجد ملكية مسجلة تبدأ بعد هذا الشهر", code="overlap")
    before = _describe(latest)
    if latest is not None and latest.effective_from == effective_from:
        # Not used by any close yet: corrected in place, the old list stays in the audit.
        version = latest
        version.shares.clear()
        db.flush()
    else:
        if latest is not None:
            latest.effective_to = _day_before(effective_from)
            db.flush()
        version = OwnershipVersion(
            vehicle_id=unit.vehicle_id,
            pool_id=unit.pool_id,
            effective_from=effective_from,
            created_by_id=actor.id,
        )
        db.add(version)
    version.management_fee_percent = management_fee_percent
    version.shares.extend(
        OwnershipShare(shareholder_id=holder, percentage=p, position=n)
        for n, (holder, p) in enumerate(shares)
    )
    db.flush()
    audit.record(
        db,
        action="ownership.set",
        actor=actor,
        entity_type="vehicle" if unit.vehicle_id else "vehicle_pool",
        entity_id=unit.id,
        changes={"ownership": {"old": before, "new": _describe(version)}},
        details={"effective_from": effective_from},
    )
    db.commit()
    db.refresh(version)
    return version


def _describe(version: OwnershipVersion | None) -> dict[str, Any] | None:
    if version is None:
        return None
    return {
        "effective_from": version.effective_from,
        "management_fee_percent": version.management_fee_percent,
        "shares": {str(s.shareholder_id): s.percentage for s in version.shares},
    }


def outstanding_loss(db: Session, unit: Unit) -> Decimal:
    """The loss the unit's latest closed month left behind."""
    return (
        db.scalar(
            select(MonthlyShareholderClose.loss_carried_forward)
            .where(unit.where(MonthlyShareholderClose), MonthlyShareholderClose.voided_at.is_(None))
            .order_by(MonthlyShareholderClose.month.desc())
            .limit(1)
        )
        or ZERO
    )
