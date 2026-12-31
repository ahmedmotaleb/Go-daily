"""Reports (Task 23): one shape for every report, JSON and CSV.

Each report lists source records as rows; totals are sums of those same
rows, so every total can be traced back to the records behind it.
Financial reports count approved records only (stated in the notes).
Nothing is estimated: missing readings stay empty.
"""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.errors import NotFoundError, PermissionDenied, ValidationFailed, field_error
from app.core.permissions import Permission, has_permission
from app.core.time import to_local_date
from app.models.driver import Driver
from app.models.exceptions import OperationalException
from app.models.finance import (
    DriverLedgerEntry,
    Expense,
    FuelTransaction,
    LedgerEntryType,
    RecordStatus,
    RevenueEntry,
)
from app.models.fleet import Vehicle
from app.models.maintenance import MaintenanceRecord
from app.models.operations import RouteDefinition
from app.models.route_events import SchoolRun
from app.models.shift import OperationSession, SessionStatus, Shift, ShiftStatus
from app.models.user import User
from app.services import (
    driver_ledger,
    expected_revenue,
    fuel_baselines,
    fuel_efficiency,
    policies,
    profit_reports,
    profitability,
    revenue_reconciliation,
    ride_hailing,
    route_events,
    tracking,
)
from app.services import exceptions as exception_service
from app.services import finance_common as fc
from app.services import revenue as revenue_service
from app.services.exception_rules import RULE_INFO
from app.services.odometer_reconciliation import reconcile_stats
from app.services.report_base import Column, ColumnType, Filters, ReportDef, ReportResult, Table

MAX_DAYS = 366
MAX_ROWS = 20_000


APPROVED_ONLY = "يشمل السجلات المعتمدة فقط؛ السجلات بانتظار المراجعة لا تدخل في الإجماليات."

REVENUE_KIND_AR = {
    "FIXED_ROUTE_COLLECTION": "تحصيل خط ثابت",
    "CONTRACT_SERVICE": "عقد خدمة",
    "PRIVATE_TRIP": "رحلة خاصة",
    "RIDE_HAILING": "نقل ذكي",
    "OTHER": "أخرى",
}
PAID_BY_AR = {"COMPANY": "الشركة", "DRIVER": "السائق"}
UNIT_AR = {"LITER": "لتر", "CUBIC_METER": "م³", "KG": "كجم", "UNIT": "وحدة"}
SCHOOL_STATUS_AR = {
    "SCHEDULED": "مجدولة",
    "IN_PROGRESS": "جارية",
    "COMPLETED": "مكتملة",
    "COMPLETED_LATE": "مكتملة بتأخير",
    "INCOMPLETE": "غير مكتملة",
    "COMPLETED_UNVERIFIED": "تحتاج مراجعة",
    "MISSED": "فائتة",
    "CANCELLED": "ملغاة",
}
SHIFT_STATUS_AR = {"ACTIVE": "جارية", "COMPLETED": "منتهية"}
EXC_STATUS_AR = {
    "OPEN": "مفتوحة",
    "UNDER_REVIEW": "قيد المراجعة",
    "ESCALATED": "مُصعّدة",
    "EXPLAINED": "تم التوضيح",
    "CORRECTED": "تم التصحيح",
    "DISMISSED": "مستبعدة",
}
EXC_LABEL_AR = {"REVIEW_REQUIRED": "مراجعة مطلوبة", "UNUSUAL": "حالة غير معتادة"}
SEVERITY_AR = {"HIGH": "عالية", "MEDIUM": "متوسطة", "LOW": "منخفضة", "INFO": "للعلم"}


def _minutes(a: datetime | None, b: datetime | None) -> int | None:
    if a is None or b is None:
        return None
    return max(0, int((b - a).total_seconds() // 60))


def _limit[T](rows: list[T]) -> list[T]:
    if len(rows) > MAX_ROWS:
        raise ValidationFailed("النتائج كثيرة جدًا؛ ضيّق الفترة أو أضف عوامل تصفية")
    return rows


# --- Operations ---------------------------------------------------------------


def _shifts(db: Session, f: Filters) -> list[Shift]:
    stmt = select(Shift).where(
        Shift.status.in_((ShiftStatus.ACTIVE, ShiftStatus.COMPLETED)),
        Shift.started_at >= f.start,
        Shift.started_at < f.end,
    )
    if f.vehicle_id:
        stmt = stmt.where(Shift.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(Shift.driver_id == f.driver_id)
    if f.operation_type_id:
        stmt = stmt.where(
            Shift.id.in_(
                select(OperationSession.shift_id).where(
                    OperationSession.operation_type_id == f.operation_type_id
                )
            )
        )
    return _limit(list(db.scalars(stmt.order_by(Shift.started_at)).all()))


def daily_operations(db: Session, f: Filters) -> ReportResult:
    shifts = _shifts(db, f)
    # GPS distance is tracking data, as in gps_odometer (security audit L5).
    located = f.viewer is None or has_permission(f.viewer.role, Permission.TRACKING_READ)
    gps = tracking.gps_distance_km(db, [s.id for s in shifts]) if located else {}
    rows: list[dict[str, Any]] = []
    for s in shifts:
        if s.started_at is None:
            continue
        ops = sorted(
            {
                x.operation_type.name_ar + (f" — {x.route.name}" if x.route else "")
                for x in s.sessions
                if x.status is not SessionStatus.CANCELLED
            }
        )
        rows.append(
            {
                "day": to_local_date(s.started_at),
                "vehicle": s.vehicle.internal_code,
                "driver": s.driver.full_name,
                "started_at": s.started_at,
                "ended_at": s.ended_at,
                "minutes": _minutes(s.started_at, s.ended_at),
                "operations": "، ".join(ops),
                "odometer_km": s.odometer_distance_km,
                **({"gps_km": round(gps.get(s.id, 0.0), 2)} if located else {}),
                "status": SHIFT_STATUS_AR.get(s.status.value, s.status.value),
            }
        )
    return ReportResult(
        Table(
            [
                Column("day", "اليوم", "date"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("started_at", "البداية", "datetime"),
                Column("ended_at", "النهاية", "datetime"),
                Column("minutes", "المدة (دقيقة)", "minutes", total=True),
                Column("operations", "التشغيل"),
                Column("odometer_km", "كم العداد", "km", total=True),
                *([Column("gps_km", "كم GPS", "km", total=True)] if located else []),
                Column("status", "الحالة"),
            ],
            rows,
        ),
        notes=[
            "المسافات كما سُجلت: الورديات الجارية أو بدون قراءة عداد نهائية تظهر فارغة ولا تُقدّر.",
            "مسافة GPS تجمع النقاط الصالحة المتتالية فقط ولا تسد فترات الانقطاع.",
        ],
    )


def route_loops(db: Session, f: Filters) -> ReportResult:
    stmt = (
        select(OperationSession)
        .join(Shift, Shift.id == OperationSession.shift_id)
        .where(
            OperationSession.route_id.is_not(None),
            OperationSession.status != SessionStatus.CANCELLED,
            OperationSession.started_at >= f.start,
            OperationSession.started_at < f.end,
        )
    )
    if f.vehicle_id:
        stmt = stmt.where(Shift.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(Shift.driver_id == f.driver_id)
    if f.route_id:
        stmt = stmt.where(OperationSession.route_id == f.route_id)
    if f.operation_type_id:
        stmt = stmt.where(OperationSession.operation_type_id == f.operation_type_id)
    sessions = _limit(list(db.scalars(stmt.order_by(OperationSession.started_at)).all()))
    counts = route_events.counts(db, [s.id for s in sessions])
    rows: list[dict[str, Any]] = []
    for s in sessions:
        if s.route is None:
            continue
        rows.append(
            {
                "day": to_local_date(s.started_at),
                "route": s.route.name,
                "operation": s.operation_type.name_ar,
                "vehicle": s.shift.vehicle.internal_code,
                "driver": s.shift.driver.full_name,
                "started_at": s.started_at,
                "ended_at": s.ended_at,
                "minutes": _minutes(s.started_at, s.ended_at),
                "loops": counts[s.id]["loops"],
                "legs": counts[s.id]["legs"],
                "incomplete_legs": counts[s.id]["incomplete_legs"],
            }
        )
    by_route: dict[str, dict[str, Any]] = {}
    for r in rows:
        g = by_route.setdefault(r["route"], {"route": r["route"], "sessions": 0, "loops": 0})
        g["sessions"] += 1
        g["loops"] += r["loops"]
    return ReportResult(
        Table(
            [
                Column("day", "اليوم", "date"),
                Column("route", "المسار"),
                Column("operation", "التشغيل"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("started_at", "البداية", "datetime"),
                Column("ended_at", "النهاية", "datetime"),
                Column("minutes", "المدة (دقيقة)", "minutes", total=True),
                Column("loops", "دورات مكتملة", "number", total=True),
                Column("legs", "اتجاهات مكتملة", "number", total=True),
                Column("incomplete_legs", "اتجاهات غير مكتملة", "number", total=True),
            ],
            rows,
        ),
        summaries=[
            (
                "حسب المسار",
                Table(
                    [
                        Column("route", "المسار"),
                        Column("sessions", "مرات التشغيل", "number", total=True),
                        Column("loops", "دورات مكتملة", "number", total=True),
                    ],
                    sorted(by_route.values(), key=lambda g: g["route"]),
                ),
            )
        ],
        notes=["الدورات محسوبة من نقاط GPS عند نقاط المسار، مع التصحيحات اليدوية الموثقة."],
    )


def _stops_text(verification: dict[str, Any] | None) -> str | None:
    if not verification:
        return None
    reached = len(verification.get("reached_stops", []))
    required = len(verification.get("required_stops", []))
    missing = verification.get("missing_stops") or []
    text = f"{reached}/{required}"
    return f"{text} (لم تُدرك: {'، '.join(missing)})" if missing else text


def school_runs(db: Session, f: Filters) -> ReportResult:
    stmt = select(SchoolRun).where(
        SchoolRun.service_date >= f.date_from, SchoolRun.service_date <= f.date_to
    )
    if f.vehicle_id:
        stmt = stmt.where(SchoolRun.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(SchoolRun.driver_id == f.driver_id)
    if f.route_id:
        stmt = stmt.where(SchoolRun.route_id == f.route_id)
    runs = _limit(
        list(db.scalars(stmt.order_by(SchoolRun.service_date, SchoolRun.scheduled_start_at)).all())
    )
    vehicles = {v.id: v.internal_code for v in db.scalars(select(Vehicle)).all()}
    drivers = {d.id: d.full_name for d in db.scalars(select(Driver)).all()}
    routes = {r.id: r.name for r in db.scalars(select(RouteDefinition)).all()}
    rows: list[dict[str, Any]] = [
        {
            "day": r.service_date,
            "route": routes.get(r.route_id),
            "label": r.label,
            "vehicle": vehicles.get(r.vehicle_id),
            "driver": drivers.get(r.driver_id) if r.driver_id else None,
            "scheduled_start_at": r.scheduled_start_at,
            "actual_start_at": r.actual_start_at,
            "actual_end_at": r.actual_end_at,
            "arrival_delay": (r.verification or {}).get("arrival_delay_minutes"),
            "stops": _stops_text(r.verification),
            "status": SCHOOL_STATUS_AR.get(r.status.value, r.status.value),
        }
        for r in runs
    ]
    by_status: dict[str, int] = defaultdict(int)
    for r in rows:
        by_status[r["status"]] += 1
    return ReportResult(
        Table(
            [
                Column("day", "اليوم", "date"),
                Column("route", "المسار"),
                Column("label", "الدورة"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("scheduled_start_at", "الموعد", "datetime"),
                Column("actual_start_at", "البداية الفعلية", "datetime"),
                Column("actual_end_at", "النهاية الفعلية", "datetime"),
                Column("arrival_delay", "تأخير الوصول (دقيقة)", "number"),
                Column("stops", "المحطات"),
                Column("status", "الحالة"),
            ],
            rows,
        ),
        summaries=[
            (
                "حسب الحالة",
                Table(
                    [Column("status", "الحالة"), Column("count", "العدد", "number", total=True)],
                    [{"status": k, "count": v} for k, v in sorted(by_status.items())],
                ),
            )
        ],
        notes=[
            "الدورة تُعد مكتملة فقط بدليل GPS على الوصول لكل محطاتها.",
            "«تحتاج مراجعة»: بيانات GPS لا تكفي للحكم؛ «غير مكتملة»: GPS كافٍ ولم تُدرك كل المحطات.",
            "تأخير الوصول موجب = بعد موعد النهاية المحدد.",
        ],
    )


RECONCILIATION_AR = {
    "WITHIN_TOLERANCE": "ضمن الحد المسموح",
    "REVIEW": "فرق يحتاج مراجعة",
    "MISSING_ODOMETER": "قراءة العداد ناقصة",
    "INSUFFICIENT_GPS": "تغطية GPS غير كافية",
    "NOT_COMPLETED": "الوردية لم تنتهِ",
}


def gps_odometer(db: Session, f: Filters) -> ReportResult:
    settings = policies.effective_settings(db)
    shifts = [s for s in _shifts(db, f) if s.status is ShiftStatus.COMPLETED]
    tracks = tracking.track_stats(
        db, [s.id for s in shifts], max_gap_seconds=settings.gps_gap_seconds
    )
    rows: list[dict[str, Any]] = []
    by_status: dict[str, int] = dict.fromkeys(RECONCILIATION_AR, 0)
    for s in shifts:
        if s.started_at is None:
            continue
        rec = reconcile_stats(s, tracks[s.id], settings)
        by_status[rec.status.value] += 1
        rows.append(
            {
                "day": to_local_date(s.started_at),
                "vehicle": s.vehicle.internal_code,
                "driver": s.driver.full_name,
                "odometer_km": rec.odometer_km,
                "gps_km": rec.gps_km,
                "difference_km": rec.difference_km,
                "difference_pct": rec.difference_pct,
                "allowed_km": rec.allowed_km,
                "gps_coverage_pct": rec.gps_coverage_pct,
                "status": RECONCILIATION_AR[rec.status.value],
                "corrected": "نعم" if rec.odometer_corrected else "لا",
            }
        )
    summary = Table(
        [Column("status", "النتيجة"), Column("shifts", "عدد الورديات", "number", total=True)],
        [
            {"status": RECONCILIATION_AR[k], "shifts": v}
            for k, v in by_status.items()
            if k != "NOT_COMPLETED"
        ],
    )
    return ReportResult(
        Table(
            [
                Column("day", "اليوم", "date"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("odometer_km", "كم العداد", "km", total=True),
                Column("gps_km", "كم GPS", "km", total=True),
                Column("difference_km", "الفرق (كم)", "km", total=True),
                Column("difference_pct", "الفرق (%)", "number"),
                Column("allowed_km", "المسموح (كم)", "km"),
                Column("gps_coverage_pct", "تغطية GPS (%)", "number"),
                Column("status", "النتيجة"),
                Column("corrected", "قراءة مصححة"),
            ],
            rows,
        ),
        summaries=[("حسب النتيجة", summary)],
        notes=[
            "الفرق الموجب: العداد أكبر من GPS (غالبًا بسبب انقطاع بيانات الموقع أو قراءة خاطئة).",
            f"المسموح = الأكبر بين {settings.exception_odometer_tolerance_km:g} كم و"
            f"{settings.exception_odometer_tolerance_pct:g}% من المسافة الأكبر.",
            f"لا تُقارن الورديات التي تقل تغطية GPS فيها عن "
            f"{settings.exception_odometer_min_gps_coverage_pct:g}%: تظهر كبيانات ناقصة لا كفرق.",
            "القراءات المصححة تُعرض بعد التصحيح؛ القراءة الأصلية محفوظة في الوردية وسجل التدقيق.",
        ],
    )


def expected_collection(db: Session, f: Filters) -> ReportResult:
    """Expected revenue from detected loops/legs vs recorded fixed-route collection (U10)."""
    settings = get_settings()
    found = _limit(
        expected_revenue.compare(
            db, f.date_from, f.date_to, vehicle_id=f.vehicle_id, route_id=f.route_id
        )
    )
    rows = [
        {
            "day": r.day,
            "vehicle": r.vehicle_code,
            "routes": "، ".join(r.routes) or "—",
            "loops": r.loops,
            "legs": r.legs,
            "expected": r.expected,
            "approved": r.approved,
            "pending": r.pending,
            "difference": r.difference,
            "difference_pct": float(r.difference_pct) if r.difference_pct is not None else None,
            "status": expected_revenue.STATUS_AR[r.status],
        }
        for r in found
    ]
    by_status: dict[str, int] = {}
    for r in found:
        label = expected_revenue.STATUS_AR[r.status]
        by_status[label] = by_status.get(label, 0) + 1
    return ReportResult(
        Table(
            [
                Column("day", "اليوم", "date"),
                Column("vehicle", "المركبة"),
                Column("routes", "المسارات"),
                Column("loops", "دورات مكتملة", "number", total=True),
                Column("legs", "اتجاهات مكتملة", "number", total=True),
                Column("expected", "المتوقع", "money", total=True),
                Column("approved", "المحصل المعتمد", "money", total=True),
                Column("pending", "بانتظار المراجعة", "money", total=True),
                Column("difference", "الفرق", "money", total=True),
                Column("difference_pct", "الفرق (%)", "number"),
                Column("status", "النتيجة"),
            ],
            rows,
        ),
        summaries=[
            (
                "حسب النتيجة",
                Table(
                    [
                        Column("status", "النتيجة"),
                        Column("days", "عدد الأيام", "number", total=True),
                    ],
                    [{"status": k, "days": v} for k, v in by_status.items()],
                ),
            )
        ],
        notes=[
            "المتوقع = الدورات أو الاتجاهات المكتشفة من GPS (مع التصحيحات اليدوية الموثقة) × سعر "
            "المسار الساري في ذلك اليوم.",
            "المحصل = إيرادات «تحصيل خط ثابت» لنفس المركبة واليوم؛ "
            "الفرق يشمل السجلات بانتظار المراجعة.",
            f"الحد المسموح = الأكبر بين {settings.collection_tolerance_amount} ج.م و"
            f"{settings.collection_tolerance_pct}% من المتوقع.",
            "«فرق تحصيل — مراجعة مطلوبة» سبب للمراجعة وليس حكمًا؛ قد يكون التحصيل لم يُسجل بعد.",
        ],
    )


def revenue_reconciliation_report(db: Session, f: Filters) -> ReportResult:
    """Every revenue source per vehicle, with completeness warnings (U18)."""
    result = revenue_reconciliation.reconcile(db, f.date_from, f.date_to, vehicle_id=f.vehicle_id)
    rows = [
        {
            "vehicle": v.vehicle_code,
            "fixed_expected": v.fixed_expected,
            "fixed_recorded": v.fixed_recorded,
            "ride_income": v.ride_income,
            "ride_commission": v.ride_commission,
            "ride_cash": v.ride_cash,
            "ride_electronic": v.ride_electronic,
            "private_trips": v.private_trips,
            "contracts": v.contracts,
            "other": v.other,
            "adjustments": v.adjustments_change if v.adjustments else None,
            "recognized": v.recognized,
            "pending": fc.money(v.pending_review + v.fixed_pending),
            "warnings": "، ".join(f"{w.message} ({w.count})" for w in v.warnings) or "—",
        }
        for v in _limit(result.vehicles)
    ]
    counts = result.warnings
    return ReportResult(
        Table(
            [
                Column("vehicle", "المركبة"),
                Column("fixed_expected", "خط ثابت: المتوقع", "money", total=True),
                Column("fixed_recorded", "خط ثابت: المسجل", "money", total=True),
                Column("ride_income", "نقل ذكي: الإجمالي", "money", total=True),
                Column("ride_commission", "نقل ذكي: العمولة", "money", total=True),
                Column("ride_cash", "نقل ذكي: نقدي", "money", total=True),
                Column("ride_electronic", "نقل ذكي: إلكتروني", "money", total=True),
                Column("private_trips", "رحلات خاصة", "money", total=True),
                Column("contracts", "عقود مدارس/موظفين", "money", total=True),
                Column("other", "أخرى", "money", total=True),
                Column("adjustments", "صافي التصحيحات", "money", total=True),
                Column("recognized", "الإيراد المعتمد (بعد العمولة)", "money", total=True),
                Column("pending", "بانتظار المراجعة", "money", total=True),
                Column("warnings", "تنبيهات الاكتمال"),
            ],
            rows,
        ),
        summaries=[
            (
                "تنبيهات الاكتمال",
                Table(
                    [
                        Column("warning", "التنبيه"),
                        Column("count", "العدد", "number", total=True),
                    ],
                    [
                        {"warning": revenue_reconciliation.WARNING_AR[k], "count": n}
                        for k, n in sorted(counts.items())
                    ],
                ),
            )
        ],
        notes=[
            "النقل الذكي يُحسب من كشوف المنصات المعتمدة فقط (كشف واحد = إيراد واحد) لمنع التكرار.",
            "العقود والكشوف تُوزع على أيام فترة الخدمة؛ يظهر هنا نصيب الفترة المختارة فقط.",
            "تحصيل الخط الثابت المسجل يشمل السجلات بانتظار المراجعة؛ الإيراد المعتمد لا يشملها.",
            "التنبيهات أسباب للمراجعة وليست أحكامًا؛ قد تكون البيانات لم تُسجل بعد.",
        ],
    )


# --- Finance ------------------------------------------------------------------


def ride_hailing_report(db: Session, f: Filters) -> ReportResult:
    rows_, uncovered = ride_hailing.reconciliation(
        db, date_from=f.date_from, date_to=f.date_to, driver_id=f.driver_id, vehicle_id=f.vehicle_id
    )
    rows: list[dict[str, Any]] = []
    for r in _limit(rows_):
        st = r.statement
        if st is None:
            continue
        rows.append(
            {
                "period_start": r.period_start,
                "period_end": r.period_end,
                "platform": st.platform.name,
                "driver": r.driver.full_name,
                "vehicle": r.vehicle.internal_code,
                "status": "معتمد" if st.status is RecordStatus.APPROVED else "بانتظار المراجعة",
                "trips": st.trips_count,
                "gross": fc.money(st.gross_earnings),
                "fees": fc.money(st.platform_fees),
                "net": fc.money(st.net_earnings),
                "minutes": r.ride_hailing_minutes,
                "odometer_km": r.odometer_km,
                "net_per_hour": r.net_per_hour,
                "flags": "، ".join(text for _, text in r.flags),
            }
        )
    return ReportResult(
        Table(
            [
                Column("period_start", "من", "date"),
                Column("period_end", "إلى", "date"),
                Column("platform", "المنصة"),
                Column("driver", "السائق"),
                Column("vehicle", "المركبة"),
                Column("status", "الحالة"),
                Column("trips", "الرحلات", "number", total=True),
                Column("gross", "إجمالي الأرباح", "money", total=True),
                Column("fees", "عمولة المنصة", "money", total=True),
                Column("net", "الصافي", "money", total=True),
                Column("minutes", "دقائق التشغيل", "minutes", total=True),
                Column("odometer_km", "كم العداد", "km", total=True),
                Column("net_per_hour", "الصافي/ساعة", "money"),
                Column("flags", "ملاحظات المطابقة"),
            ],
            rows,
        ),
        summaries=[
            (
                "أيام نقل ذكي بدون كشف منصة",
                Table(
                    [
                        Column("driver", "السائق"),
                        Column("vehicle", "المركبة"),
                        Column("period_start", "من", "date"),
                        Column("period_end", "إلى", "date"),
                        Column("minutes", "دقائق التشغيل", "minutes", total=True),
                    ],
                    [
                        {
                            "driver": u.driver.full_name,
                            "vehicle": u.vehicle.internal_code,
                            "period_start": u.period_start,
                            "period_end": u.period_end,
                            "minutes": u.ride_hailing_minutes,
                        }
                        for u in uncovered
                    ],
                ),
            )
        ],
        notes=[
            "الكشوف تُدخل يدويًا من بيانات المنصة؛ لا يوجد ربط آلي.",
            "تشمل الكشوف المعتمدة وبانتظار المراجعة (الحالة في عمود منفصل).",
        ],
    )


def revenue_report(db: Session, f: Filters) -> ReportResult:
    stmt = (
        select(RevenueEntry)
        .options(selectinload(RevenueEntry.receipts))
        .where(
            RevenueEntry.status == RecordStatus.APPROVED,
            RevenueEntry.occurred_on >= f.date_from,
            RevenueEntry.occurred_on <= f.date_to,
        )
    )
    if f.vehicle_id:
        stmt = stmt.where(RevenueEntry.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(RevenueEntry.driver_id == f.driver_id)
    if f.operation_type_id:
        stmt = stmt.where(RevenueEntry.operation_type_id == f.operation_type_id)
    entries = _limit(list(db.scalars(stmt.order_by(RevenueEntry.occurred_on)).all()))
    rows: list[dict[str, Any]] = [
        {
            "day": e.occurred_on,
            "kind": REVENUE_KIND_AR.get(e.kind.value, e.kind.value),
            "vehicle": e.vehicle.internal_code,
            "driver": e.driver.full_name if e.driver else None,
            "amount": fc.money(e.amount),
            "fees": fc.money(e.fees_withheld),
            "net": fc.money(revenue_service.net_amount(e)),
            "received": fc.money(revenue_service.received(e)),
            "outstanding": fc.money(revenue_service.outstanding(e)),
            "reference": e.reference,
        }
        for e in entries
    ]
    return ReportResult(
        Table(
            [
                Column("day", "التاريخ", "date"),
                Column("kind", "النوع"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("amount", "المبلغ", "money", total=True),
                Column("fees", "عمولة/خصم", "money", total=True),
                Column("net", "الصافي", "money", total=True),
                Column("received", "المستلم", "money", total=True),
                Column("outstanding", "المتبقي", "money", total=True),
                Column("reference", "المرجع"),
            ],
            rows,
        ),
        summaries=[("حسب النوع", _group(rows, "kind", "النوع", ["amount", "net", "received"]))],
        notes=[APPROVED_ONLY, "إيرادات النقل الذكي تأتي من كشوف المنصات المعتمدة فقط."],
    )


_GROUP_LABELS = {
    "amount": "المبلغ",
    "net": "الصافي",
    "received": "المستلم",
    "total": "الإجمالي",
    "quantity": "الكمية",
}


def _group(rows: list[dict[str, Any]], key: str, label: str, money: list[str]) -> Table:
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        g = groups.setdefault(r[key], {key: r[key], "count": 0, **{m: Decimal("0") for m in money}})
        g["count"] += 1
        for m in money:
            g[m] += Decimal(r[m] or 0)
    for g in groups.values():
        for m in money:
            g[m] = fc.money(g[m])
    return Table(
        [
            Column(key, label),
            Column("count", "عدد السجلات", "number", total=True),
            *(Column(m, _GROUP_LABELS[m], "money", total=True) for m in money),
        ],
        sorted(groups.values(), key=lambda g: str(g[key])),
    )


def expenses_report(db: Session, f: Filters) -> ReportResult:
    stmt = select(Expense).where(
        Expense.status == RecordStatus.APPROVED,
        Expense.occurred_at >= f.start,
        Expense.occurred_at < f.end,
    )
    if f.vehicle_id:
        stmt = stmt.where(Expense.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(Expense.driver_id == f.driver_id)
    if f.category_id:
        stmt = stmt.where(Expense.category_id == f.category_id)
    items = _limit(list(db.scalars(stmt.order_by(Expense.occurred_at)).all()))
    rows: list[dict[str, Any]] = [
        {
            "occurred_at": e.occurred_at,
            "vehicle": e.vehicle.internal_code,
            "driver": e.driver.full_name if e.driver else None,
            "category": e.category.name_ar,
            "amount": fc.money(e.amount),
            "paid_by": PAID_BY_AR.get(e.paid_by.value, e.paid_by.value),
            "vendor": e.vendor,
        }
        for e in items
    ]
    return ReportResult(
        Table(
            [
                Column("occurred_at", "الوقت", "datetime"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("category", "التصنيف"),
                Column("amount", "المبلغ", "money", total=True),
                Column("paid_by", "الدفع بواسطة"),
                Column("vendor", "المورد"),
            ],
            rows,
        ),
        summaries=[("حسب التصنيف", _group(rows, "category", "التصنيف", ["amount"]))],
        notes=[APPROVED_ONLY],
    )


def fuel_report(db: Session, f: Filters) -> ReportResult:
    stmt = select(FuelTransaction).where(
        FuelTransaction.status == RecordStatus.APPROVED,
        FuelTransaction.occurred_at >= f.start,
        FuelTransaction.occurred_at < f.end,
    )
    if f.vehicle_id:
        stmt = stmt.where(FuelTransaction.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(FuelTransaction.driver_id == f.driver_id)
    if f.fuel_type_id:
        stmt = stmt.where(FuelTransaction.fuel_type_id == f.fuel_type_id)
    items = _limit(list(db.scalars(stmt.order_by(FuelTransaction.occurred_at)).all()))
    rows: list[dict[str, Any]] = [
        {
            "occurred_at": t.occurred_at,
            "vehicle": t.vehicle.internal_code,
            "driver": t.driver.full_name if t.driver else None,
            "fuel_type": t.fuel_type.name_ar,
            "quantity": t.quantity,
            "unit": UNIT_AR.get(t.unit.value, t.unit.value),
            "unit_price": t.unit_price,
            "total": fc.money(t.total_amount),
            "odometer_km": t.odometer_km,
            "vendor": t.vendor,
        }
        for t in items
    ]
    by_type: dict[str, dict[str, Any]] = {}
    for r in rows:
        g = by_type.setdefault(
            r["fuel_type"],
            {
                "fuel_type": r["fuel_type"],
                "unit": r["unit"],
                "count": 0,
                "quantity": Decimal("0"),
                "total": Decimal("0"),
            },
        )
        g["count"] += 1
        g["quantity"] += r["quantity"]
        g["total"] += r["total"]
    for g in by_type.values():
        g["total"] = fc.money(g["total"])
    return ReportResult(
        Table(
            [
                Column("occurred_at", "الوقت", "datetime"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("fuel_type", "النوع"),
                Column("quantity", "الكمية", "number"),
                Column("unit", "الوحدة"),
                Column("unit_price", "سعر الوحدة", "number"),
                Column("total", "الإجمالي", "money", total=True),
                Column("odometer_km", "العداد"),
                Column("vendor", "المحطة/المورد"),
            ],
            rows,
        ),
        summaries=[
            (
                "حسب النوع",
                Table(
                    [
                        Column("fuel_type", "النوع"),
                        Column("unit", "الوحدة"),
                        Column("count", "عدد السجلات", "number", total=True),
                        Column("quantity", "الكمية", "number"),
                        Column("total", "الإجمالي", "money", total=True),
                    ],
                    sorted(by_type.values(), key=lambda g: g["fuel_type"]),
                ),
            )
        ],
        notes=[
            APPROVED_ONLY,
            "الزيوت والمستهلكات أنواع مستقلة ولا تُجمع مع كميات الوقود (وحدات مختلفة).",
        ],
    )


PERIOD_AR = {"shift": "وردية", "day": "يوم", "week": "أسبوع", "month": "شهر"}


def fuel_efficiency_report(db: Session, f: Filters) -> ReportResult:
    """km per litre/unit, L/100 km and EGP/km by shift, day, week or month (U13)."""
    found, unplaced = fuel_efficiency.compute(
        db,
        f.date_from,
        f.date_to,
        period=f.period,
        vehicle_id=f.vehicle_id,
        fuel_type_id=f.fuel_type_id,
    )
    rows: list[dict[str, Any]] = []
    for r in _limit(found):
        if r.distance_missing:
            note = "قراءة عداد ناقصة في وردية أو أكثر"
        elif r.distance_km == 0:
            note = "لا توجد مسافة مسجلة"
        elif r.mixed_fuel:
            note = "وقود مختلط: المسافة مشتركة، كم/وحدة تقريبي؛ قارن بالتكلفة لكل كم"
        else:
            note = None
        lines: list[fuel_efficiency.FuelLine | None] = list(r.fuels.values()) or [None]
        for line in lines:
            rows.append(
                {
                    "period_start": r.period_start,
                    "vehicle": r.vehicle_code,
                    "shifts": r.shifts,
                    "distance_km": r.distance_km,
                    "fuel_type": line.fuel_type if line else "—",
                    "unit": UNIT_AR.get(line.unit.value, line.unit.value) if line else None,
                    "quantity": line.quantity if line else None,
                    "amount": line.amount if line else None,
                    "km_per_unit": line.km_per_unit if line else None,
                    "litres_per_100km": line.litres_per_100km if line else None,
                    "egp_per_km": line.egp_per_km if line else None,
                    "period_egp_per_km": r.egp_per_km,
                    "note": note if line else "لا يوجد وقود معتمد في الفترة",
                }
            )
    notes = [
        APPROVED_ONLY,
        "المسافة من قراءات العداد للورديات المنتهية؛ الوقود من أنواع «وقود» فقط "
        "(الزيوت والمستهلكات خارج حساب الكفاءة).",
        "الشراء ليس استهلاكًا لحظيًا: أرقام الوردية الواحدة تقريبية، والأسبوع والشهر أدق.",
        "لا تُجمع كميات وحدات مختلفة؛ الغاز يظهر بالوحدة المسجلة (م³ أو كجم).",
    ]
    if unplaced:
        notes.append(f"{unplaced} عملية شراء غير مرتبطة بوردية لا تظهر في العرض حسب الوردية.")
    return ReportResult(
        Table(
            [
                Column("period_start", f"بداية ال{PERIOD_AR[f.period]}", "date"),
                Column("vehicle", "المركبة"),
                Column("shifts", "الورديات", "number"),
                Column("distance_km", "المسافة (كم)", "km"),
                Column("fuel_type", "الوقود"),
                Column("unit", "الوحدة"),
                Column("quantity", "الكمية", "number"),
                Column("amount", "التكلفة", "money", total=True),
                Column("km_per_unit", "كم لكل وحدة", "number"),
                Column("litres_per_100km", "لتر/100 كم", "number"),
                Column("egp_per_km", "ج.م/كم لهذا الوقود", "number"),
                Column("period_egp_per_km", "ج.م/كم لكل الوقود", "number"),
                Column("note", "ملاحظة"),
            ],
            rows,
        ),
        summaries=[
            (
                "حسب المركبة (كل الفترة)",
                Table(
                    [
                        Column("vehicle", "المركبة"),
                        Column("distance_km", "المسافة (كم)", "km", total=True),
                        Column("fuel_cost", "تكلفة الوقود", "money", total=True),
                        Column("egp_per_km", "ج.م/كم", "number"),
                    ],
                    fuel_efficiency.vehicle_totals(found),
                ),
            )
        ],
        notes=notes,
    )


_KIND_AR = {
    "RIDE_HAILING": "نقل ذكي",
    "FIXED_ROUTE": "خط ثابت",
    "SCHOOL_ROUTE": "دورة مدرسة",
    "PRIVATE_TRIP": "رحلة خاصة",
    "EMPLOYEE_TRANSPORT": "نقل موظفين",
    "OTHER": "أخرى",
}
_BASELINE_REASON_AR = {
    "incomplete_week": "أسبوع غير مكتمل البيانات (عداد ناقص أو مسافة قليلة)",
    "not_enough_history": "لا توجد أسابيع كافية للمقارنة",
}


def fuel_baselines_report(db: Session, f: Filters) -> ReportResult:
    """Each vehicle-week against its rolling fuel baselines (U14)."""
    settings = policies.effective_settings(db)
    found = fuel_baselines.assess(db, f.date_from, f.date_to, vehicle_id=f.vehicle_id)

    def base(b: fuel_baselines.Baseline) -> str | None:
        return f"{b.value} ({b.samples})" if b.value is not None else None

    rows = [
        {
            "week": a.week,
            "vehicle": a.vehicle_code,
            "operation": _KIND_AR.get(a.operation_kind.value) if a.operation_kind else None,
            "metric": "كم/وحدة" if a.metric == "km_per_unit" else "ج.م/كم",
            "fuel": a.fuel,
            "current": a.current,
            "historical": base(a.historical),
            "recent": base(a.recent),
            "peer": base(a.peer),
            "ratio": a.ratio,
            "status": fuel_baselines.STATUS_AR[a.status],
            "reason": _BASELINE_REASON_AR.get(a.reason or ""),
        }
        for a in _limit(found)
    ]
    return ReportResult(
        Table(
            [
                Column("week", "بداية الأسبوع", "date"),
                Column("vehicle", "المركبة"),
                Column("operation", "التشغيل الغالب"),
                Column("metric", "المقياس"),
                Column("fuel", "الوقود"),
                Column("current", "القيمة", "number"),
                Column("historical", "المعتاد للمركبة (أسابيع)"),
                Column("recent", "آخر الأسابيع (عدد)"),
                Column("peer", "مركبات بنفس التشغيل (عينات)"),
                Column("ratio", "أسوأ بـ (×)", "number"),
                Column("status", "النتيجة"),
                Column("reason", "سبب عدم الحكم"),
            ],
            rows,
        ),
        notes=[
            APPROVED_ONLY,
            "أسبوع بوقود واحد يُقارن بالكفاءة الفعلية (كم لكل وحدة) فلا يؤثر تغير سعر الوقود؛ "
            "الأسبوع المختلط يُقارن بالتكلفة لكل كم.",
            f"يلزم {settings.fuel_baseline_min_weeks} أسابيع صالحة على الأقل من تاريخ المركبة، "
            f"أو {settings.fuel_peer_min_samples} عينات من مركبات بنفس نوع التشغيل.",
            f"«{fuel_baselines.UNUSUAL_LABEL}» عند الأسوأ بـ "
            f"{settings.exception_fuel_ratio}× أو أكثر؛ سبب للمراجعة وليس حكمًا.",
        ],
    )


_LEDGER_COLUMNS = [
    ("earnings", "المستحقات", (LedgerEntryType.EARNING, LedgerEntryType.BONUS)),
    ("reimbursements", "تعويض مصروفات", (LedgerEntryType.REIMBURSEMENT,)),
    ("cash_collected", "نقدية بحوزة السائق", (LedgerEntryType.CASH_COLLECTED,)),
    ("cash_handover", "نقدية مُسلّمة", (LedgerEntryType.CASH_HANDOVER,)),
    ("advances", "سلف وخصومات", (LedgerEntryType.ADVANCE, LedgerEntryType.DEDUCTION)),
    ("payments", "مدفوعات للسائق", (LedgerEntryType.PAYMENT,)),
    ("adjustments", "تسويات يدوية", (LedgerEntryType.ADJUSTMENT,)),
]


def driver_statements(db: Session, f: Filters) -> ReportResult:
    stmt = select(Driver).order_by(Driver.full_name)
    if f.driver_id:
        stmt = stmt.where(Driver.id == f.driver_id)
    with_entries = set(
        db.scalars(
            select(DriverLedgerEntry.driver_id).where(
                DriverLedgerEntry.occurred_on >= f.date_from,
                DriverLedgerEntry.occurred_on <= f.date_to,
            )
        ).all()
    )
    rows: list[dict[str, Any]] = []
    for d in _limit(list(db.scalars(stmt).all())):
        totals = driver_ledger.statement(db, d.id, f.date_from, f.date_to)
        if d.id not in with_entries and totals.opening == 0:
            continue
        row: dict[str, Any] = {"driver": d.full_name, "opening": fc.money(totals.opening)}
        for key, _, types in _LEDGER_COLUMNS:
            row[key] = fc.money(
                sum((totals.by_type.get(t, Decimal("0")) for t in types), Decimal("0"))
            )
        row["closing"] = fc.money(totals.closing)
        rows.append(row)
    return ReportResult(
        Table(
            [
                Column("driver", "السائق"),
                Column("opening", "الرصيد الافتتاحي", "money", total=True),
                *(Column(k, label, "money", total=True) for k, label, _ in _LEDGER_COLUMNS),
                Column("closing", "الرصيد الختامي", "money", total=True),
            ],
            rows,
        ),
        notes=[
            "الرصيد = ما تستحقه الشركة للسائق؛ السالب يعني أن على السائق مبلغًا للشركة.",
            "القيود الملغاة لا تدخل في الأرصدة. التفاصيل في كشف حساب كل سائق.",
        ],
    )


def vehicle_profitability(db: Session, f: Filters) -> ReportResult:
    results, totals = profitability.compute(db, f.date_from, f.date_to, f.vehicle_id)
    rows: list[dict[str, Any]] = [
        {
            "vehicle": r["vehicle"]["name"],
            "shifts": r["shifts_count"],
            "odometer_km": r["odometer_km"],
            "gross_revenue": r["gross_revenue"],
            "platform_fees": r["platform_fees"],
            "fuel_cost": r["fuel_cost"],
            "consumables_cost": r["consumables_cost"],
            "maintenance_cost": r["maintenance_cost"],
            "other_expenses": r["other_expenses"],
            "driver_cost": r["driver_cost"],
            "net_operating_profit": r["net_operating_profit"],
            "cost_per_km": r["cost_per_km"],
            "warnings": "، ".join(
                w["message"] for w in r["warnings"] if w["code"] != "MAINTENANCE_SOURCES"
            ),
        }
        for r in results
    ]
    notes = [
        APPROVED_ONLY,
        "المبالغ ذات الفترة (العقود، الكشوف، مستحقات السائقين) موزعة بالأيام؛ "
        "تكلفة السائق موزعة على المركبات بدقائق القيادة.",
        "الصيانة = سجلات الصيانة المعتمدة + مصروفات تصنيفات الصيانة.",
    ]
    unallocated = totals.get("unallocated_driver_cost") or Decimal("0")
    if unallocated:
        notes.append(f"تكلفة سائقين غير موزعة على مركبة (بدون ورديات مسجلة): {unallocated}")
    return ReportResult(
        Table(
            [
                Column("vehicle", "المركبة"),
                Column("shifts", "الورديات", "number", total=True),
                Column("odometer_km", "كم العداد", "km", total=True),
                Column("gross_revenue", "الإيراد", "money", total=True),
                Column("platform_fees", "عمولات", "money", total=True),
                Column("fuel_cost", "الوقود", "money", total=True),
                Column("consumables_cost", "زيوت ومستهلكات", "money", total=True),
                Column("maintenance_cost", "الصيانة", "money", total=True),
                Column("other_expenses", "مصروفات أخرى", "money", total=True),
                Column("driver_cost", "تكلفة السائق", "money", total=True),
                Column("net_operating_profit", "صافي الربح التشغيلي", "money", total=True),
                Column("cost_per_km", "التكلفة/كم", "money"),
                Column("warnings", "بيانات ناقصة"),
            ],
            rows,
        ),
        notes=notes,
    )


def maintenance_report(db: Session, f: Filters) -> ReportResult:
    stmt = select(MaintenanceRecord).where(
        MaintenanceRecord.status == RecordStatus.APPROVED,
        MaintenanceRecord.performed_on >= f.date_from,
        MaintenanceRecord.performed_on <= f.date_to,
    )
    if f.vehicle_id:
        stmt = stmt.where(MaintenanceRecord.vehicle_id == f.vehicle_id)
    items = _limit(list(db.scalars(stmt.order_by(MaintenanceRecord.performed_on)).all()))
    rows: list[dict[str, Any]] = []
    for m in items:
        hours = (
            round((m.downtime_end - m.downtime_start).total_seconds() / 3600, 1)
            if m.downtime_start and m.downtime_end
            else None
        )
        rows.append(
            {
                "day": m.performed_on,
                "vehicle": m.vehicle.internal_code,
                "type": m.type.name_ar,
                "odometer_km": m.odometer_km,
                "vendor": m.vendor,
                "parts": fc.money(m.parts_cost),
                "labor": fc.money(m.labor_cost),
                "other": fc.money(m.other_cost),
                "total": fc.money(m.total_cost),
                "downtime_hours": hours,
            }
        )
    return ReportResult(
        Table(
            [
                Column("day", "التاريخ", "date"),
                Column("vehicle", "المركبة"),
                Column("type", "النوع"),
                Column("odometer_km", "العداد"),
                Column("vendor", "الورشة"),
                Column("parts", "قطع الغيار", "money", total=True),
                Column("labor", "المصنعية", "money", total=True),
                Column("other", "أخرى", "money", total=True),
                Column("total", "الإجمالي", "money", total=True),
                Column("downtime_hours", "ساعات التوقف", "number", total=True),
            ],
            rows,
        ),
        summaries=[("حسب النوع", _group(rows, "type", "النوع", ["total"]))],
        notes=[APPROVED_ONLY, "شراء الزيت يظهر في تقرير الوقود؛ تغييره يظهر هنا."],
    )


def exceptions_report(db: Session, f: Filters) -> ReportResult:
    stmt = select(OperationalException).where(
        OperationalException.occurred_at >= f.start,
        OperationalException.occurred_at < f.end,
        exception_service.visible_clause(f.viewer),
    )
    if f.vehicle_id:
        stmt = stmt.where(OperationalException.vehicle_id == f.vehicle_id)
    if f.driver_id:
        stmt = stmt.where(OperationalException.driver_id == f.driver_id)
    items = _limit(list(db.scalars(stmt.order_by(OperationalException.occurred_at)).all()))
    rows: list[dict[str, Any]] = [
        {
            "occurred_at": e.occurred_at,
            "rule": RULE_INFO[e.rule_code].title_ar if e.rule_code in RULE_INFO else e.rule_code,
            "label": EXC_LABEL_AR[e.label.value],
            "severity": SEVERITY_AR[e.severity.value],
            "status": EXC_STATUS_AR[e.status.value],
            "vehicle": e.vehicle.internal_code if e.vehicle else None,
            "driver": e.driver.full_name if e.driver else None,
            "summary": e.summary,
            "resolution": e.resolution,
        }
        for e in items
    ]
    by_rule: dict[str, dict[str, Any]] = {}
    for r in rows:
        g = by_rule.setdefault(r["rule"], {"rule": r["rule"], "count": 0, "open": 0})
        g["count"] += 1
        if r["status"] in (
            EXC_STATUS_AR["OPEN"],
            EXC_STATUS_AR["UNDER_REVIEW"],
            EXC_STATUS_AR["ESCALATED"],
        ):
            g["open"] += 1
    return ReportResult(
        Table(
            [
                Column("occurred_at", "الوقت", "datetime"),
                Column("rule", "القاعدة"),
                Column("label", "التصنيف"),
                Column("severity", "الأهمية"),
                Column("status", "المتابعة"),
                Column("vehicle", "المركبة"),
                Column("driver", "السائق"),
                Column("summary", "الوصف"),
                Column("resolution", "نتيجة المراجعة"),
            ],
            rows,
        ),
        summaries=[
            (
                "حسب القاعدة",
                Table(
                    [
                        Column("rule", "القاعدة"),
                        Column("count", "الحالات", "number", total=True),
                        Column("open", "تحتاج متابعة", "number", total=True),
                    ],
                    sorted(by_rule.values(), key=lambda g: -g["count"]),
                ),
            )
        ],
        notes=["كل حالة إشارة من قاعدة واضحة للمراجعة، وليست حكمًا أو دليلًا على مخالفة."],
    )


P = Permission
REPORTS: list[ReportDef] = [
    ReportDef(
        "daily_operations",
        "التشغيل اليومي",
        "الورديات بالمدة والتشغيل والمسافة بالعداد وGPS.",
        (P.SHIFTS_READ,),
        ("vehicle", "driver", "operation_type"),
        daily_operations,
    ),
    ReportDef(
        "route_loops",
        "دورات الخطوط الثابتة",
        "الدورات والاتجاهات المكتملة لكل تشغيل على مسار.",
        (P.OPERATIONS_READ, P.SHIFTS_READ),
        ("vehicle", "driver", "route", "operation_type"),
        route_loops,
    ),
    ReportDef(
        "school_runs",
        "دورات المدارس",
        "الدورات المجدولة وحالتها والتوقيت الفعلي.",
        (P.OPERATIONS_READ,),
        ("vehicle", "driver", "route"),
        school_runs,
    ),
    ReportDef(
        "expected_collection",
        "التحصيل المتوقع من الدورات",
        "المتوقع من الدورات المكتشفة مقابل التحصيل المسجل لكل مركبة ويوم.",
        (P.REVENUE_READ,),
        ("vehicle", "route"),
        expected_collection,
    ),
    ReportDef(
        "revenue_reconciliation",
        "مطابقة الإيرادات",
        "كل مصادر الإيراد لكل مركبة: الخط الثابت (متوقع/مسجل)، النقل الذكي "
        "(إجمالي/عمولة/نقدي/إلكتروني)، الرحلات الخاصة والعقود والتصحيحات مع تنبيهات الاكتمال.",
        (P.REVENUE_READ,),
        ("vehicle",),
        revenue_reconciliation_report,
    ),
    ReportDef(
        "fuel_efficiency",
        "كفاءة الوقود",
        "كم لكل لتر أو وحدة غاز، لتر/100 كم والتكلفة لكل كم "
        "حسب الوردية أو اليوم أو الأسبوع أو الشهر.",
        (P.FUEL_READ, P.SHIFTS_READ),
        ("vehicle", "fuel_type", "period"),
        fuel_efficiency_report,
    ),
    ReportDef(
        "fuel_baselines",
        "خط الأساس لاستهلاك الوقود",
        "كل أسبوع لكل مركبة مقابل المعتاد لها ولآخر أسابيعها ولمركبات بنفس نوع التشغيل.",
        (P.FUEL_READ, P.SHIFTS_READ),
        ("vehicle",),
        fuel_baselines_report,
    ),
    ReportDef(
        "ride_hailing",
        "النقل الذكي",
        "كشوف المنصات مع مطابقتها بوقت ومسافة التشغيل المسجل.",
        (P.REVENUE_READ,),
        ("vehicle", "driver"),
        ride_hailing_report,
    ),
    ReportDef(
        "revenue",
        "الإيرادات",
        "الإيرادات المعتمدة والمستلم والمتبقي.",
        (P.REVENUE_READ,),
        ("vehicle", "driver", "operation_type"),
        revenue_report,
    ),
    ReportDef(
        "expenses",
        "المصروفات",
        "المصروفات المعتمدة حسب التصنيف.",
        (P.EXPENSES_READ,),
        ("vehicle", "driver", "category"),
        expenses_report,
    ),
    ReportDef(
        "fuel",
        "الغاز والبنزين والزيوت",
        "سجلات الوقود والزيوت المعتمدة حسب النوع.",
        (P.FUEL_READ,),
        ("vehicle", "driver", "fuel_type"),
        fuel_report,
    ),
    ReportDef(
        "driver_statements",
        "حسابات السائقين",
        "أرصدة وحركة حساب كل سائق في الفترة.",
        (P.SETTLEMENTS_READ,),
        ("driver",),
        driver_statements,
    ),
    ReportDef(
        "vehicle_profitability",
        "ربحية المركبات",
        "الإيراد والتكاليف وصافي الربح لكل مركبة.",
        (P.PROFITABILITY_READ,),
        ("vehicle",),
        vehicle_profitability,
    ),
    ReportDef(
        "gps_odometer",
        "مطابقة العداد وGPS",
        "مسافة العداد مقابل GPS لكل وردية منتهية، مع الحد المسموح وفصل البيانات الناقصة.",
        (P.SHIFTS_READ, P.TRACKING_READ),
        ("vehicle", "driver"),
        gps_odometer,
    ),
    ReportDef(
        "exceptions",
        "حالات المراجعة",
        "الحالات المكتشفة ونتيجة مراجعتها.",
        (P.EXCEPTIONS_READ,),
        ("vehicle", "driver"),
        exceptions_report,
    ),
    ReportDef(
        "maintenance",
        "الصيانة",
        "سجلات الصيانة المعتمدة وتكاليفها والتوقف.",
        (P.MAINTENANCE_READ,),
        ("vehicle",),
        maintenance_report,
    ),
    *profit_reports.REPORTS,
]
BY_CODE = {r.code: r for r in REPORTS}


def can_view(user: User, report: ReportDef) -> bool:
    return has_permission(user.role, P.REPORTS_READ) and all(
        has_permission(user.role, p) for p in report.permissions
    )


def available(user: User) -> list[ReportDef]:
    return [r for r in REPORTS if can_view(user, r)]


def run(db: Session, user: User, code: str, filters: Filters) -> tuple[ReportDef, ReportResult]:
    report = BY_CODE.get(code)
    if report is None:
        raise NotFoundError("التقرير غير موجود")
    # Backend check: the report needs the permissions of the data it shows.
    if not can_view(user, report):
        raise PermissionDenied()
    if filters.date_to < filters.date_from:
        raise field_error("date_to", "تاريخ النهاية قبل تاريخ البداية")
    if (filters.date_to - filters.date_from).days >= MAX_DAYS:
        raise field_error("date_to", "الفترة القصوى سنة واحدة")
    filters.viewer = user
    return report, report.build(db, filters)


# --- CSV ----------------------------------------------------------------------

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: Any, kind: ColumnType) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(get_settings().tz).strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(fc.money(value)) if kind == "money" else str(value)
    text = str(value)
    # Spreadsheet formula injection: text cells never start with a formula sign.
    if kind == "text" and text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def to_csv(report: ReportDef, result: ReportResult) -> str:
    buf = io.StringIO()
    # BOM so Excel opens Arabic text as UTF-8.
    buf.write("﻿")
    writer = csv.writer(buf)
    cols = result.table.columns
    writer.writerow([c.label for c in cols])
    for row in result.table.rows:
        writer.writerow([_cell(row.get(c.key), c.type) for c in cols])
    totals = result.table.totals()
    if totals:
        writer.writerow(
            ["الإجمالي" if i == 0 else _cell(totals.get(c.key), c.type) for i, c in enumerate(cols)]
        )
    return buf.getvalue()


# --- Excel --------------------------------------------------------------------


def _xlsx_value(value: Any, kind: ColumnType) -> Any:
    """Numbers stay numbers, so the sheet can sum them; text is never a formula."""
    if value is None:
        return None
    if kind == "money":
        return fc.money(Decimal(value))
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, int | float | Decimal):
        return value
    return _cell(value, kind)


def to_xlsx(report: ReportDef, result: ReportResult) -> bytes:
    """One right-to-left sheet for the rows and one per summary."""
    book = Workbook()
    first = book.active
    assert first is not None  # noqa: S101 - a new workbook has a sheet
    tables = [(report.title, result.table), *result.summaries]
    for n, (title, table) in enumerate(tables):
        sheet = first if n == 0 else book.create_sheet()
        # Excel refuses these characters and names over 31 characters.
        sheet.title = f"{n + 1} {re.sub(r'[][:*?/' + chr(92) * 2 + ']', ' ', title)}"[:31]
        sheet.sheet_view.rightToLeft = True
        sheet.freeze_panes = "A2"
        sheet.append([c.label for c in table.columns])
        for row in table.rows:
            sheet.append([_xlsx_value(row.get(c.key), c.type) for c in table.columns])
        totals = table.totals()
        if totals and table.rows:
            sheet.append(
                [
                    "الإجمالي" if i == 0 else _xlsx_value(totals.get(c.key), c.type)
                    for i, c in enumerate(table.columns)
                ]
            )
        for i, c in enumerate(table.columns, start=1):
            letter = get_column_letter(i)
            sheet.column_dimensions[letter].width = 18
            sheet[f"{letter}1"].font = Font(bold=True)
            if c.type == "money":
                for cell in sheet[letter][1:]:
                    cell.number_format = "#,##0.00"
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


__all__ = [
    "BY_CODE",
    "REPORTS",
    "Column",
    "Filters",
    "ReportDef",
    "ReportResult",
    "Table",
    "available",
    "can_view",
    "run",
    "to_csv",
    "to_xlsx",
]
