"""Partners, ownership versions and the net-income distribution."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status

from app.api.deps import DbSession, require_permissions
from app.core.permissions import Permission
from app.models.partners import OwnershipVersion
from app.models.user import User
from app.schemas.partners import (
    DistributionOut,
    OwnershipVersionCreate,
    OwnershipVersionOut,
    PartnerCreate,
    PartnerOut,
    PartnerUpdate,
    VoidIn,
)
from app.services import partners as service

router = APIRouter(prefix="/partners", tags=["partners"])

Reader = Annotated[User, Depends(require_permissions(Permission.PARTNERS_READ))]
Manager = Annotated[User, Depends(require_permissions(Permission.PARTNERS_MANAGE))]


def _version_out(v: OwnershipVersion) -> OwnershipVersionOut:
    def ref(obj: Any) -> dict[str, Any] | None:
        if obj is None:
            return None
        return {"id": obj.id, "name": getattr(obj, "name", None) or obj.plate_number}

    return OwnershipVersionOut.model_validate(
        {
            "id": v.id,
            "effective_from": v.effective_from,
            "driver_share_percent": v.driver_share_percent,
            "management_fee_percent": v.management_fee_percent,
            "fee_remainder_partner": ref(v.fee_remainder_partner),
            "notes": v.notes,
            "stakes": [
                {
                    "partner": ref(s.partner),
                    "vehicle": ref(s.vehicle),
                    "percent": s.percent,
                    "contribution": s.contribution,
                }
                for s in v.stakes
            ],
            "fixed_fees": [
                {"partner": ref(f.partner), "monthly_amount": f.monthly_amount}
                for f in v.fixed_fees
            ],
            "created_at": v.created_at,
            "voided_at": v.voided_at,
            "void_reason": v.void_reason,
        }
    )


@router.get("", response_model=list[PartnerOut])
def list_partners(_: Reader, db: DbSession) -> list[Any]:
    return service.list_partners(db)


@router.post("", response_model=PartnerOut, status_code=status.HTTP_201_CREATED)
def create_partner(user: Manager, db: DbSession, data: PartnerCreate) -> Any:
    return service.create_partner(db, actor=user, data=data)


@router.patch("/{partner_id}", response_model=PartnerOut)
def update_partner(user: Manager, db: DbSession, partner_id: uuid.UUID, data: PartnerUpdate) -> Any:
    return service.update_partner(db, actor=user, partner_id=partner_id, data=data)


@router.get("/ownership-versions", response_model=list[OwnershipVersionOut])
def list_versions(_: Reader, db: DbSession) -> list[OwnershipVersionOut]:
    return [_version_out(v) for v in service.list_versions(db)]


@router.post(
    "/ownership-versions",
    response_model=OwnershipVersionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_version(
    user: Manager, db: DbSession, data: OwnershipVersionCreate
) -> OwnershipVersionOut:
    return _version_out(service.create_version(db, actor=user, data=data))


@router.get("/ownership-versions/{version_id}", response_model=OwnershipVersionOut)
def get_version(_: Reader, db: DbSession, version_id: uuid.UUID) -> OwnershipVersionOut:
    return _version_out(service.get_version(db, version_id))


@router.post("/ownership-versions/{version_id}/void", response_model=OwnershipVersionOut)
def void_version(
    user: Manager, db: DbSession, version_id: uuid.UUID, data: VoidIn
) -> OwnershipVersionOut:
    return _version_out(
        service.void_version(db, actor=user, version_id=version_id, reason=data.reason)
    )


@router.get("/distribution", response_model=DistributionOut)
def distribution(_: Reader, db: DbSession, date_from: date, date_to: date) -> DistributionOut:
    return DistributionOut.model_validate(service.distribution(db, date_from, date_to))
