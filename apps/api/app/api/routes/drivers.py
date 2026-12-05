"""Driver endpoints."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import CurrentSession, DbSession, require_permissions
from app.api.presenters import assignment_out, driver_out
from app.api.routes.auth import limit_sensitive_action
from app.api.routes.vehicles import SECTION_PERMISSIONS, TimelineItemOut
from app.core.permissions import Permission, has_permission
from app.core.time import local_today
from app.models.driver import DriverCompensationPlan, EmploymentStatus
from app.models.user import User
from app.schemas.assignment import AssignmentOut
from app.schemas.common import Message, Page, PageParams, page_params
from app.schemas.driver import (
    CompensationPlanCreate,
    CompensationPlanOut,
    DriverAccountCreate,
    DriverCreate,
    DriverOut,
    DriverPasswordReset,
    DriverSensitiveOut,
    DriverUpdate,
)
from app.services import assignments as assignments_service
from app.services import driver_timeline, reauth
from app.services import drivers as drivers_service

router = APIRouter(prefix="/drivers", tags=["drivers"])

Reader = Annotated[User, Depends(require_permissions(Permission.DRIVERS_READ))]
Writer = Annotated[User, Depends(require_permissions(Permission.DRIVERS_WRITE))]


def _detail(db: DbSession, driver_id: uuid.UUID) -> DriverOut:
    d = drivers_service.get_driver(db, driver_id)
    return driver_out(d, assignments_service.current_for_drivers(db, [d.id])[d.id])


@router.get("", response_model=Page[DriverOut])
def list_drivers(
    _: Reader,
    db: DbSession,
    params: Annotated[PageParams, Depends(page_params)],
    q: Annotated[str | None, Query(max_length=100)] = None,
    employment_status: EmploymentStatus | None = None,
    license: drivers_service.LicenseFilter | None = None,
    has_account: bool | None = None,
) -> Page[DriverOut]:
    rows, total = drivers_service.list_drivers(
        db,
        params,
        q=q,
        employment_status=employment_status,
        license=license,
        has_account=has_account,
    )
    current = assignments_service.current_for_drivers(db, [d.id for d in rows])
    return Page(
        items=[driver_out(d, current.get(d.id)) for d in rows],
        total=total,
        page=params.page,
        page_size=params.page_size,
    )


@router.post("", response_model=DriverOut, status_code=status.HTTP_201_CREATED)
def create_driver(body: DriverCreate, actor: Writer, db: DbSession) -> DriverOut:
    return driver_out(drivers_service.create_driver(db, actor=actor, data=body))


@router.get("/{driver_id}", response_model=DriverOut)
def get_driver(driver_id: uuid.UUID, _: Reader, db: DbSession) -> DriverOut:
    return _detail(db, driver_id)


@router.patch("/{driver_id}", response_model=DriverOut)
def update_driver(
    driver_id: uuid.UUID, body: DriverUpdate, actor: Writer, db: DbSession
) -> DriverOut:
    drivers_service.update_driver(db, actor=actor, driver_id=driver_id, data=body)
    return _detail(db, driver_id)


@router.get("/{driver_id}/sensitive", response_model=DriverSensitiveOut)
def get_driver_sensitive(
    driver_id: uuid.UUID,
    actor: Annotated[User, Depends(require_permissions(Permission.DRIVERS_READ_SENSITIVE))],
    db: DbSession,
) -> DriverSensitiveOut:
    return DriverSensitiveOut(
        national_id=drivers_service.read_national_id(db, actor=actor, driver_id=driver_id)
    )


def _confirm_staff(
    db: DbSession, actor: Writer, session: CurrentSession, password: str, code: str | None
) -> None:
    """Whoever sets a driver's password must prove it is really them, every time
    (security audit 2, S2-11 and S2-12): a recent login does not count, guesses
    are rate-limited and failures audited."""
    limit_sensitive_action(actor)
    reauth.confirm(
        db, session=session, password=password, code=code, error_field="current_password"
    )


@router.post("/{driver_id}/account", response_model=DriverOut, status_code=status.HTTP_201_CREATED)
def create_driver_account(
    driver_id: uuid.UUID,
    body: DriverAccountCreate,
    actor: Writer,
    session: CurrentSession,
    db: DbSession,
) -> DriverOut:
    # Setting a driver's first password needs the same proof as resetting it
    # (security audit 2, S2-12; see S2-11 below).
    _confirm_staff(db, actor, session, body.current_password, body.code)
    drivers_service.create_app_account(db, actor=actor, driver_id=driver_id, password=body.password)
    return _detail(db, driver_id)


@router.post("/{driver_id}/account/reset-password", response_model=Message)
def reset_driver_account_password(
    driver_id: uuid.UUID,
    body: DriverPasswordReset,
    actor: Writer,
    session: CurrentSession,
    db: DbSession,
) -> Message:
    _confirm_staff(db, actor, session, body.current_password, body.code)
    drivers_service.reset_app_password(
        db, actor=actor, driver_id=driver_id, password=body.new_password
    )
    return Message(message="تم تعيين كلمة مرور جديدة لتطبيق السائق")


@router.post("/{driver_id}/account/activate", response_model=DriverOut)
def activate_driver_account(driver_id: uuid.UUID, actor: Writer, db: DbSession) -> DriverOut:
    drivers_service.set_app_account_active(db, actor=actor, driver_id=driver_id, active=True)
    return _detail(db, driver_id)


@router.post("/{driver_id}/account/deactivate", response_model=DriverOut)
def deactivate_driver_account(driver_id: uuid.UUID, actor: Writer, db: DbSession) -> DriverOut:
    drivers_service.set_app_account_active(db, actor=actor, driver_id=driver_id, active=False)
    return _detail(db, driver_id)


@router.get("/{driver_id}/assignments", response_model=Page[AssignmentOut])
def driver_assignments(
    driver_id: uuid.UUID,
    _: Annotated[User, Depends(require_permissions(Permission.ASSIGNMENTS_READ))],
    db: DbSession,
    params: Annotated[PageParams, Depends(page_params)],
) -> Page[AssignmentOut]:
    drivers_service.get_driver(db, driver_id)
    rows, total = assignments_service.list_assignments(db, params, driver_id=driver_id)
    return Page(
        items=[assignment_out(a) for a in rows],
        total=total,
        page=params.page,
        page_size=params.page_size,
    )


# Compensation terms are payroll data: finance permissions, not drivers:read.
@router.get("/{driver_id}/compensation-plans", response_model=list[CompensationPlanOut])
def list_compensation_plans(
    driver_id: uuid.UUID,
    _: Annotated[User, Depends(require_permissions(Permission.SETTLEMENTS_READ))],
    db: DbSession,
) -> list[DriverCompensationPlan]:
    return drivers_service.list_compensation_plans(db, driver_id)


@router.post(
    "/{driver_id}/compensation-plans",
    response_model=CompensationPlanOut,
    status_code=status.HTTP_201_CREATED,
)
def add_compensation_plan(
    driver_id: uuid.UUID,
    body: CompensationPlanCreate,
    actor: Annotated[User, Depends(require_permissions(Permission.SETTLEMENTS_WRITE))],
    db: DbSession,
) -> DriverCompensationPlan:
    return drivers_service.add_compensation_plan(db, actor=actor, driver_id=driver_id, data=body)


@router.get("/{driver_id}/timeline", response_model=list[TimelineItemOut])
def driver_day_timeline(
    driver_id: uuid.UUID, user: Reader, db: DbSession, day: date | None = None
) -> list[TimelineItemOut]:
    """Driver daily timeline (U25); each kind only with its own read permission.

    Account entries (advances, deductions, settlements) need settlement access.
    """
    drivers_service.get_driver(db, driver_id)
    sections = {s for s, p in SECTION_PERMISSIONS.items() if has_permission(user.role, p)}
    items = driver_timeline.timeline(
        db,
        driver_id,
        day or local_today(),
        sections,
        ledger=has_permission(user.role, Permission.SETTLEMENTS_READ),
        with_money=has_permission(user.role, Permission.REVENUE_READ),
    )
    return [TimelineItemOut(**i.__dict__) for i in items]
