"""Profit-sharing reports: driver settlement, vehicle and pool P&L, shareholders, KPIs.

Figures come from the same functions as the closes, so a report never has its
own arithmetic. Closed months are read from their snapshot.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Permission
from app.models.cash import DriverDayOff
from app.models.driver import Driver
from app.models.finance import PaidBy
from app.models.profit import (
    DayStatus,
    MonthlyShareholderClose,
    ShareholderDistribution,
    VehiclePoolMember,
    WeeklyDriverClose,
)
from app.services import finance_common as fc
from app.services import monthly_closes, ownership, profit_data, weekly_closes
from app.services import profit_waterfall as wf
from app.services.ownership import Unit
from app.services.profit_data import Kind, PeriodData
from app.services.report_base import Column, Filters, ReportDef, ReportResult, Table

P = Permission
ZERO = wf.ZERO
DAY_STATUS = {DayStatus.WORK_SHIFT: "يوم عمل", DayStatus.DAY_OFF: "إجازة"}
APPROVED_ONLY = "الأرقام من الأيام المعتمدة فقط."


def _money(key: str, label: str, *, total: bool = True) -> Column:
    return Column(key, label, "money", total=total)


def _vehicles(db: Session, f: Filters) -> list[uuid.UUID] | None:
    """Vehicles chosen by the vehicle or pool filter; None means every one."""
    if f.vehicle_id is not None:
        return [f.vehicle_id]
    if f.pool_id is None:
        return None
    return list(
        db.scalars(
            select(VehiclePoolMember.vehicle_id)
            .where(
                VehiclePoolMember.pool_id == f.pool_id,
                VehiclePoolMember.effective_from <= f.date_to,
                func.coalesce(VehiclePoolMember.effective_to, f.date_to) >= f.date_from,
            )
            .distinct()
        ).all()
    )


def _pending_note(data: PeriodData) -> list[str]:
    waiting = len(profit_data.issues(data))
    return (
        [f"توجد {waiting} نقطة معلقة لم تدخل في الأرقام (راجع مراجعة الأيام)."] if waiting else []
    )


# --- 1. Driver settlement statement -------------------------------------------------


def driver_settlement(db: Session, f: Filters) -> ReportResult:
    data = profit_data.load(db, f.date_from, f.date_to, _vehicles(db, f))
    names = driver_names(db)
    rows = [
        {
            **row,
            "driver": names.get(row["driver_id"], "—"),
            "status": DAY_STATUS[DayStatus(row["day_status"])] if row["day_status"] else None,
        }
        for row in weekly_closes.day_rows(data, f.driver_id)
    ]
    summary: dict[uuid.UUID | None, dict[str, Any]] = {}

    def line(driver_id: uuid.UUID | None) -> dict[str, Any]:
        return summary.setdefault(
            driver_id,
            {
                "driver": names.get(driver_id, "—") if driver_id else "—",
                "gross": ZERO,
                "shared": ZERO,
                "remainder": ZERO,
                "share": ZERO,
                "company": ZERO,
                "charges": ZERO,
                "net": ZERO,
            },
        )

    for s in profit_data.shares(data, f.driver_id):
        r = line(s.driver_id)
        r["gross"] += s.split.gross_revenue
        r["shared"] += s.split.shared_expenses
        r["remainder"] += s.split.operating_remainder
        r["share"] += s.split.driver_share
        r["company"] += s.split.company_share
        r["net"] += s.split.driver_share
    for i in data.items:
        if (
            i.kind is Kind.DRIVER
            and data.counted(i)
            and i.paid_by is not PaidBy.DRIVER
            and f.driver_id in (None, i.driver_id)
        ):
            r = line(i.driver_id)
            r["charges"] += i.amount
            r["net"] -= i.amount
    closes = select(WeeklyDriverClose).where(
        WeeklyDriverClose.voided_at.is_(None),
        WeeklyDriverClose.period_end >= f.date_from,
        WeeklyDriverClose.period_start <= f.date_to,
    )
    if f.driver_id is not None:
        closes = closes.where(WeeklyDriverClose.driver_id == f.driver_id)
    closed = db.scalars(closes.order_by(WeeklyDriverClose.period_start)).all()
    return ReportResult(
        table=Table(
            [
                Column("day", "اليوم", "date"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("status", "حالة اليوم"),
                _money("gross_revenue", "الإيراد"),
                _money("shared_expenses", "المصروفات المشتركة"),
                _money("operating_remainder", "باقي التشغيل"),
                _money("driver_charges", "على السائق (مخالفات وحوادث)"),
            ],
            rows,
        ),
        summaries=[
            (
                "تسوية كل سائق",
                Table(
                    [
                        Column("driver", "السائق"),
                        _money("gross", "الإيراد"),
                        _money("shared", "المصروفات المشتركة"),
                        _money("remainder", "باقي التشغيل"),
                        _money("share", "نصيب السائق"),
                        _money("charges", "خصم دفعته الشركة"),
                        _money("net", "صافي المستحق للسائق"),
                        _money("company", "نصيب الشركة"),
                    ],
                    sorted(summary.values(), key=lambda r: r["driver"]),
                ),
            ),
            (
                "الأسابيع المقفلة",
                Table(
                    [
                        Column("driver", "السائق"),
                        Column("start", "من", "date"),
                        Column("end", "إلى", "date"),
                        _money("share", "نصيب السائق"),
                        _money("charges", "الخصومات"),
                        _money("net", "الصافي"),
                        _money("paid", "المصروف له"),
                    ],
                    [
                        {
                            "driver": c.driver.full_name,
                            "start": c.period_start,
                            "end": c.period_end,
                            "share": c.driver_share,
                            "charges": c.driver_charges,
                            "net": c.net_amount,
                            "paid": c.paid_amount,
                        }
                        for c in closed
                    ],
                ),
            ),
        ],
        notes=[
            APPROVED_ONLY,
            "المخالفات والحوادث التي دفعها السائق من ماله تظهر في الجدول ولا تُخصم مرة ثانية.",
            "نصيب الفترة يُقرّب مرة واحدة؛ قد يختلف قروشًا عن مجموع أسابيع مقفلة منفصلة.",
            *_pending_note(data),
        ],
    )


def driver_names(db: Session) -> dict[uuid.UUID | None, str]:
    return {row[0]: row[1] for row in db.execute(select(Driver.id, Driver.full_name)).all()}


# --- 2. Vehicle and pool P&L --------------------------------------------------------


def _whole_months(start: date, end: date) -> list[date]:
    """The calendar months of the range, or nothing when it cuts one."""
    if start.day != 1 or monthly_closes.month_end(end) != end:
        return []
    months, cursor = [], start
    while cursor <= end:
        months.append(cursor)
        cursor = monthly_closes.next_month(cursor)
    return months


PNL_COLUMNS = [
    Column("unit", "المركبة أو المجموعة"),
    Column("period", "الفترة"),
    _money("gross", "الإيراد"),
    _money("shared", "المصروفات المشتركة"),
    _money("remainder", "باقي التشغيل"),
    _money("driver", "نصيب السائقين"),
    _money("company", "نصيب الشركة"),
    _money("maintenance", "صيانة على المالك"),
    _money("net", "صافي الربح"),
    _money("loss_in", "خسارة مرحلة من قبل", total=False),
    _money("fee", "أتعاب الإدارة"),
    _money("distributable", "القابل للتوزيع"),
    _money("loss_out", "خسارة مرحلة للتالي", total=False),
    Column("state", "الحالة"),
]


def vehicle_pnl(db: Session, f: Filters) -> ReportResult:
    months = _whole_months(f.date_from, f.date_to)
    rows: list[dict[str, Any]] = []
    vehicles: list[dict[str, Any]] = []
    notes = [APPROVED_ONLY]
    if months:
        for month in months:
            for unit in _units(db, f, month):
                _month_rows(db, unit, month, f, rows, vehicles)
        notes.append("الشهر المقفل كما أُقفل؛ غير المقفل محسوب على الوضع الحالي وقد يتغير.")
    else:
        _partial_rows(db, f, rows, vehicles)
        notes.append(
            "الفترة ليست شهورًا كاملة: الأتعاب والقابل للتوزيع استرشادية "
            "وبدون ترحيل خسائر؛ التوزيع الفعلي يتم بإقفال الشهر."
        )
    return ReportResult(
        table=Table(PNL_COLUMNS, rows),
        summaries=[
            (
                "تفصيل المركبات",
                Table(
                    [
                        Column("unit", "التسوية مع"),
                        Column("period", "الفترة"),
                        Column("vehicle", "المركبة"),
                        *(c for c in PNL_COLUMNS if c.key in _VEHICLE_KEYS),
                    ],
                    vehicles,
                ),
            )
        ],
        notes=notes,
    )


_VEHICLE_KEYS = {"gross", "shared", "remainder", "driver", "company", "maintenance"}


def _units(db: Session, f: Filters, month: date) -> list[Unit]:
    units = monthly_closes.units_in(db, month)
    if f.pool_id is not None:
        return [u for u in units if u.pool_id == f.pool_id]
    if f.vehicle_id is not None:
        # A pooled vehicle settles with its pool: that row is the one that counts.
        return [u for u in units if f.vehicle_id in monthly_closes.unit_vehicles(db, u, month)]
    return units


def _month_rows(
    db: Session,
    unit: Unit,
    month: date,
    f: Filters,
    rows: list[dict[str, Any]],
    vehicles: list[dict[str, Any]],
) -> None:
    period = f"{month:%Y-%m}"
    live = monthly_closes.live_close(db, unit, month)
    if live is not None:
        name = live.snapshot["unit"]
        rows.append(_close_row(name, period, live))
        for v in live.vehicles:
            if f.vehicle_id in (None, v.vehicle_id):
                vehicles.append(_vehicle_row(name, period, v.vehicle.internal_code, v))
        return
    p = monthly_closes.preview(db, unit, month)
    rows.append(
        _pnl_row(
            p.unit_name, period, p.vehicles, p.result, "جاهز للإقفال" if not p.issues else "معلق"
        )
    )
    for figures in p.vehicles:
        if f.vehicle_id in (None, figures.vehicle_id):
            vehicles.append(_vehicle_row(p.unit_name, period, figures.name, figures))


def _close_row(name: str, period: str, c: MonthlyShareholderClose) -> dict[str, Any]:
    return {
        "unit": name,
        "period": period,
        "gross": c.gross_revenue,
        "shared": c.shared_expenses,
        "remainder": c.operating_remainder,
        "driver": c.driver_share,
        "company": c.company_gross_share,
        "maintenance": c.owner_maintenance,
        "net": c.net_profit,
        "loss_in": c.loss_brought_forward,
        "fee": c.management_fee,
        "distributable": c.distributable_profit,
        "loss_out": c.loss_carried_forward,
        "state": "مقفل",
    }


def _vehicle_row(unit: str, period: str, vehicle: str, v: Any) -> dict[str, Any]:
    return {
        "unit": unit,
        "period": period,
        "vehicle": vehicle,
        "gross": v.gross_revenue,
        "shared": v.shared_expenses,
        "remainder": v.gross_revenue - v.shared_expenses,
        "driver": v.driver_share,
        "company": v.company_share,
        "maintenance": v.owner_maintenance,
    }


def _pnl_row(
    name: str,
    period: str,
    figures: list[monthly_closes.VehicleFigures],
    r: wf.MonthResult,
    state: str,
) -> dict[str, Any]:
    gross = sum((v.gross_revenue for v in figures), ZERO)
    shared = sum((v.shared_expenses for v in figures), ZERO)
    return {
        "unit": name,
        "period": period,
        "gross": gross,
        "shared": shared,
        "remainder": gross - shared,
        "driver": sum((v.driver_share for v in figures), ZERO),
        "company": r.company_gross_share,
        "maintenance": r.owner_maintenance,
        "net": r.net_profit,
        "loss_in": r.loss_brought_forward,
        "fee": r.management_fee,
        "distributable": r.distributable_profit,
        "loss_out": r.loss_carried_forward,
        "state": state,
    }


def _partial_rows(
    db: Session, f: Filters, rows: list[dict[str, Any]], vehicles: list[dict[str, Any]]
) -> None:
    """A range that cuts a month: units as they stand in its last month."""
    month = f.date_to.replace(day=1)
    period = f"{f.date_from.isoformat()} — {f.date_to.isoformat()}"
    for unit in _units(db, f, month):
        ids = monthly_closes.unit_vehicles(db, unit, month)
        data = profit_data.load(db, f.date_from, f.date_to, ids)
        figures = monthly_closes.vehicle_figures(data, ids)
        version = ownership.ownership_in(db, unit, month)
        result = wf.month_result(
            company_gross_share=sum((v.company_share for v in figures), ZERO),
            owner_maintenance=sum((v.owner_maintenance for v in figures), ZERO),
            loss_brought_forward=ZERO,
            fee_percent=version.management_fee_percent if version else ZERO,
        )
        name = monthly_closes.unit_name(db, unit)
        rows.append({**_pnl_row(name, period, figures, result, "استرشادي"), "loss_out": None})
        for v in figures:
            if f.vehicle_id in (None, v.vehicle_id):
                vehicles.append(_vehicle_row(name, period, v.name, v))


# --- 3. Shareholder statement -------------------------------------------------------


def shareholder_statement(db: Session, f: Filters) -> ReportResult:
    first, last = f.date_from.replace(day=1), f.date_to.replace(day=1)
    stmt = (
        select(ShareholderDistribution, MonthlyShareholderClose)
        .join(
            MonthlyShareholderClose, MonthlyShareholderClose.id == ShareholderDistribution.close_id
        )
        .where(
            MonthlyShareholderClose.voided_at.is_(None),
            MonthlyShareholderClose.month.between(first, last),
        )
        .order_by(MonthlyShareholderClose.month, ShareholderDistribution.position)
    )
    if f.shareholder_id is not None:
        stmt = stmt.where(ShareholderDistribution.shareholder_id == f.shareholder_id)
    if f.pool_id is not None:
        stmt = stmt.where(MonthlyShareholderClose.pool_id == f.pool_id)
    if f.vehicle_id is not None:
        stmt = stmt.where(MonthlyShareholderClose.vehicles.any(vehicle_id=f.vehicle_id))
    rows: list[dict[str, Any]] = []
    totals: dict[uuid.UUID, dict[str, Any]] = {}
    invested = monthly_closes.reinvested_balances(db)
    ever = monthly_closes.holder_totals(db)
    for d, c in db.execute(stmt).all():
        name = d.shareholder.full_name
        rows.append(
            {
                "shareholder": name,
                "month": f"{c.month:%Y-%m}",
                "unit": c.snapshot["unit"],
                "net": c.net_profit,
                "loss_in": c.loss_brought_forward,
                "fee": c.management_fee,
                "distributable": c.distributable_profit,
                "percentage": f"{d.percentage}%",
                "amount": d.distributable_amount,
                "paid": d.paid_out_amount,
                "reinvested": d.reinvested_amount,
                "waiting": d.distributable_amount if d.allocated_at is None else ZERO,
            }
        )
        t = totals.setdefault(
            d.shareholder_id,
            {
                "shareholder": name,
                "amount": ZERO,
                "paid": ZERO,
                "reinvested": ZERO,
                "paid_ever": ever[d.shareholder_id].paid_out,
                "invested_ever": invested.get(d.shareholder_id, ZERO),
            },
        )
        t["amount"] += d.distributable_amount
        t["paid"] += d.paid_out_amount or ZERO
        t["reinvested"] += d.reinvested_amount or ZERO
    return ReportResult(
        table=Table(
            [
                Column("shareholder", "المساهم"),
                Column("month", "الشهر"),
                Column("unit", "المركبة أو المجموعة"),
                # Of the whole unit: repeated per shareholder, so never summed.
                _money("net", "صافي ربح الوحدة", total=False),
                _money("loss_in", "خسارة مرحلة من قبل", total=False),
                _money("fee", "أتعاب الإدارة", total=False),
                _money("distributable", "القابل للتوزيع", total=False),
                Column("percentage", "النسبة"),
                _money("amount", "نصيب المساهم"),
                _money("paid", "تم صرفه"),
                _money("reinvested", "إعادة استثمار"),
                _money("waiting", "لم يُحدد بعد"),
            ],
            rows,
        ),
        summaries=[
            (
                "إجمالي كل مساهم",
                Table(
                    [
                        Column("shareholder", "المساهم"),
                        _money("amount", "نصيبه في الفترة"),
                        _money("paid", "المصروف في الفترة"),
                        _money("reinvested", "المعاد استثماره في الفترة"),
                        _money("paid_ever", "إجمالي ما تم صرفه"),
                        _money("invested_ever", "إجمالي الرقم المستثمر"),
                    ],
                    sorted(totals.values(), key=lambda r: r["shareholder"]),
                ),
            )
        ],
        notes=["التوزيع شهري: تظهر الشهور المقفلة التي تلامسها الفترة، كل شهر كاملًا."],
    )


# --- 4. Operational KPIs ------------------------------------------------------------


def fleet_kpis(db: Session, f: Filters) -> ReportResult:
    data = profit_data.load(db, f.date_from, f.date_to, _vehicles(db, f))
    sums: dict[uuid.UUID, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    history: list[dict[str, Any]] = []
    for i in data.items:
        if not data.counted(i) or (f.driver_id is not None and i.driver_id != f.driver_id):
            continue
        s = sums[i.vehicle_id]
        s[i.kind.value] += i.amount
        if i.is_fuel:
            s["fuel"] += i.amount
        if i.kind is Kind.OWNER or i.record == "maintenance":
            history.append(
                {
                    "vehicle": data.vehicles[i.vehicle_id].internal_code,
                    "day": i.day,
                    "label": i.label,
                    "bearer": "المالك" if i.kind is Kind.OWNER else "مشترك",
                    "amount": i.amount,
                    "notes": i.notes,
                }
            )
    days: dict[uuid.UUID, dict[DayStatus, int]] = defaultdict(lambda: defaultdict(int))
    for (vehicle_id, day), log in data.logs.items():
        if data.terms_on(vehicle_id, day) is None:
            continue
        if f.driver_id is not None and f.driver_id not in data.drivers.get(
            (vehicle_id, day), set()
        ):
            continue
        if log.status.value == "APPROVED":
            days[vehicle_id][log.day_status] += 1
    rows = []
    for vehicle_id in sorted(data.vehicles, key=lambda v: data.vehicles[v].internal_code):
        s, worked = sums[vehicle_id], days[vehicle_id][DayStatus.WORK_SHIFT]
        gross = s[Kind.REVENUE.value]
        if f.driver_id is not None and not worked and not gross:
            continue
        rows.append(
            {
                "vehicle": data.vehicles[vehicle_id].internal_code,
                "worked": worked,
                "off": days[vehicle_id][DayStatus.DAY_OFF],
                "gross": gross,
                "average": fc.money(gross / worked) if worked else None,
                "fuel": s["fuel"],
                "fuel_ratio": f"{fc.money(s['fuel'] * 100 / gross)}%" if gross > 0 else None,
                "shared": s[Kind.SHARED.value],
                "maintenance": s[Kind.OWNER.value],
            }
        )
    return ReportResult(
        table=Table(
            [
                Column("vehicle", "المركبة"),
                Column("worked", "أيام العمل", "number", total=True),
                Column("off", "أيام الإجازة", "number", total=True),
                _money("gross", "الإيراد"),
                _money("average", "متوسط إيراد يوم العمل", total=False),
                _money("fuel", "الوقود"),
                Column("fuel_ratio", "الوقود من الإيراد"),
                _money("shared", "المصروفات المشتركة"),
                _money("maintenance", "صيانة على المالك"),
            ],
            rows,
        ),
        summaries=[
            ("إجازات السائقين", _days_off(db, f)),
            (
                "سجل الصيانة",
                Table(
                    [
                        Column("vehicle", "المركبة"),
                        Column("day", "اليوم", "date"),
                        Column("label", "البند"),
                        Column("bearer", "على"),
                        _money("amount", "التكلفة"),
                        Column("notes", "ملاحظات"),
                    ],
                    sorted(history, key=lambda r: (r["vehicle"], r["day"])),
                ),
            ),
        ],
        notes=[
            APPROVED_ONLY,
            "المتوسط = الإيراد ÷ أيام العمل المعتمدة. تُترك الخانة فارغة إذا لم توجد أيام عمل.",
            *_pending_note(data),
        ],
    )


def _days_off(db: Session, f: Filters) -> Table:
    stmt = (
        select(Driver.full_name, func.count())
        .join(DriverDayOff, DriverDayOff.driver_id == Driver.id)
        .where(
            DriverDayOff.cancelled_at.is_(None), DriverDayOff.day.between(f.date_from, f.date_to)
        )
        .group_by(Driver.id, Driver.full_name)
        .order_by(Driver.full_name)
    )
    if f.driver_id is not None:
        stmt = stmt.where(Driver.id == f.driver_id)
    return Table(
        [Column("driver", "السائق"), Column("days", "أيام الإجازة", "number", total=True)],
        [{"driver": name, "days": count} for name, count in db.execute(stmt).all()],
    )


REPORTS = [
    ReportDef(
        "driver_profit_settlement",
        "كشف تسوية السائق",
        "كل يوم بإيراده ومصروفه المشترك وباقي التشغيل، ونصيب السائق والصافي المستحق.",
        (P.SETTLEMENTS_READ, P.REVENUE_READ),
        ("driver", "vehicle", "pool"),
        driver_settlement,
    ),
    ReportDef(
        "vehicle_profit_statement",
        "أرباح المركبات والمجموعات",
        "من الإيراد إلى صافي الربح وأتعاب الإدارة والقابل للتوزيع، لكل مركبة أو مجموعة.",
        (P.OWNERSHIP_READ, P.PROFITABILITY_READ),
        ("vehicle", "pool"),
        vehicle_pnl,
    ),
    ReportDef(
        "shareholder_statement",
        "كشف حساب المساهم",
        "نصيب كل مساهم شهريًا: ما تم صرفه وما أُعيد استثماره وإجمالي الرقم المستثمر.",
        (P.OWNERSHIP_READ, P.PROFITABILITY_READ),
        ("shareholder", "vehicle", "pool"),
        shareholder_statement,
    ),
    ReportDef(
        "fleet_kpis",
        "مؤشرات التشغيل",
        "أيام العمل والإجازات ومتوسط الإيراد اليومي ونسبة الوقود وسجل الصيانة.",
        (P.PROFITABILITY_READ,),
        ("vehicle", "pool", "driver"),
        fleet_kpis,
    ),
]
