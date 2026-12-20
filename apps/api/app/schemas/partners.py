"""Partners, ownership versions and the distribution report."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from app.schemas.common import ORMModel

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
Percent = Annotated[Decimal, Field(ge=0, le=100, max_digits=7, decimal_places=4)]
StakePercent = Annotated[Decimal, Field(gt=0, le=100, max_digits=7, decimal_places=4)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]


class PartnerCreate(BaseModel):
    name: Name
    notes: Notes | None = None


class PartnerUpdate(BaseModel):
    name: Name | None = None
    notes: Notes | None = None
    is_active: bool | None = None


class PartnerOut(ORMModel):
    id: uuid.UUID
    name: str
    notes: str | None
    is_active: bool


class StakeIn(BaseModel):
    partner_id: uuid.UUID
    # None: a stake in the partner pool; set: a direct stake in this vehicle.
    vehicle_id: uuid.UUID | None = None
    percent: StakePercent
    contribution: Amount | None = None


class FixedFeeIn(BaseModel):
    partner_id: uuid.UUID
    monthly_amount: Amount


class OwnershipVersionCreate(BaseModel):
    effective_from: date
    driver_share_percent: Percent
    management_fee_percent: Percent
    fee_remainder_partner_id: uuid.UUID | None = None
    notes: Notes | None = None
    stakes: list[StakeIn] = Field(min_length=1, max_length=200)
    fixed_fees: list[FixedFeeIn] = Field(default_factory=list, max_length=50)


class VoidIn(BaseModel):
    reason: Reason


class Ref(BaseModel):
    id: uuid.UUID
    name: str


class StakeOut(BaseModel):
    partner: Ref
    vehicle: Ref | None
    percent: Decimal
    contribution: Decimal | None


class FixedFeeOut(BaseModel):
    partner: Ref
    monthly_amount: Decimal


class OwnershipVersionOut(BaseModel):
    id: uuid.UUID
    effective_from: date
    driver_share_percent: Decimal
    management_fee_percent: Decimal
    fee_remainder_partner: Ref | None
    notes: str | None
    stakes: list[StakeOut]
    fixed_fees: list[FixedFeeOut]
    created_at: datetime
    voided_at: datetime | None
    void_reason: str | None


class ShareOut(BaseModel):
    partner: Ref
    amount: Decimal
    percent: Decimal | None = None


class VehicleSplitOut(BaseModel):
    vehicle: Ref
    revenue: Decimal
    fuel: Decimal
    other_expenses: Decimal
    net_after_expenses: Decimal
    driver_share: Decimal
    net_profit: Decimal
    maintenance: Decimal
    net_income: Decimal
    direct: list[ShareOut]
    to_pool: Decimal
    pending: int


class DistributionPeriodOut(BaseModel):
    start: date
    end: date
    version_id: uuid.UUID | None
    version_effective_from: date | None
    driver_share_percent: Decimal | None
    management_fee_percent: Decimal | None
    vehicles: list[VehicleSplitOut]
    pool: Decimal
    management_fee: Decimal
    fixed_fees: list[ShareOut]
    fee_remainder: ShareOut | None
    unassigned_fee: Decimal
    distributable: Decimal
    partners: list[ShareOut]
    warnings: list[str]


class PartnerTotalOut(BaseModel):
    partner: Ref
    dividends: Decimal
    direct: Decimal
    management_fee: Decimal
    total: Decimal


class DistributionOut(BaseModel):
    date_from: date
    date_to: date
    periods: list[DistributionPeriodOut]
    partners: list[PartnerTotalOut]
    totals: dict[str, Decimal]
