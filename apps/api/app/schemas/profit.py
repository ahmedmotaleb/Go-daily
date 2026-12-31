"""Profit sharing: day review, ownership, weekly and monthly closes."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.models.finance import ExpenseScope, PaidBy, PaymentMethod, RecordStatus
from app.models.profit import DayLogStatus, DayStatus, RevenueSource
from app.schemas.common import ORMModel, PhoneMixin, StrictInput
from app.schemas.finance import (
    Money,
    MoneyOrZero,
    Notes,
    Qty,
    Reason,
    Ref,
    ShortText,
    UserRef,
)

Percent = Annotated[Decimal, Field(gt=0, le=100, max_digits=5, decimal_places=2)]
FeePercent = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]


# --- Day review -------------------------------------------------------------------


class DayFiguresOut(BaseModel):
    gross_revenue: Decimal
    shared_expenses: Decimal
    # May be negative; shown as it is.
    operating_remainder: Decimal
    owner_maintenance: Decimal
    driver_charges: Decimal


class DayLogOut(DayFiguresOut):
    id: uuid.UUID
    vehicle: Ref
    drivers: list[Ref]
    service_date: date
    day_status: DayStatus
    status: DayLogStatus
    # The day's goal («900 دورة»): information only, in no calculation.
    target_amount: Decimal | None
    submitted_at: datetime
    reviewed_by: UserRef | None
    reviewed_at: datetime | None
    review_note: str | None
    pending_records: int


class DayRecordOut(BaseModel):
    record: Literal["revenue", "fuel", "expense", "maintenance"]
    record_id: uuid.UUID
    kind: str
    scope: ExpenseScope | None
    category_id: uuid.UUID | None
    label: str
    amount: Decimal
    driver: Ref | None
    status: RecordStatus
    paid_by: str | None
    notes: str | None
    spread: bool
    attachment_ids: list[uuid.UUID]


class DayDriverOut(DayFiguresOut):
    driver: Ref | None


class WaitingShiftOut(BaseModel):
    shift_id: uuid.UUID
    driver: Ref


class DayLogDetail(DayLogOut):
    records: list[DayRecordOut]
    by_driver: list[DayDriverOut]
    closeout_ids: list[uuid.UUID]
    # Shifts of the day nobody closed out; they hold up its approval.
    waiting_shifts: list[WaitingShiftOut]


class DayOpenIn(StrictInput):
    vehicle_id: uuid.UUID
    service_date: date
    day_status: DayStatus = DayStatus.WORK_SHIFT


class RecordEditIn(StrictInput):
    record: Literal["revenue", "fuel", "expense"]
    record_id: uuid.UUID
    amount: MoneyOrZero | None = None
    scope: ExpenseScope | None = None
    category_id: uuid.UUID | None = None
    # Only for a record that is not tied to a shift.
    driver_id: uuid.UUID | None = None
    reject: bool = False


class NewLineIn(StrictInput):
    """A line missing from the day: an income, fuel or expense nobody recorded."""

    record: Literal["revenue", "fuel", "expense"]
    amount: Money
    # Who paid the cost, or who received the income.
    cash_by: PaidBy
    # The day's only driver if absent.
    driver_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    scope: ExpenseScope | None = None
    fuel_type_id: uuid.UUID | None = None
    quantity: Qty | None = None
    notes: Notes | None = None

    @model_validator(mode="after")
    def _complete(self) -> NewLineIn:
        if self.record == "expense" and self.category_id is None:
            raise ValueError("اختر تصنيف المصروف")
        if self.record == "fuel" and (self.fuel_type_id is None or self.quantity is None):
            raise ValueError("اختر نوع الوقود واكتب الكمية")
        return self


class EditApproveIn(StrictInput):
    edits: list[RecordEditIn] = Field(default_factory=list, max_length=50)
    lines: list[NewLineIn] = Field(default_factory=list, max_length=20)
    day_status: DayStatus | None = None
    # False saves the changes and leaves the day in the review queue.
    approve: bool = True
    reason: Reason


class ReasonIn(StrictInput):
    reason: Reason


# --- Terms, shareholders, pools, ownership ------------------------------------------


class TermsIn(StrictInput):
    effective_from: date
    driver_numerator: Annotated[int, Field(ge=0, le=1000)] = 1
    driver_denominator: Annotated[int, Field(ge=1, le=1000)] = 3
    revenue_source: RevenueSource = RevenueSource.DRIVER_ENTERED
    daily_target: Money | None = None

    @model_validator(mode="after")
    def _ratio(self) -> TermsIn:
        if self.driver_numerator > self.driver_denominator:
            raise ValueError("نصيب السائق لا يتجاوز الباقي كله")
        return self


class TermsEndIn(StrictInput):
    last_day: date


class TermsOut(ORMModel):
    id: uuid.UUID
    vehicle_id: uuid.UUID
    driver_numerator: int
    driver_denominator: int
    revenue_source: RevenueSource
    daily_target: Decimal | None
    effective_from: date
    effective_to: date | None


class ShareholderIn(PhoneMixin, StrictInput):
    full_name: ShortText
    phone: str | None = None
    notes: Notes | None = None


class ShareholderUpdate(PhoneMixin, StrictInput):
    full_name: ShortText | None = None
    phone: str | None = None
    notes: Notes | None = None
    is_active: bool | None = None


class ShareholderOut(ORMModel):
    id: uuid.UUID
    full_name: str
    phone: str | None
    notes: str | None
    is_active: bool


class PoolIn(StrictInput):
    name: ShortText
    notes: Notes | None = None


class PoolUpdate(StrictInput):
    name: ShortText | None = None
    notes: Notes | None = None
    is_active: bool | None = None


class PoolMemberOut(BaseModel):
    vehicle: Ref
    effective_from: date
    effective_to: date | None


class PoolOut(BaseModel):
    id: uuid.UUID
    name: str
    notes: str | None
    is_active: bool
    members: list[PoolMemberOut]


class PoolMemberIn(StrictInput):
    vehicle_id: uuid.UUID
    effective_from: date


class PoolMemberEndIn(StrictInput):
    from_month: date


class ShareIn(StrictInput):
    shareholder_id: uuid.UUID
    percentage: Percent


class OwnershipIn(StrictInput):
    vehicle_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    effective_from: date
    management_fee_percent: FeePercent = Decimal("10.00")
    shares: Annotated[list[ShareIn], Field(min_length=1, max_length=100)]


class ShareOut(BaseModel):
    shareholder: Ref
    percentage: Decimal


class OwnershipVersionOut(BaseModel):
    id: uuid.UUID
    management_fee_percent: Decimal
    effective_from: date
    effective_to: date | None
    shares: list[ShareOut]


class OwnershipOut(BaseModel):
    vehicle_id: uuid.UUID | None
    pool_id: uuid.UUID | None
    # The loss the last closed month left with this vehicle or pool.
    outstanding_loss: Decimal
    versions: list[OwnershipVersionOut]


# --- Weekly driver close --------------------------------------------------------------


class IssueOut(BaseModel):
    code: str
    message: str
    vehicle_id: uuid.UUID | None = None
    day: date | None = None
    # The shift to close out, when that is what is missing.
    shift_id: uuid.UUID | None = None


class WeekOut(BaseModel):
    """A driver's week: closed (from the snapshot) or a preview."""

    close_id: uuid.UUID | None
    driver: Ref
    period_start: date
    period_end: date
    gross_revenue: Decimal
    shared_expenses: Decimal
    operating_remainder: Decimal
    driver_share: Decimal
    company_share: Decimal
    # Paid by the company and taken off the driver's share.
    driver_charges: Decimal
    # Paid by the driver himself: already his cost, not deducted again.
    self_paid_charges: Decimal
    net_amount: Decimal
    paid_amount: Decimal
    paid_on: date | None
    # What the company owes the driver now, over his whole ledger.
    ledger_balance: Decimal
    closed_at: datetime | None
    voided_at: datetime | None
    void_reason: str | None
    can_close: bool
    issues: list[IssueOut]
    days: list[dict[str, Any]]
    charges: list[dict[str, Any]]
    shares: list[dict[str, Any]]


class WeekCloseIn(StrictInput):
    driver_id: uuid.UUID
    period_start: date


class WeekPayIn(StrictInput):
    """A payment already made outside the system; the system never pays."""

    amount: Money
    paid_on: date
    method: PaymentMethod
    reference: ShortText | None = None


# --- Monthly shareholder close ----------------------------------------------------------


class DistributionOut(BaseModel):
    # None on a preview: only a closed month can be paid out or reinvested.
    id: uuid.UUID | None
    shareholder: Ref
    percentage: Decimal
    distributable_amount: Decimal
    paid_out_amount: Decimal | None
    reinvested_amount: Decimal | None
    note: str | None
    allocated_at: datetime | None


class MonthOut(BaseModel):
    close_id: uuid.UUID | None
    vehicle_id: uuid.UUID | None
    pool_id: uuid.UUID | None
    unit_name: str
    month: date
    gross_revenue: Decimal
    shared_expenses: Decimal
    operating_remainder: Decimal
    driver_share: Decimal
    company_gross_share: Decimal
    owner_maintenance: Decimal
    net_profit: Decimal
    loss_brought_forward: Decimal
    management_fee_percent: Decimal
    management_fee: Decimal
    distributable_profit: Decimal
    loss_carried_forward: Decimal
    vehicles: list[dict[str, Any]]
    maintenance: list[dict[str, Any]]
    distributions: list[DistributionOut]
    closed_at: datetime | None
    voided_at: datetime | None
    void_reason: str | None
    can_close: bool
    issues: list[IssueOut]


class MonthCloseIn(StrictInput):
    vehicle_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    month: date


class AllocationIn(StrictInput):
    """Both amounts, adding up to the distributable amount; both null undoes it."""

    paid_out_amount: MoneyOrZero | None
    reinvested_amount: MoneyOrZero | None
    note: Notes | None = None


class HolderSummaryOut(BaseModel):
    shareholder: Ref
    month_distributable: Decimal
    month_paid_out: Decimal
    month_reinvested: Decimal
    month_unallocated: Decimal
    total_paid_out: Decimal
    # «إجمالي الرقم المستثمر»
    total_reinvested: Decimal


class ReinvestmentSummaryOut(BaseModel):
    month: date
    month_distributable: Decimal
    month_paid_out: Decimal
    month_reinvested: Decimal
    month_unallocated: Decimal
    total_paid_out: Decimal
    total_reinvested: Decimal
    shareholders: list[HolderSummaryOut]


class ReinvestmentEntryOut(BaseModel):
    id: uuid.UUID
    month: date
    unit_name: str
    amount: Decimal
    balance: Decimal
    note: str | None
    created_at: datetime


# --- Driver app ---------------------------------------------------------------------------


class CloseoutCategoryOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    default_scope: ExpenseScope


class CloseoutOptionsOut(BaseModel):
    # False: the vehicle works as before and only the four fixed lines apply.
    profit_sharing: bool
    # With driver-entered revenue no ride-hailing split is asked for.
    driver_entered: bool
    categories: list[CloseoutCategoryOut]
