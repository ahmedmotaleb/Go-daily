"""One table of every money movement: revenue, fuel, expenses, driver cash."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import DbSession, require_permissions
from app.core.errors import ValidationFailed
from app.models.user import User
from app.schemas.common import PageParams, page_params
from app.schemas.finance import MovementKindName, MovementOut, MovementPage, MovementTotals
from app.services import finance_movements as service

router = APIRouter(tags=["finance"])

# Any staff role: each row kind is then limited to what the role may read.
Reader = Annotated[User, Depends(require_permissions())]


def _filters(
    kind: Annotated[list[MovementKindName] | None, Query()] = None,
    vehicle_id: uuid.UUID | None = None,
    driver_id: uuid.UUID | None = None,
    status: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> service.MovementFilters:
    if date_from and date_to and date_from > date_to:
        raise ValidationFailed("تاريخ البداية بعد تاريخ النهاية")
    if status is not None and status not in service.STATUSES:
        raise ValidationFailed("حالة غير معروفة", details={"status": status})
    return service.MovementFilters(
        kinds=frozenset(service.MovementKind(k) for k in kind)
        if kind
        else frozenset(service.MovementKind),
        vehicle_id=vehicle_id,
        driver_id=driver_id,
        status=status,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/finance/movements", response_model=MovementPage)
def list_movements(
    user: Reader,
    db: DbSession,
    params: Annotated[PageParams, Depends(page_params)],
    filters: Annotated[service.MovementFilters, Depends(_filters)],
) -> MovementPage:
    result = service.list_movements(db, user, params, filters)
    return MovementPage(
        items=[MovementOut.model_validate(r) for r in result.rows],
        total=result.total,
        page=params.page,
        page_size=params.page_size,
        kinds=[k.value for k in result.kinds],
        totals=[
            MovementTotals(kind=k.value, amount=a, pending_count=result.pending.get(k, 0))
            for k, a in result.totals.items()
        ],
        money_in=result.money_in,
        money_out=result.money_out,
        balance=result.balance,
        maintenance=result.maintenance,
    )
