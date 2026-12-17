"""Partners and the split of each period's net income (the partners' sheet).

Order of the split, per vehicle and period, from APPROVED records only
(profitability.net_figures):

1. revenue (net of platform fees) - fuel - other expenses = net after expenses
2. - driver share (version %, never below zero)            = net profit
3. - maintenance (maintenance records, maintenance expenses, oil) = net income
4. - direct vehicle stakes (a partner's % of that vehicle)  = to the pool

The pool (all vehicles) pays the management fee (version %, only when the
pool is positive): fixed monthly amounts first, in the first part of each
calendar month, then the rest of the fee to the version's remainder
partner. What is left is split by pool stakes.

A month is cut where a new ownership version starts, so each part uses the
rates in force (the sheet's «LAST SEP» row). Nothing is estimated: records
waiting for review are counted and reported, never included.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, ValidationFailed, field_error
from app.core.time import utcnow
from app.models.fleet import Vehicle
from app.models.partners import ManagementFixedFee, OwnershipStake, OwnershipVersion, Partner
from app.models.user import User
from app.schemas.partners import OwnershipVersionCreate, PartnerCreate, PartnerUpdate
from app.services import audit, profitability
from app.services import finance_common as fc

ZERO = Decimal("0")
HUNDRED = Decimal("100")
TOLERANCE = Decimal("0.01")
MAX_MONTHS = 24


# ---- partners -------------------------------------------------------------------


def list_partners(db: Session) -> list[Partner]:
    return list(db.scalars(select(Partner).order_by(Partner.is_active.desc(), Partner.name)))


def get_partner(db: Session, partner_id: uuid.UUID) -> Partner:
    partner = db.get(Partner, partner_id)
    if partner is None:
        raise NotFoundError("الشريك غير موجود")
    return partner


def _unique_name(db: Session, name: str, exclude: uuid.UUID | None = None) -> None:
    other = db.scalar(select(Partner).where(Partner.name == name))
    if other is not None and other.id != exclude:
        raise field_error("name", "يوجد شريك بنفس الاسم", code="duplicate_name")


def create_partner(db: Session, *, actor: User, data: PartnerCreate) -> Partner:
    _unique_name(db, data.name)
    partner = Partner(name=data.name, notes=data.notes)
    db.add(partner)
    db.flush()
    audit.record(
        db,
        action="partner.created",
        actor=actor,
        entity_type="partner",
        entity_id=partner.id,
        changes=audit.diff({}, audit.snapshot(partner, ("name", "notes", "is_active"))),
    )
    db.commit()
    return partner


def update_partner(
    db: Session, *, actor: User, partner_id: uuid.UUID, data: PartnerUpdate
) -> Partner:
    partner = get_partner(db, partner_id)
    fields = ("name", "notes", "is_active")
    before = audit.snapshot(partner, fields)
    values = data.model_dump(exclude_unset=True)
    if values.get("name"):
        _unique_name(db, values["name"], exclude=partner.id)
    for key, value in values.items():
        if value is None and key in ("name", "is_active"):
            continue
        setattr(partner, key, value)
    changes = audit.diff(before, audit.snapshot(partner, fields))
    if changes:
        audit.record(
            db,
            action="partner.updated",
            actor=actor,
            entity_type="partner",
            entity_id=partner.id,
            changes=changes,
        )
    db.commit()
    return partner


# ---- ownership versions ---------------------------------------------------------------


def list_versions(db: Session) -> list[OwnershipVersion]:
    return list(
        db.scalars(select(OwnershipVersion).order_by(OwnershipVersion.effective_from.desc()))
    )


def get_version(db: Session, version_id: uuid.UUID) -> OwnershipVersion:
    version = db.get(OwnershipVersion, version_id)
    if version is None:
        raise NotFoundError("نسخة النسب غير موجودة")
    return version


def _check_version(db: Session, data: OwnershipVersionCreate) -> None:
    partner_ids = {s.partner_id for s in data.stakes} | {f.partner_id for f in data.fixed_fees}
    if data.fee_remainder_partner_id:
        partner_ids.add(data.fee_remainder_partner_id)
    found = {p.id: p for p in db.scalars(select(Partner).where(Partner.id.in_(partner_ids)))}
    if len(found) != len(partner_ids):
        raise field_error("stakes", "شريك غير موجود")
    if any(not p.is_active for p in found.values()):
        raise field_error("stakes", "لا يمكن إضافة شريك موقوف", code="partner_inactive")
    vehicle_ids = {s.vehicle_id for s in data.stakes if s.vehicle_id}
    if vehicle_ids:
        known = set(db.scalars(select(Vehicle.id).where(Vehicle.id.in_(vehicle_ids))))
        if known != vehicle_ids:
            raise field_error("stakes", "مركبة غير موجودة")
    keys = [(s.partner_id, s.vehicle_id) for s in data.stakes]
    if len(keys) != len(set(keys)):
        raise field_error("stakes", "الشريك مكرر في نفس الحصة", code="duplicate_stake")
    if len({f.partner_id for f in data.fixed_fees}) != len(data.fixed_fees):
        raise field_error("fixed_fees", "الشريك مكرر في الرسوم الثابتة", code="duplicate_fee")

    pool = sum((s.percent for s in data.stakes if s.vehicle_id is None), ZERO)
    if abs(pool - HUNDRED) > TOLERANCE:
        raise field_error(
            "stakes",
            f"مجموع نسب الشركاء في الحصيلة يجب أن يكون 100% (الحالي {pool}%)",
            code="pool_not_100",
        )
    direct: dict[uuid.UUID, Decimal] = defaultdict(lambda: ZERO)
    for s in data.stakes:
        if s.vehicle_id:
            direct[s.vehicle_id] += s.percent
    if any(total > HUNDRED for total in direct.values()):
        raise field_error("stakes", "الحصص المباشرة في مركبة تتجاوز 100%", code="direct_over_100")


def create_version(db: Session, *, actor: User, data: OwnershipVersionCreate) -> OwnershipVersion:
    _check_version(db, data)
    taken = db.scalar(
        select(OwnershipVersion.id).where(
            OwnershipVersion.effective_from == data.effective_from,
            OwnershipVersion.voided_at.is_(None),
        )
    )
    if taken is not None:
        raise ConflictError(
            "توجد نسخة نسب سارية من نفس التاريخ؛ ألغها أولًا", code="version_date_taken"
        )
    version = OwnershipVersion(
        effective_from=data.effective_from,
        driver_share_percent=data.driver_share_percent,
        management_fee_percent=data.management_fee_percent,
        fee_remainder_partner_id=data.fee_remainder_partner_id,
        notes=data.notes,
        created_by_id=actor.id,
    )
    db.add(version)
    db.flush()
    for s in data.stakes:
        db.add(OwnershipStake(version_id=version.id, **s.model_dump()))
    for f in data.fixed_fees:
        db.add(ManagementFixedFee(version_id=version.id, **f.model_dump()))
    audit.record(
        db,
        action="ownership_version.created",
        actor=actor,
        entity_type="ownership_version",
        entity_id=version.id,
        details=data.model_dump(mode="json"),
    )
    db.commit()
    db.refresh(version)
    return version


def void_version(
    db: Session, *, actor: User, version_id: uuid.UUID, reason: str
) -> OwnershipVersion:
    version = get_version(db, version_id)
    if version.voided_at is not None:
        raise ConflictError("النسخة ملغاة بالفعل", code="already_voided")
    version.voided_at = utcnow()
    version.void_reason = reason
    audit.record(
        db,
        action="ownership_version.voided",
        actor=actor,
        entity_type="ownership_version",
        entity_id=version.id,
        reason=reason,
    )
    db.commit()
    return version


# ---- distribution ---------------------------------------------------------------------


def _month_end(day: date) -> date:
    nxt = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(days=1)


def periods(date_from: date, date_to: date, starts: list[date]) -> list[tuple[date, date]]:
    """Calendar months in the range, cut where a version starts inside one."""
    out: list[tuple[date, date]] = []
    cursor = date_from
    while cursor <= date_to:
        end = min(_month_end(cursor), date_to)
        cuts = sorted(d for d in starts if cursor < d <= end)
        for cut in cuts:
            out.append((cursor, cut - timedelta(days=1)))
            cursor = cut
        out.append((cursor, end))
        cursor = end + timedelta(days=1)
    return out


def _ref(obj: Partner | Vehicle) -> dict[str, Any]:
    name = obj.name if isinstance(obj, Partner) else obj.plate_number
    return {"id": obj.id, "name": name}


def _share(partner: Partner, amount: Decimal, percent: Decimal | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"partner": _ref(partner), "amount": fc.money(amount)}
    if percent is not None:
        out["percent"] = percent
    return out


class _Ledger:
    """What each partner receives over the whole range."""

    KEYS = ("dividends", "direct", "management_fee")

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, dict[str, Any]] = {}

    def credit(self, partner: Partner, key: str, amount: Decimal) -> None:
        row = self.rows.setdefault(
            partner.id, {"partner": _ref(partner)} | dict.fromkeys(self.KEYS, ZERO)
        )
        row[key] += amount

    def result(self) -> list[dict[str, Any]]:
        out = []
        for row in sorted(self.rows.values(), key=lambda r: r["partner"]["name"]):
            total = sum((row[k] for k in self.KEYS), ZERO)
            out.append(
                {"partner": row["partner"]}
                | {k: fc.money(row[k]) for k in self.KEYS}
                | {"total": fc.money(total)}
            )
        return out


def _vehicle_row(
    vehicle: Vehicle,
    f: profitability.NetFigures,
    version: OwnershipVersion | None,
    ledger: _Ledger,
) -> dict[str, Any]:
    driver_pct = version.driver_share_percent if version else ZERO
    net_after = f.net_after_expenses
    driver_share = max(ZERO, net_after) * driver_pct / HUNDRED
    net_income = net_after - driver_share - f.maintenance
    direct = []
    for s in version.stakes if version else []:
        if s.vehicle_id == vehicle.id:
            amount = fc.money(net_income * s.percent / HUNDRED)
            direct.append(_share(s.partner, amount, s.percent))
            ledger.credit(s.partner, "direct", amount)
    return {
        "vehicle": _ref(vehicle),
        "revenue": f.revenue,
        "fuel": f.fuel,
        "other_expenses": f.other_expenses,
        "net_after_expenses": net_after,
        "driver_share": driver_share,
        "net_profit": net_after - driver_share,
        "maintenance": f.maintenance,
        "net_income": net_income,
        "to_pool": net_income - sum((d["amount"] for d in direct), ZERO),
        "direct": direct,
        "pending": f.pending,
    }


def _split_pool(
    version: OwnershipVersion, pool: Decimal, first_of_month: bool, ledger: _Ledger
) -> dict[str, Any]:
    fee = pool * version.management_fee_percent / HUNDRED if pool > 0 else ZERO
    left = fee
    fixed = []
    if first_of_month:  # fixed amounts once per calendar month
        for ff in version.fixed_fees:
            paid = min(ff.monthly_amount, left)
            left -= paid
            fixed.append(_share(ff.partner, paid))
            ledger.credit(ff.partner, "management_fee", paid)
    remainder = None
    if version.fee_remainder_partner is not None:
        remainder = _share(version.fee_remainder_partner, left)
        ledger.credit(version.fee_remainder_partner, "management_fee", left)
    distributable = pool - fee
    pool_stakes = [s for s in version.stakes if s.vehicle_id is None]
    pool_pct = sum((s.percent for s in pool_stakes), ZERO)
    partners = []
    for s in pool_stakes:
        amount = distributable * s.percent / pool_pct if pool_pct else ZERO
        partners.append(_share(s.partner, amount, s.percent))
        ledger.credit(s.partner, "dividends", amount)
    return {
        "management_fee": fee,
        "fixed_fees": fixed,
        "fee_remainder": remainder,
        "unassigned_fee": left if remainder is None else ZERO,
        "distributable": distributable,
        "partners": partners,
    }


MONEY_KEYS = (
    "revenue",
    "fuel",
    "other_expenses",
    "net_after_expenses",
    "driver_share",
    "net_profit",
    "maintenance",
    "net_income",
    "to_pool",
)


def _period(
    db: Session,
    start: date,
    end: date,
    version: OwnershipVersion | None,
    vehicles: dict[uuid.UUID, Vehicle],
    ledger: _Ledger,
) -> dict[str, Any]:
    figures = profitability.net_figures(db, start, end)
    empty = profitability.NetFigures(ZERO, ZERO, ZERO, ZERO, 0)
    ids = set(figures) | {s.vehicle_id for s in (version.stakes if version else []) if s.vehicle_id}
    rows = [
        _vehicle_row(vehicles[v], figures.get(v, empty), version, ledger)
        for v in sorted(ids, key=lambda i: vehicles[i].plate_number)
    ]
    pool = sum((r["to_pool"] for r in rows), ZERO)
    warnings = []
    pending = sum(r["pending"] for r in rows)
    if pending:
        warnings.append(f"{pending} سجل بانتظار المراجعة لم يدخل في الأرقام")
    split: dict[str, Any] = {
        "management_fee": ZERO,
        "fixed_fees": [],
        "fee_remainder": None,
        "unassigned_fee": ZERO,
        "distributable": pool,
        "partners": [],
    }
    if version is None:
        warnings.append("لا توجد نسب ملكية سارية لهذه الفترة؛ لم يُوزَّع شيء")
    else:
        split = _split_pool(version, pool, start.day == 1, ledger)
        if split["unassigned_fee"] > 0:
            warnings.append("باقي رسوم الإدارة غير مخصص لشريك")
    return {
        "start": start,
        "end": end,
        "version_id": version.id if version else None,
        "version_effective_from": version.effective_from if version else None,
        "driver_share_percent": version.driver_share_percent if version else None,
        "management_fee_percent": version.management_fee_percent if version else None,
        "vehicles": rows,
        "pool": pool,
        **split,
        "warnings": warnings,
    }


def _round(period: dict[str, Any]) -> dict[str, Any]:
    for row in period["vehicles"]:
        for key in MONEY_KEYS:
            row[key] = fc.money(row[key])
    for key in ("pool", "management_fee", "unassigned_fee", "distributable"):
        period[key] = fc.money(period[key])
    return period


def distribution(db: Session, date_from: date, date_to: date) -> dict[str, Any]:
    if date_to < date_from:
        raise ValidationFailed("تاريخ النهاية قبل البداية")
    if (date_to.year - date_from.year) * 12 + date_to.month - date_from.month >= MAX_MONTHS:
        raise ValidationFailed(f"الفترة أطول من {MAX_MONTHS} شهرًا")
    versions = list(
        db.scalars(
            select(OwnershipVersion)
            .where(OwnershipVersion.voided_at.is_(None))
            .order_by(OwnershipVersion.effective_from)
        )
    )
    vehicles = {v.id: v for v in db.scalars(select(Vehicle))}
    ledger = _Ledger()
    out = []
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for start, end in periods(date_from, date_to, [v.effective_from for v in versions]):
        version = next((v for v in reversed(versions) if v.effective_from <= start), None)
        period = _period(db, start, end, version, vehicles, ledger)
        for row in period["vehicles"]:
            for key in MONEY_KEYS:
                totals[key] += row[key]
        for key in ("pool", "management_fee", "distributable"):
            totals[key] += period[key]
        out.append(_round(period))
    return {
        "date_from": date_from,
        "date_to": date_to,
        "periods": out,
        "partners": ledger.result(),
        "totals": {k: fc.money(v) for k, v in totals.items()},
    }
