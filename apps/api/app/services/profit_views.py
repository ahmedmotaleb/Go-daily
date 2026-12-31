"""Read models for profit sharing: closed periods from their snapshot, others live."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import local_today
from app.models.attachment import Attachment, AttachmentOwner
from app.models.cash import ShiftCloseout
from app.models.driver import Driver
from app.models.finance import Expense, ExpenseScope, FuelTransaction, RecordStatus
from app.models.maintenance import MaintenanceRecord
from app.models.profit import (
    MonthlyShareholderClose,
    Shareholder,
    ShareholderDistribution,
    ShareholderReinvestmentEntry,
    VehicleDayLog,
    WeeklyDriverClose,
)
from app.schemas.finance import Ref, UserRef
from app.schemas.profit import (
    DayDriverOut,
    DayFiguresOut,
    DayLogDetail,
    DayLogOut,
    DayRecordOut,
    DistributionOut,
    HolderSummaryOut,
    IssueOut,
    MonthOut,
    ReinvestmentEntryOut,
    ReinvestmentSummaryOut,
    WaitingShiftOut,
    WeekOut,
)
from app.services import day_logs, driver_ledger, monthly_closes, profit_data, weekly_closes
from app.services import finance_common as fc
from app.services.monthly_closes import HolderTotals, MonthPreview
from app.services.ownership import Unit
from app.services.profit_data import Item, Kind
from app.services.weekly_closes import WeekPreview

ZERO = Decimal("0.00")
KIND_SCOPE = {
    Kind.SHARED: ExpenseScope.SHARED_OPERATING,
    Kind.OWNER: ExpenseScope.OWNER_MAINTENANCE,
    Kind.DRIVER: ExpenseScope.DRIVER_ONLY,
}
ATTACHMENT_OWNERS = {
    "fuel": AttachmentOwner.FUEL_TRANSACTION,
    "expense": AttachmentOwner.EXPENSE,
    "maintenance": AttachmentOwner.MAINTENANCE_RECORD,
}


# --- Days -----------------------------------------------------------------------------


def _figures(items: Sequence[Item]) -> dict[str, Decimal]:
    f = day_logs.figures(items)
    return {name: fc.money(getattr(f, name)) for name in DayFiguresOut.model_fields}


def _names(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, Ref]:
    rows = db.execute(select(Driver.id, Driver.full_name).where(Driver.id.in_(ids))).all()
    return {i: Ref(id=i, name=name) for i, name in rows}


def day_log_outs(db: Session, logs: Sequence[VehicleDayLog]) -> list[DayLogOut]:
    if not logs:
        return []
    data = profit_data.load(
        db,
        min(g.service_date for g in logs),
        max(g.service_date for g in logs),
        {g.vehicle_id for g in logs},
    )
    by_day: dict[tuple[uuid.UUID, date], list[Item]] = defaultdict(list)
    for i in data.items:
        by_day[(i.vehicle_id, i.day)].append(i)
    drivers = _names(db, {d for seen in data.drivers.values() for d in seen})
    return [
        _day_log_out(g, by_day[(g.vehicle_id, g.service_date)], data.drivers, drivers) for g in logs
    ]


def _day_log_out(
    log: VehicleDayLog,
    items: list[Item],
    seen: dict[tuple[uuid.UUID, date], set[uuid.UUID]],
    names: dict[uuid.UUID, Ref],
) -> DayLogOut:
    reviewer = log.reviewed_by
    ids = seen.get((log.vehicle_id, log.service_date), set())
    return DayLogOut(
        **_figures(items),
        id=log.id,
        vehicle=Ref(id=log.vehicle.id, name=log.vehicle.internal_code),
        drivers=sorted((names[i] for i in ids), key=lambda r: r.name),
        service_date=log.service_date,
        day_status=log.day_status,
        status=log.status,
        target_amount=log.target_amount,
        submitted_at=log.submitted_at,
        reviewed_by=UserRef(id=reviewer.id, full_name=reviewer.full_name) if reviewer else None,
        reviewed_at=log.reviewed_at,
        review_note=log.review_note,
        pending_records=sum(i.status is RecordStatus.SUBMITTED for i in items),
    )


def day_log_detail(db: Session, log: VehicleDayLog) -> DayLogDetail:
    data = day_logs.day_data(db, log)
    key = (log.vehicle_id, log.service_date)
    names = _names(
        db, data.drivers.get(key, set()) | {i.driver_id for i in data.items if i.driver_id}
    )
    base = _day_log_out(log, data.items, data.drivers, names)
    photos = _photos(db, data.items)
    categories: dict[uuid.UUID, uuid.UUID] = {
        row[0]: row[1]
        for row in db.execute(
            select(Expense.id, Expense.category_id).where(
                Expense.id.in_([i.record_id for i in data.items if i.record == "expense"])
            )
        ).all()
    }
    groups: dict[uuid.UUID | None, list[Item]] = defaultdict(list)
    for i in data.items:
        if i.kind is not Kind.OWNER:
            groups[i.driver_id].append(i)
    return DayLogDetail(
        **base.model_dump(),
        records=[
            DayRecordOut(
                record=i.record,
                record_id=i.record_id,
                kind=i.kind.value,
                scope=KIND_SCOPE.get(i.kind),
                category_id=categories.get(i.record_id),
                label=i.label,
                amount=fc.money(i.amount),
                driver=names.get(i.driver_id) if i.driver_id else None,
                status=i.status,
                paid_by=i.paid_by.value if i.paid_by else None,
                notes=i.notes,
                spread=i.spread,
                attachment_ids=photos.get(i.record_id, []),
            )
            for i in data.items
        ],
        by_driver=[
            DayDriverOut(**_figures(items), driver=names.get(d) if d else None)
            for d, items in groups.items()
        ],
        closeout_ids=list(
            db.scalars(
                select(ShiftCloseout.id).where(
                    ShiftCloseout.vehicle_id == log.vehicle_id,
                    ShiftCloseout.service_date == log.service_date,
                    ShiftCloseout.voided_at.is_(None),
                )
            ).all()
        ),
        waiting_shifts=[
            WaitingShiftOut(shift_id=shift_id, driver=names[driver_id])
            for _, driver_id, _, shift_id in data.waiting
        ],
    )


def _originals(db: Session, items: Sequence[Item]) -> dict[uuid.UUID, uuid.UUID]:
    """Every record behind these items, corrected ones included -> the item's record.

    A receipt photo stays on the record it was sent with; a correction must
    not hide it from the reviewer.
    """
    out = {i.record_id: i.record_id for i in items}
    for model in (FuelTransaction, Expense, MaintenanceRecord):
        step = dict(out)
        for _ in range(10):  # correction chains are short; bounded for safety
            rows = db.execute(
                select(model.id, model.corrects_id).where(
                    model.id.in_(list(step)), model.corrects_id.is_not(None)
                )
            ).all()
            step = {old: step[new] for new, old in rows if old is not None}
            if not step:
                break
            out.update(step)
    return out


def _photos(db: Session, items: Sequence[Item]) -> dict[uuid.UUID, list[uuid.UUID]]:
    out: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    owners = _originals(db, items)
    for owner_id, attachment_id in db.execute(
        select(Attachment.owner_id, Attachment.id)
        .where(
            Attachment.owner_id.in_(list(owners)),
            Attachment.owner_type.in_(ATTACHMENT_OWNERS.values()),
            Attachment.deleted_at.is_(None),
        )
        .order_by(Attachment.created_at)
    ).all():
        out[owners[owner_id]].append(attachment_id)
    return out


# --- Weeks ----------------------------------------------------------------------------


def _issues(rows: Sequence[dict[str, Any]]) -> list[IssueOut]:
    return [IssueOut(**r) for r in rows]


def closed_week(db: Session, c: WeeklyDriverClose) -> WeekOut:
    return WeekOut(
        close_id=c.id,
        driver=Ref(id=c.driver_id, name=c.driver.full_name),
        period_start=c.period_start,
        period_end=c.period_end,
        gross_revenue=c.gross_revenue,
        shared_expenses=c.shared_expenses,
        operating_remainder=c.operating_remainder,
        driver_share=c.driver_share,
        company_share=c.company_share,
        driver_charges=c.driver_charges,
        self_paid_charges=Decimal(c.snapshot["self_paid_charges"]),
        net_amount=c.net_amount,
        paid_amount=c.paid_amount,
        paid_on=c.paid_on,
        ledger_balance=driver_ledger.balance(db, c.driver_id),
        closed_at=c.closed_at,
        voided_at=c.voided_at,
        void_reason=c.void_reason,
        can_close=False,
        issues=[],
        days=c.snapshot["days"],
        charges=c.snapshot["charges"],
        shares=c.snapshot["shares"],
    )


def open_week(db: Session, w: WeekPreview) -> WeekOut:
    return WeekOut(
        close_id=None,
        driver=Ref(id=w.driver.id, name=w.driver.full_name),
        period_start=w.period_start,
        period_end=w.period_end,
        gross_revenue=w.gross_revenue,
        shared_expenses=w.shared_expenses,
        operating_remainder=w.operating_remainder,
        driver_share=w.driver_share,
        company_share=w.company_share,
        driver_charges=w.driver_charges,
        self_paid_charges=w.self_paid_charges,
        net_amount=w.net_amount,
        paid_amount=ZERO,
        paid_on=None,
        ledger_balance=driver_ledger.balance(db, w.driver.id),
        closed_at=None,
        voided_at=None,
        void_reason=None,
        can_close=not w.issues and w.period_end < local_today(),
        issues=_issues(w.issues),
        days=w.days,
        charges=[weekly_closes.charge_row(i, w.vehicles) for i in w.charges],
        shares=[weekly_closes.share_row(s, w.vehicles) for s in w.shares],
    )


def weeks(db: Session, start: date) -> list[WeekOut]:
    """Every driver's week: the closed ones as closed, the others as they stand."""
    previews = weekly_closes.week_previews(db, start)
    closed = {
        c.driver_id: c
        for c in db.scalars(
            select(WeeklyDriverClose).where(
                WeeklyDriverClose.period_start == start, WeeklyDriverClose.voided_at.is_(None)
            )
        ).all()
    }
    rows = [closed_week(db, c) for c in closed.values()]
    rows += [open_week(db, w) for w in previews if w.driver.id not in closed]
    return sorted(rows, key=lambda r: r.driver.name)


# --- Months ---------------------------------------------------------------------------


def closed_month(c: MonthlyShareholderClose) -> MonthOut:
    return MonthOut(
        close_id=c.id,
        vehicle_id=c.vehicle_id,
        pool_id=c.pool_id,
        unit_name=c.snapshot["unit"],
        month=c.month,
        gross_revenue=c.gross_revenue,
        shared_expenses=c.shared_expenses,
        operating_remainder=c.operating_remainder,
        driver_share=c.driver_share,
        company_gross_share=c.company_gross_share,
        owner_maintenance=c.owner_maintenance,
        net_profit=c.net_profit,
        loss_brought_forward=c.loss_brought_forward,
        management_fee_percent=c.management_fee_percent,
        management_fee=c.management_fee,
        distributable_profit=c.distributable_profit,
        loss_carried_forward=c.loss_carried_forward,
        vehicles=c.snapshot["vehicles"],
        maintenance=c.snapshot["owner_maintenance"],
        distributions=[
            distribution_out(d) for d in sorted(c.distributions, key=lambda d: d.position)
        ],
        closed_at=c.closed_at,
        voided_at=c.voided_at,
        void_reason=c.void_reason,
        can_close=False,
        issues=[],
    )


def distribution_out(d: ShareholderDistribution) -> DistributionOut:
    return DistributionOut(
        id=d.id,
        shareholder=Ref(id=d.shareholder_id, name=d.shareholder.full_name),
        percentage=d.percentage,
        distributable_amount=d.distributable_amount,
        paid_out_amount=d.paid_out_amount,
        reinvested_amount=d.reinvested_amount,
        note=d.allocation_note,
        allocated_at=d.allocated_at,
    )


def open_month(p: MonthPreview) -> MonthOut:
    r = p.result
    return MonthOut(
        close_id=None,
        vehicle_id=p.unit.vehicle_id,
        pool_id=p.unit.pool_id,
        unit_name=p.unit_name,
        month=p.month,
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
        vehicles=[{**v.__dict__, "operating_remainder": v.operating_remainder} for v in p.vehicles],
        maintenance=p.maintenance,
        distributions=[
            DistributionOut(
                id=None,
                shareholder=Ref(id=holder, name=name),
                percentage=percentage,
                distributable_amount=amount,
                paid_out_amount=None,
                reinvested_amount=None,
                note=None,
                allocated_at=None,
            )
            for holder, name, percentage, amount in p.distribution
        ],
        closed_at=None,
        voided_at=None,
        void_reason=None,
        can_close=not p.issues and monthly_closes.month_end(p.month) < local_today(),
        issues=_issues(p.issues),
    )


def month_of(db: Session, unit: Unit, month: date) -> MonthOut:
    live = monthly_closes.live_close(db, unit, month)
    return closed_month(live) if live else open_month(monthly_closes.preview(db, unit, month))


def months(db: Session, month: date) -> list[MonthOut]:
    """Every pool and standalone vehicle of a month, closed or as it stands."""
    closed = db.scalars(
        select(MonthlyShareholderClose).where(
            MonthlyShareholderClose.month == month, MonthlyShareholderClose.voided_at.is_(None)
        )
    ).all()
    done = {(c.vehicle_id, c.pool_id) for c in closed}
    rows = [closed_month(c) for c in closed]
    rows += [
        open_month(monthly_closes.preview(db, unit, month))
        for unit in monthly_closes.units_in(db, month)
        if (unit.vehicle_id, unit.pool_id) not in done
    ]
    return sorted(rows, key=lambda r: (r.pool_id is None, r.unit_name))


# --- Reinvestment -----------------------------------------------------------------------


def reinvestment_summary(db: Session, month: date) -> ReinvestmentSummaryOut:
    """Reinvested this month, paid out in all, and the cumulative invested total."""
    current = monthly_closes.holder_totals(db, since=month, upto=month)
    all_time = monthly_closes.holder_totals(db)
    invested = monthly_closes.reinvested_balances(db)
    holders = db.scalars(select(Shareholder).order_by(Shareholder.full_name)).all()
    rows = []
    for h in holders:
        now, ever = current.get(h.id, HolderTotals()), all_time.get(h.id, HolderTotals())
        if not h.is_active and h.id not in all_time:
            continue
        rows.append(
            HolderSummaryOut(
                shareholder=Ref(id=h.id, name=h.full_name),
                month_distributable=now.earned,
                month_paid_out=now.paid_out,
                month_reinvested=now.reinvested,
                month_unallocated=now.unallocated,
                total_paid_out=ever.paid_out,
                total_reinvested=invested.get(h.id, ZERO),
            )
        )
    names = [n for n in HolderSummaryOut.model_fields if n != "shareholder"]
    totals = {n: sum((getattr(r, n) for r in rows), ZERO) for n in names}
    return ReinvestmentSummaryOut(month=month, shareholders=rows, **totals)


def reinvestment_ledger(db: Session, shareholder_id: uuid.UUID) -> list[ReinvestmentEntryOut]:
    """Oldest first, with the running invested total."""
    balance = ZERO
    out = []
    for entry, close in db.execute(
        select(ShareholderReinvestmentEntry, MonthlyShareholderClose)
        .join(
            ShareholderDistribution,
            ShareholderDistribution.id == ShareholderReinvestmentEntry.distribution_id,
        )
        .join(
            MonthlyShareholderClose, MonthlyShareholderClose.id == ShareholderDistribution.close_id
        )
        .where(ShareholderReinvestmentEntry.shareholder_id == shareholder_id)
        .order_by(ShareholderReinvestmentEntry.created_at, ShareholderReinvestmentEntry.id)
    ).all():
        balance += entry.amount
        out.append(
            ReinvestmentEntryOut(
                id=entry.id,
                month=close.month,
                unit_name=close.snapshot["unit"],
                amount=entry.amount,
                balance=balance,
                note=entry.note,
                created_at=entry.created_at,
            )
        )
    return out


__all__ = [
    "closed_month",
    "closed_week",
    "day_log_detail",
    "day_log_outs",
    "distribution_out",
    "month_of",
    "months",
    "reinvestment_ledger",
    "reinvestment_summary",
    "weeks",
]
