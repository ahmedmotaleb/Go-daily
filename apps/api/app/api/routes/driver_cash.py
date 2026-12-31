"""Driver-app endpoints for the daily workflow: day-off, start photo, close-out, account.

Everything is scoped to the logged-in driver. Writes accept an
`Idempotency-Key` header so a retry after a lost response is safe.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request, UploadFile, status

from app.api.deps import CurrentDriver, CurrentDriverUser, DbSession
from app.api.routes.attachments import read_limited
from app.core.errors import NotFoundError
from app.core.time import local_today
from app.models.attachment import AttachmentKind, AttachmentOwner
from app.models.cash import ShiftCloseout
from app.models.finance import RecordSource
from app.models.profit import RevenueSource
from app.schemas.cash import CashAccountOut, CloseoutIn, CloseoutOut, DayOffIn, DayOffOut, PhotoOut
from app.schemas.profit import CloseoutCategoryOut, CloseoutOptionsOut
from app.services import attachments as attachments_service
from app.services import cash, cash_views, day_offs, expenses, idempotency, profit_data

router = APIRouter(prefix="/driver", tags=["driver-app"])

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


@router.get("/day-off", response_model=DayOffOut | None)
def today_day_off(driver: CurrentDriver, db: DbSession) -> DayOffOut | None:
    off = day_offs.live(db, driver.id, local_today())
    return cash_views.day_off_out(off) if off else None


@router.post("/day-off", response_model=DayOffOut, status_code=status.HTTP_201_CREATED)
def register_day_off(
    body: DayOffIn,
    request: Request,
    driver: CurrentDriver,
    user: CurrentDriverUser,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """«تسجيل اليوم إجازة» for today: no shift can start and nothing is tracked."""

    def action() -> DayOffOut:
        off = day_offs.register(
            db,
            actor=user,
            driver_id=driver.id,
            day=local_today(),
            note=body.note,
            source=RecordSource.DRIVER_APP,
        )
        return cash_views.day_off_out(off)

    result, _ = idempotency.run_idempotent(
        db,
        user=user,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body=body.model_dump(mode="json"),
        status_code=201,
        action=action,
    )
    return result


@router.post("/day-off/cancel", response_model=DayOffOut)
def cancel_day_off(
    request: Request,
    driver: CurrentDriver,
    user: CurrentDriverUser,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    def action() -> DayOffOut:
        off = day_offs.cancel(
            db, actor=user, driver_id=driver.id, day=local_today(), reason="ألغاها السائق"
        )
        return cash_views.day_off_out(off)

    result, _ = idempotency.run_idempotent(
        db,
        user=user,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body={},
        status_code=200,
        action=action,
    )
    return result


@router.post("/odometer-photo", response_model=PhotoOut, status_code=status.HTTP_201_CREATED)
async def upload_odometer_photo(
    file: UploadFile,
    request: Request,
    driver: CurrentDriver,
    user: CurrentDriverUser,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Odometer photo taken right before starting; its id goes with the start request."""
    data = await read_limited(file)

    def action() -> PhotoOut:
        attachment, _ = attachments_service.upload(
            db,
            actor=user,
            owner_type=AttachmentOwner.DRIVER,
            owner_id=driver.id,
            data=data,
            filename=file.filename,
            kind=AttachmentKind.ODOMETER_PHOTO,
        )
        return PhotoOut(attachment_id=attachment.id, created_at=attachment.created_at)

    result, _ = idempotency.run_idempotent(
        db,
        user=user,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body=idempotency.upload_fingerprint(data, file.filename),
        status_code=201,
        action=action,
    )
    return result


@router.post(
    "/shifts/{shift_id}/closeout",
    response_model=CloseoutOut,
    status_code=status.HTTP_201_CREATED,
)
def submit_closeout(
    shift_id: uuid.UUID,
    body: CloseoutIn,
    request: Request,
    driver: CurrentDriver,
    user: CurrentDriverUser,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """«إنهاء وتقفيل الوردية»: ends the shift and records the day's money in one step."""

    def action() -> CloseoutOut:
        closeout = cash.submit(
            db,
            actor=user,
            shift_id=shift_id,
            data=body,
            source=RecordSource.DRIVER_APP,
            driver_id=driver.id,
        )
        return cash_views.closeout_detail(db, closeout.id)

    result, _ = idempotency.run_idempotent(
        db,
        user=user,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body=body.model_dump(mode="json"),
        status_code=201,
        action=action,
    )
    return result


@router.get("/closeout-options", response_model=CloseoutOptionsOut)
def closeout_options(
    vehicle_id: uuid.UUID, _: CurrentDriver, db: DbSession, day: date | None = None
) -> CloseoutOptionsOut:
    """What the close-out form offers for this vehicle («+ إضافة مصروف»)."""
    terms = profit_data.terms_in_force(db, vehicle_id, day or local_today())
    if terms is None:
        return CloseoutOptionsOut(profit_sharing=False, driver_entered=False, categories=[])
    return CloseoutOptionsOut(
        profit_sharing=True,
        driver_entered=terms.revenue_source is RevenueSource.DRIVER_ENTERED,
        categories=[
            CloseoutCategoryOut(id=c.id, code=c.code, name=c.name_ar, default_scope=c.default_scope)
            for c in expenses.list_categories(db)
        ],
    )


@router.post(
    "/closeouts/{closeout_id}/items/{expense_id}/receipt",
    response_model=PhotoOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_item_receipt(
    closeout_id: uuid.UUID,
    expense_id: uuid.UUID,
    file: UploadFile,
    request: Request,
    driver: CurrentDriver,
    user: CurrentDriverUser,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Photo of one extra expense of the driver's own close-out."""
    data = await read_limited(file)

    def action() -> PhotoOut:
        closeout = db.get(ShiftCloseout, closeout_id)
        if (
            closeout is None
            or closeout.driver_id != driver.id
            or closeout.voided_at is not None
            or expense_id not in {i.expense_id for i in closeout.items}
        ):
            raise NotFoundError("المصروف غير موجود في هذا التقفيل")
        attachment, _ = attachments_service.upload(
            db,
            actor=user,
            owner_type=AttachmentOwner.EXPENSE,
            owner_id=expense_id,
            data=data,
            filename=file.filename,
        )
        return PhotoOut(attachment_id=attachment.id, created_at=attachment.created_at)

    result, _ = idempotency.run_idempotent(
        db,
        user=user,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body=idempotency.upload_fingerprint(data, file.filename),
        status_code=201,
        action=action,
    )
    return result


@router.post(
    "/closeouts/{closeout_id}/receipt",
    response_model=PhotoOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_closeout_receipt(
    closeout_id: uuid.UUID,
    file: UploadFile,
    request: Request,
    driver: CurrentDriver,
    user: CurrentDriverUser,
    db: DbSession,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Photo of the fuel receipt(s) for the driver's own close-out."""
    data = await read_limited(file)

    def action() -> PhotoOut:
        closeout = db.get(ShiftCloseout, closeout_id)
        if closeout is None or closeout.driver_id != driver.id or closeout.voided_at is not None:
            raise NotFoundError("التقفيل غير موجود")
        attachment, _ = attachments_service.upload(
            db,
            actor=user,
            owner_type=AttachmentOwner.SHIFT_CLOSEOUT,
            owner_id=closeout.id,
            data=data,
            filename=file.filename,
        )
        return PhotoOut(attachment_id=attachment.id, created_at=attachment.created_at)

    result, _ = idempotency.run_idempotent(
        db,
        user=user,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body=idempotency.upload_fingerprint(data, file.filename),
        status_code=201,
        action=action,
    )
    return result


@router.get("/account", response_model=CashAccountOut)
def my_account(
    driver: CurrentDriver,
    db: DbSession,
    days: Annotated[int, Query(ge=1, le=60)] = 14,
) -> CashAccountOut:
    """«حسابي مع الإدارة»: what was handed over, what is still due, and day-offs."""
    return cash_views.account(db, driver.id, days)
