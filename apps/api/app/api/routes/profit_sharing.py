"""Profit sharing: day review, terms, ownership, weekly and monthly closes."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from sqlalchemy import select

from app.api.deps import CurrentSession, DbSession, require_permissions
from app.core.permissions import Permission
from app.core.time import local_today, week_start
from app.models.profit import (
    DayLogStatus,
    OwnershipVersion,
    Shareholder,
    VehiclePool,
)
from app.models.user import User
from app.schemas.common import Page, PageParams, page_params
from app.schemas.finance import Ref
from app.schemas.profit import (
    AllocationIn,
    DayLogDetail,
    DayLogOut,
    DayOpenIn,
    DistributionOut,
    EditApproveIn,
    MonthCloseIn,
    MonthOut,
    OwnershipIn,
    OwnershipOut,
    OwnershipVersionOut,
    PoolIn,
    PoolMemberEndIn,
    PoolMemberIn,
    PoolMemberOut,
    PoolOut,
    PoolUpdate,
    ReasonIn,
    ReinvestmentEntryOut,
    ReinvestmentSummaryOut,
    ShareholderIn,
    ShareholderOut,
    ShareholderUpdate,
    ShareOut,
    TermsEndIn,
    TermsIn,
    TermsOut,
    WeekCloseIn,
    WeekOut,
    WeekPayIn,
)
from app.services import day_logs, monthly_closes, ownership, profit_views, weekly_closes
from app.services import finance_common as fc
from app.services.day_logs import Edit, NewLine
from app.services.ownership import Unit

router = APIRouter(tags=["profit-sharing"])

P = Permission
RevenueReader = Annotated[User, Depends(require_permissions(P.REVENUE_READ, P.EXPENSES_READ))]
DayReviewer = Annotated[User, Depends(require_permissions(P.REVENUE_APPROVE, P.EXPENSES_APPROVE))]
WeekReader = Annotated[User, Depends(require_permissions(P.SETTLEMENTS_READ))]
WeekCloser = Annotated[User, Depends(require_permissions(P.SETTLEMENTS_FINALIZE))]
OwnerReader = Annotated[User, Depends(require_permissions(P.OWNERSHIP_READ))]
OwnerManager = Annotated[User, Depends(require_permissions(P.OWNERSHIP_MANAGE))]
Distributor = Annotated[User, Depends(require_permissions(P.PROFIT_DISTRIBUTE))]


# --- Day review -------------------------------------------------------------------


@router.get("/profit/day-logs", response_model=Page[DayLogOut])
def list_day_logs(
    _: RevenueReader,
    db: DbSession,
    params: Annotated[PageParams, Depends(page_params)],
    status: DayLogStatus | None = None,
    vehicle_id: uuid.UUID | None = None,
    driver_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Page[DayLogOut]:
    logs, total = day_logs.list_logs(
        db,
        params,
        status=status,
        vehicle_id=vehicle_id,
        driver_id=driver_id,
        date_from=date_from,
        date_to=date_to,
    )
    return Page(
        items=profit_views.day_log_outs(db, logs),
        total=total,
        page=params.page,
        page_size=params.page_size,
    )


@router.post("/profit/day-logs", response_model=DayLogDetail, status_code=status.HTTP_201_CREATED)
def open_day_log(body: DayOpenIn, actor: DayReviewer, db: DbSession) -> DayLogDetail:
    """Review a day whose records the office entered itself."""
    log = day_logs.open_day(
        db,
        actor=actor,
        vehicle_id=body.vehicle_id,
        day=body.service_date,
        day_status=body.day_status,
    )
    return profit_views.day_log_detail(db, log)


@router.get("/profit/day-logs/{log_id}", response_model=DayLogDetail)
def get_day_log(log_id: uuid.UUID, _: RevenueReader, db: DbSession) -> DayLogDetail:
    return profit_views.day_log_detail(db, day_logs.get(db, log_id))


@router.post("/profit/day-logs/{log_id}/approve", response_model=DayLogDetail)
def approve_day_log(log_id: uuid.UUID, actor: DayReviewer, db: DbSession) -> DayLogDetail:
    return profit_views.day_log_detail(db, day_logs.approve(db, actor=actor, log_id=log_id))


@router.post("/profit/day-logs/{log_id}/edit-approve", response_model=DayLogDetail)
def edit_and_approve_day_log(
    log_id: uuid.UUID, body: EditApproveIn, actor: DayReviewer, db: DbSession
) -> DayLogDetail:
    """«تعديل واعتماد»: every changed field is kept in the audit log."""
    log = day_logs.edit_and_approve(
        db,
        actor=actor,
        log_id=log_id,
        edits=[Edit(**e.model_dump()) for e in body.edits],
        lines=[NewLine(**n.model_dump()) for n in body.lines],
        reason=body.reason,
        day_status=body.day_status,
        then_approve=body.approve,
    )
    return profit_views.day_log_detail(db, log)


@router.post("/profit/day-logs/{log_id}/return", response_model=DayLogDetail)
def return_day_log(
    log_id: uuid.UUID, body: ReasonIn, actor: DayReviewer, db: DbSession
) -> DayLogDetail:
    """«إعادة للسائق»: the close-out is voided and the driver sends it again."""
    log = day_logs.return_to_driver(db, actor=actor, log_id=log_id, reason=body.reason)
    return profit_views.day_log_detail(db, log)


@router.post("/profit/day-logs/{log_id}/reopen", response_model=DayLogDetail)
def reopen_day_log(
    log_id: uuid.UUID, body: ReasonIn, actor: DayReviewer, db: DbSession
) -> DayLogDetail:
    log = day_logs.reopen(db, actor=actor, log_id=log_id, reason=body.reason)
    return profit_views.day_log_detail(db, log)


# --- Terms --------------------------------------------------------------------------


@router.get("/vehicles/{vehicle_id}/profit-terms", response_model=list[TermsOut])
def list_terms(vehicle_id: uuid.UUID, _: OwnerReader, db: DbSession) -> list[Any]:
    return ownership.list_terms(db, vehicle_id)


@router.post(
    "/vehicles/{vehicle_id}/profit-terms",
    response_model=TermsOut,
    status_code=status.HTTP_201_CREATED,
)
def set_terms(vehicle_id: uuid.UUID, body: TermsIn, actor: OwnerManager, db: DbSession) -> Any:
    return ownership.set_terms(db, actor=actor, vehicle_id=vehicle_id, **body.model_dump())


@router.post("/vehicles/{vehicle_id}/profit-terms/end", response_model=TermsOut)
def end_terms(vehicle_id: uuid.UUID, body: TermsEndIn, actor: OwnerManager, db: DbSession) -> Any:
    return ownership.end_terms(db, actor=actor, vehicle_id=vehicle_id, last_day=body.last_day)


# --- Shareholders -------------------------------------------------------------------


@router.get("/shareholders", response_model=list[ShareholderOut])
def list_shareholders(_: OwnerReader, db: DbSession) -> Any:
    return db.scalars(
        select(Shareholder).order_by(Shareholder.is_active.desc(), Shareholder.full_name)
    ).all()


@router.post("/shareholders", response_model=ShareholderOut, status_code=status.HTTP_201_CREATED)
def create_shareholder(body: ShareholderIn, actor: OwnerManager, db: DbSession) -> Any:
    return ownership.save_shareholder(db, actor=actor, fields=body.model_dump())


@router.patch("/shareholders/{shareholder_id}", response_model=ShareholderOut)
def update_shareholder(
    shareholder_id: uuid.UUID, body: ShareholderUpdate, actor: OwnerManager, db: DbSession
) -> Any:
    return ownership.save_shareholder(
        db,
        actor=actor,
        fields=_given(body.model_dump(exclude_unset=True), "full_name", "is_active"),
        shareholder_id=shareholder_id,
    )


def _given(fields: dict[str, Any], *required: str) -> dict[str, Any]:
    """Drop explicit nulls of columns that cannot be empty."""
    return {k: v for k, v in fields.items() if v is not None or k not in required}


@router.get(
    "/shareholders/{shareholder_id}/reinvestments", response_model=list[ReinvestmentEntryOut]
)
def shareholder_reinvestments(
    shareholder_id: uuid.UUID, _: OwnerReader, db: DbSession
) -> list[ReinvestmentEntryOut]:
    """«سجل إعادة الاستثمار»: every change, with the running total."""
    return profit_views.reinvestment_ledger(db, shareholder_id)


# --- Pools --------------------------------------------------------------------------


def _pool_out(db: DbSession, pool: VehiclePool) -> PoolOut:
    return PoolOut(
        id=pool.id,
        name=pool.name,
        notes=pool.notes,
        is_active=pool.is_active,
        members=[
            PoolMemberOut(
                vehicle=Ref(id=m.vehicle_id, name=m.vehicle.internal_code),
                effective_from=m.effective_from,
                effective_to=m.effective_to,
            )
            for m in ownership.members(db, pool.id)
        ],
    )


@router.get("/vehicle-pools", response_model=list[PoolOut])
def list_pools(_: OwnerReader, db: DbSession) -> list[PoolOut]:
    pools = db.scalars(
        select(VehiclePool).order_by(VehiclePool.is_active.desc(), VehiclePool.name)
    ).all()
    return [_pool_out(db, p) for p in pools]


@router.post("/vehicle-pools", response_model=PoolOut, status_code=status.HTTP_201_CREATED)
def create_pool(body: PoolIn, actor: OwnerManager, db: DbSession) -> PoolOut:
    return _pool_out(db, ownership.save_pool(db, actor=actor, fields=body.model_dump()))


@router.patch("/vehicle-pools/{pool_id}", response_model=PoolOut)
def update_pool(
    pool_id: uuid.UUID, body: PoolUpdate, actor: OwnerManager, db: DbSession
) -> PoolOut:
    fields = _given(body.model_dump(exclude_unset=True), "name", "is_active")
    return _pool_out(db, ownership.save_pool(db, actor=actor, fields=fields, pool_id=pool_id))


@router.post("/vehicle-pools/{pool_id}/vehicles", response_model=PoolOut)
def add_pool_vehicle(
    pool_id: uuid.UUID, body: PoolMemberIn, actor: OwnerManager, db: DbSession
) -> PoolOut:
    member = ownership.add_member(db, actor=actor, pool_id=pool_id, **body.model_dump())
    pool = fc.fetch(db, VehiclePool, member.pool_id, "المجموعة غير موجودة")
    return _pool_out(db, pool)


@router.post("/vehicle-pools/{pool_id}/vehicles/{vehicle_id}/remove", response_model=PoolOut)
def remove_pool_vehicle(
    pool_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    body: PoolMemberEndIn,
    actor: OwnerManager,
    db: DbSession,
) -> PoolOut:
    ownership.remove_member(
        db, actor=actor, pool_id=pool_id, vehicle_id=vehicle_id, from_month=body.from_month
    )
    return _pool_out(db, fc.fetch(db, VehiclePool, pool_id, "المجموعة غير موجودة"))


# --- Ownership ----------------------------------------------------------------------


def _version_out(v: OwnershipVersion) -> OwnershipVersionOut:
    return OwnershipVersionOut(
        id=v.id,
        management_fee_percent=v.management_fee_percent,
        effective_from=v.effective_from,
        effective_to=v.effective_to,
        shares=[
            ShareOut(
                shareholder=Ref(id=s.shareholder_id, name=s.shareholder.full_name),
                percentage=s.percentage,
            )
            for s in sorted(v.shares, key=lambda s: s.position)
        ],
    )


def _ownership_out(db: DbSession, unit: Unit) -> OwnershipOut:
    return OwnershipOut(
        vehicle_id=unit.vehicle_id,
        pool_id=unit.pool_id,
        outstanding_loss=ownership.outstanding_loss(db, unit),
        versions=[_version_out(v) for v in ownership.versions(db, unit)],
    )


@router.get("/profit/ownership", response_model=OwnershipOut)
def get_ownership(
    _: OwnerReader,
    db: DbSession,
    vehicle_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
) -> OwnershipOut:
    return _ownership_out(db, Unit(vehicle_id=vehicle_id, pool_id=pool_id))


@router.post("/profit/ownership", response_model=OwnershipOut, status_code=status.HTTP_201_CREATED)
def set_ownership(body: OwnershipIn, actor: OwnerManager, db: DbSession) -> OwnershipOut:
    """New owners from a month on; the percentages must total exactly 100.00."""
    unit = Unit(vehicle_id=body.vehicle_id, pool_id=body.pool_id)
    ownership.set_ownership(
        db,
        actor=actor,
        unit=unit,
        effective_from=body.effective_from,
        management_fee_percent=body.management_fee_percent,
        shares=[(s.shareholder_id, s.percentage) for s in body.shares],
    )
    return _ownership_out(db, unit)


# --- Weekly driver close --------------------------------------------------------------


@router.get("/profit/weeks", response_model=list[WeekOut])
def list_weeks(_: WeekReader, db: DbSession, period_start: date | None = None) -> list[WeekOut]:
    """Each driver's week (Saturday to Friday), closed or as it stands."""
    return profit_views.weeks(db, period_start or week_start(local_today()))


@router.post("/profit/weeks/close", response_model=WeekOut, status_code=status.HTTP_201_CREATED)
def close_week(body: WeekCloseIn, actor: WeekCloser, db: DbSession) -> WeekOut:
    record = weekly_closes.close(
        db, actor=actor, driver_id=body.driver_id, period_start=body.period_start
    )
    return profit_views.closed_week(db, record)


@router.post("/profit/weeks/{close_id}/pay", response_model=WeekOut)
def pay_week(
    close_id: uuid.UUID, body: WeekPayIn, actor: WeekCloser, session: CurrentSession, db: DbSession
) -> WeekOut:
    record = weekly_closes.pay(
        db, actor=actor, close_id=close_id, session=session, **body.model_dump()
    )
    return profit_views.closed_week(db, record)


@router.post("/profit/weeks/{close_id}/void", response_model=WeekOut)
def void_week(
    close_id: uuid.UUID, body: ReasonIn, actor: WeekCloser, session: CurrentSession, db: DbSession
) -> WeekOut:
    record = weekly_closes.void(
        db, actor=actor, close_id=close_id, reason=body.reason, session=session
    )
    return profit_views.closed_week(db, record)


# --- Monthly shareholder close ----------------------------------------------------------


@router.get("/profit/months", response_model=list[MonthOut])
def list_months(_: OwnerReader, db: DbSession, month: date | None = None) -> list[MonthOut]:
    """Each pool and standalone vehicle, closed or as it stands."""
    return profit_views.months(db, (month or local_today()).replace(day=1))


@router.post("/profit/months/close", response_model=MonthOut, status_code=status.HTTP_201_CREATED)
def close_month(body: MonthCloseIn, actor: Distributor, db: DbSession) -> MonthOut:
    unit = Unit(vehicle_id=body.vehicle_id, pool_id=body.pool_id)
    return profit_views.closed_month(
        monthly_closes.close(db, actor=actor, unit=unit, month=body.month)
    )


@router.get("/profit/months/{close_id}", response_model=MonthOut)
def get_month(close_id: uuid.UUID, _: OwnerReader, db: DbSession) -> MonthOut:
    return profit_views.closed_month(monthly_closes.get(db, close_id))


@router.post("/profit/months/{close_id}/void", response_model=MonthOut)
def void_month(
    close_id: uuid.UUID, body: ReasonIn, actor: Distributor, session: CurrentSession, db: DbSession
) -> MonthOut:
    record = monthly_closes.void(
        db, actor=actor, close_id=close_id, reason=body.reason, session=session
    )
    return profit_views.closed_month(record)


@router.post("/profit/distributions/{distribution_id}/allocate", response_model=DistributionOut)
def allocate_distribution(
    distribution_id: uuid.UUID, body: AllocationIn, actor: Distributor, db: DbSession
) -> DistributionOut:
    """«تم صرفه» and «إعادة استثمار»: together they equal the amount due."""
    line = monthly_closes.allocate(
        db,
        actor=actor,
        distribution_id=distribution_id,
        paid_out=body.paid_out_amount,
        reinvested=body.reinvested_amount,
        note=body.note,
    )
    return profit_views.distribution_out(line)


@router.get("/profit/reinvestment", response_model=ReinvestmentSummaryOut)
def reinvestment_summary(
    _: OwnerReader, db: DbSession, month: date | None = None
) -> ReinvestmentSummaryOut:
    return profit_views.reinvestment_summary(db, (month or local_today()).replace(day=1))
