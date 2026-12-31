"""Profit sharing: day review, terms, ownership, and the two closes.

Money itself stays in the finance records (revenue, fuel, expenses,
maintenance). These tables say how it is reviewed and shared:

- a day log is the review of one vehicle on one day;
- profit terms say how a vehicle's operating remainder is split, by date;
- ownership versions say who owns a vehicle or a pool, by date;
- a weekly driver close posts the driver's share to the driver ledger;
- a monthly shareholder close distributes the company's share to owners.

The two closes are separate on purpose: the weekly one never touches
shareholders and the monthly one never touches the driver ledger.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utcnow
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column_type
from app.models.driver import Driver
from app.models.fleet import Vehicle
from app.models.user import User


class RevenueSource(StrEnum):
    # The driver's reviewed close-out is the income, ride-hailing included.
    DRIVER_ENTERED = "DRIVER_ENTERED"
    # Ride-hailing income comes from approved platform statements only.
    PLATFORM_STATEMENT = "PLATFORM_STATEMENT"


class DayStatus(StrEnum):
    WORK_SHIFT = "WORK_SHIFT"  # يوم عمل
    DAY_OFF = "DAY_OFF"  # إجازة (partial work is still recorded)


class DayLogStatus(StrEnum):
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"  # returned to the driver with a reason


class VehicleProfitTerms(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """How a vehicle's operating remainder is shared, versioned by date.

    A vehicle without terms on a day is outside profit sharing that day.
    """

    __tablename__ = "vehicle_profit_terms"

    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"))
    driver_numerator: Mapped[int] = mapped_column(SmallInteger, default=1)
    driver_denominator: Mapped[int] = mapped_column(SmallInteger, default=3)
    revenue_source: Mapped[RevenueSource] = mapped_column(
        enum_column_type(RevenueSource, "revenue_source"), default=RevenueSource.DRIVER_ENTERED
    )
    # Information only: never a bonus or a penalty.
    daily_target: Mapped[Decimal | None]
    effective_from: Mapped[date]
    effective_to: Mapped[date | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        CheckConstraint(
            "driver_denominator > 0 AND driver_numerator >= 0 "
            "AND driver_numerator <= driver_denominator",
            name="driver_ratio",
        ),
        CheckConstraint("daily_target IS NULL OR daily_target > 0", name="target_positive"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from", name="effective_range"
        ),
        ExcludeConstraint(
            ("vehicle_id", "="),
            (func.daterange(text("effective_from"), text("effective_to"), text("'[]'")), "&&"),
            name="ex_vehicle_profit_terms_overlap",
            using="gist",
        ),
    )


class VehicleDayLog(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """The review of one vehicle on one day, whatever the number of shifts."""

    __tablename__ = "vehicle_day_logs"

    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"))
    service_date: Mapped[date]
    day_status: Mapped[DayStatus] = mapped_column(
        enum_column_type(DayStatus, "day_status"), default=DayStatus.WORK_SHIFT
    )
    status: Mapped[DayLogStatus] = mapped_column(
        enum_column_type(DayLogStatus, "day_log_status"), default=DayLogStatus.PENDING_REVIEW
    )
    target_amount: Mapped[Decimal | None]
    submitted_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=func.now())
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None]
    # Why it was returned, edited or reopened.
    review_note: Mapped[str | None] = mapped_column(Text)

    vehicle: Mapped[Vehicle] = relationship(lazy="joined")
    reviewed_by: Mapped[User | None] = relationship(foreign_keys="VehicleDayLog.reviewed_by_id")

    __table_args__ = (
        UniqueConstraint("vehicle_id", "service_date", name="uq_vehicle_day_logs_day"),
        Index("ix_vehicle_day_logs_status", "status", "service_date"),
    )


class Shareholder(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An investor. A record only: shareholders have no login."""

    __tablename__ = "shareholders"

    full_name: Mapped[str] = mapped_column(String(150), unique=True)
    phone: Mapped[str | None] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class VehiclePool(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """«دمج عربيات»: vehicles whose company share is settled together."""

    __tablename__ = "vehicle_pools"

    name: Mapped[str] = mapped_column(String(150), unique=True)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class VehiclePoolMember(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A vehicle in a pool, by whole calendar months."""

    __tablename__ = "vehicle_pool_members"

    pool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicle_pools.id"))
    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"))
    effective_from: Mapped[date]
    effective_to: Mapped[date | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    vehicle: Mapped[Vehicle] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from", name="effective_range"
        ),
        CheckConstraint("EXTRACT(DAY FROM effective_from) = 1", name="starts_on_first"),
        # A vehicle is in one pool at a time.
        ExcludeConstraint(
            ("vehicle_id", "="),
            (func.daterange(text("effective_from"), text("effective_to"), text("'[]'")), "&&"),
            name="ex_vehicle_pool_members_overlap",
            using="gist",
        ),
        Index("ix_vehicle_pool_members_pool", "pool_id"),
    )


class OwnershipVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Who owns a vehicle or a pool from a month on. The shares total 100.00%.

    A trigger checks the total at commit, whatever wrote the rows.
    """

    __tablename__ = "ownership_versions"

    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    pool_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicle_pools.id"))
    management_fee_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("10.00"), server_default="10.00"
    )
    effective_from: Mapped[date]
    effective_to: Mapped[date | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    shares: Mapped[list[OwnershipShare]] = relationship(
        back_populates="version",
        lazy="selectin",
        order_by="OwnershipShare.position",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        CheckConstraint("(vehicle_id IS NULL) <> (pool_id IS NULL)", name="one_unit"),
        CheckConstraint(
            "management_fee_percent >= 0 AND management_fee_percent <= 100", name="fee_range"
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from", name="effective_range"
        ),
        CheckConstraint("EXTRACT(DAY FROM effective_from) = 1", name="starts_on_first"),
        ExcludeConstraint(
            ("vehicle_id", "="),
            (func.daterange(text("effective_from"), text("effective_to"), text("'[]'")), "&&"),
            name="ex_ownership_versions_vehicle_overlap",
            using="gist",
        ),
        ExcludeConstraint(
            ("pool_id", "="),
            (func.daterange(text("effective_from"), text("effective_to"), text("'[]'")), "&&"),
            name="ex_ownership_versions_pool_overlap",
            using="gist",
        ),
    )


class OwnershipShare(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "ownership_shares"

    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ownership_versions.id", ondelete="CASCADE")
    )
    shareholder_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shareholders.id"))
    percentage: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    position: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))

    version: Mapped[OwnershipVersion] = relationship(back_populates="shares")
    shareholder: Mapped[Shareholder] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("version_id", "shareholder_id", name="uq_ownership_shares_holder"),
        CheckConstraint("percentage > 0 AND percentage <= 100", name="percentage_range"),
        Index("ix_ownership_shares_shareholder", "shareholder_id"),
    )


# --- Layer 1: the weekly driver close -------------------------------------------------


class WeeklyDriverClose(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A driver's share for one week, posted to the driver ledger. Voided, never edited."""

    __tablename__ = "weekly_driver_closes"

    driver_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("drivers.id"))
    period_start: Mapped[date]
    period_end: Mapped[date]
    gross_revenue: Mapped[Decimal]
    shared_expenses: Mapped[Decimal]
    operating_remainder: Mapped[Decimal]
    driver_share: Mapped[Decimal]
    company_share: Mapped[Decimal]
    # Company-paid fines and accidents, taken back from the driver.
    driver_charges: Mapped[Decimal]
    net_amount: Mapped[Decimal]
    # Everything shown on the statement, as it was when closed.
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    paid_amount: Mapped[Decimal] = mapped_column(default=Decimal("0"), server_default="0")
    paid_on: Mapped[date | None]
    closed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    closed_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=func.now())
    voided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    voided_at: Mapped[datetime | None]
    void_reason: Mapped[str | None] = mapped_column(Text)

    driver: Mapped[Driver] = relationship(lazy="joined")
    lines: Mapped[list[WeeklyDriverCloseLine]] = relationship(lazy="selectin")

    __table_args__ = (
        CheckConstraint("period_end = period_start + 6", name="one_week"),
        CheckConstraint(
            "operating_remainder = gross_revenue - shared_expenses "
            "AND driver_share + company_share = operating_remainder "
            "AND net_amount = driver_share - driver_charges",
            name="adds_up",
        ),
        CheckConstraint("driver_charges >= 0 AND paid_amount >= 0", name="non_negative"),
        ExcludeConstraint(
            ("driver_id", "="),
            (func.daterange(text("period_start"), text("period_end"), text("'[]'")), "&&"),
            name="ex_weekly_driver_closes_overlap",
            using="gist",
            where=text("voided_at IS NULL"),
        ),
        Index("ix_weekly_driver_closes_period", "period_start"),
    )


class WeeklyDriverCloseLine(UUIDPrimaryKeyMixin, Base):
    """One vehicle (under one set of terms) inside a weekly close."""

    __tablename__ = "weekly_driver_close_lines"

    close_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("weekly_driver_closes.id"))
    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"))
    terms_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicle_profit_terms.id"))
    gross_revenue: Mapped[Decimal]
    shared_expenses: Mapped[Decimal]
    driver_share: Mapped[Decimal]
    company_share: Mapped[Decimal]

    vehicle: Mapped[Vehicle] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "driver_share + company_share = gross_revenue - shared_expenses", name="adds_up"
        ),
        Index("ix_weekly_driver_close_lines_close", "close_id"),
        Index("ix_weekly_driver_close_lines_vehicle", "vehicle_id"),
    )


# --- Layer 2: the monthly shareholder close -------------------------------------------


class MonthlyShareholderClose(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A vehicle's or pool's calendar month, distributed to its owners."""

    __tablename__ = "monthly_shareholder_closes"

    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    pool_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicle_pools.id"))
    # First day of the month.
    month: Mapped[date]
    gross_revenue: Mapped[Decimal]
    shared_expenses: Mapped[Decimal]
    operating_remainder: Mapped[Decimal]
    driver_share: Mapped[Decimal]
    company_gross_share: Mapped[Decimal]
    owner_maintenance: Mapped[Decimal]
    net_profit: Mapped[Decimal]
    loss_brought_forward: Mapped[Decimal]
    management_fee_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    management_fee: Mapped[Decimal]
    distributable_profit: Mapped[Decimal]
    loss_carried_forward: Mapped[Decimal]
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    closed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    closed_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=func.now())
    voided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    voided_at: Mapped[datetime | None]
    void_reason: Mapped[str | None] = mapped_column(Text)

    vehicle: Mapped[Vehicle | None] = relationship(lazy="joined")
    pool: Mapped[VehiclePool | None] = relationship(lazy="joined")
    vehicles: Mapped[list[MonthlyCloseVehicle]] = relationship(
        lazy="selectin", back_populates="close"
    )
    distributions: Mapped[list[ShareholderDistribution]] = relationship(
        lazy="selectin", back_populates="close", order_by="ShareholderDistribution.position"
    )

    __table_args__ = (
        CheckConstraint("(vehicle_id IS NULL) <> (pool_id IS NULL)", name="one_unit"),
        CheckConstraint("EXTRACT(DAY FROM month) = 1", name="month_start"),
        CheckConstraint(
            "operating_remainder = gross_revenue - shared_expenses "
            "AND driver_share + company_gross_share = operating_remainder "
            "AND net_profit = company_gross_share - owner_maintenance "
            "AND net_profit - loss_brought_forward "
            "= management_fee + distributable_profit - loss_carried_forward",
            name="adds_up",
        ),
        CheckConstraint(
            "loss_brought_forward >= 0 AND loss_carried_forward >= 0 AND management_fee >= 0 "
            "AND distributable_profit >= 0 "
            "AND (loss_carried_forward = 0 OR distributable_profit = 0)",
            name="signs",
        ),
        Index(
            "uq_monthly_shareholder_closes_vehicle",
            "vehicle_id",
            "month",
            unique=True,
            postgresql_where=text("voided_at IS NULL AND vehicle_id IS NOT NULL"),
        ),
        Index(
            "uq_monthly_shareholder_closes_pool",
            "pool_id",
            "month",
            unique=True,
            postgresql_where=text("voided_at IS NULL AND pool_id IS NOT NULL"),
        ),
    )


class MonthlyCloseVehicle(UUIDPrimaryKeyMixin, Base):
    """A vehicle inside a monthly close: its own figures, and the lock on its month."""

    __tablename__ = "monthly_close_vehicles"

    close_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("monthly_shareholder_closes.id"))
    vehicle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("vehicles.id"))
    month: Mapped[date]
    is_live: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    gross_revenue: Mapped[Decimal]
    shared_expenses: Mapped[Decimal]
    driver_share: Mapped[Decimal]
    company_share: Mapped[Decimal]
    owner_maintenance: Mapped[Decimal]

    close: Mapped[MonthlyShareholderClose] = relationship(back_populates="vehicles")
    vehicle: Mapped[Vehicle] = relationship(lazy="joined")

    __table_args__ = (
        # A vehicle's month is distributed once, alone or inside a pool.
        Index(
            "uq_monthly_close_vehicles_live",
            "vehicle_id",
            "month",
            unique=True,
            postgresql_where=text("is_live"),
        ),
        Index("ix_monthly_close_vehicles_close", "close_id"),
    )


class ShareholderDistribution(UUIDPrimaryKeyMixin, Base):
    """A shareholder's part of a monthly close, and what became of it.

    Unallocated until the office says how much was paid and how much stays
    invested; the two always total the amount.
    """

    __tablename__ = "shareholder_distributions"

    close_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("monthly_shareholder_closes.id"))
    shareholder_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shareholders.id"))
    percentage: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    position: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))
    distributable_amount: Mapped[Decimal]
    paid_out_amount: Mapped[Decimal | None]
    reinvested_amount: Mapped[Decimal | None]
    allocation_note: Mapped[str | None] = mapped_column(Text)
    allocated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    allocated_at: Mapped[datetime | None]

    close: Mapped[MonthlyShareholderClose] = relationship(back_populates="distributions")
    shareholder: Mapped[Shareholder] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("close_id", "shareholder_id", name="uq_shareholder_distributions_holder"),
        CheckConstraint("distributable_amount >= 0", name="amount_non_negative"),
        CheckConstraint(
            "(paid_out_amount IS NULL AND reinvested_amount IS NULL) OR "
            "(paid_out_amount IS NOT NULL AND reinvested_amount IS NOT NULL "
            "AND paid_out_amount >= 0 AND reinvested_amount >= 0 "
            "AND paid_out_amount + reinvested_amount = distributable_amount)",
            name="allocation_adds_up",
        ),
        Index("ix_shareholder_distributions_shareholder", "shareholder_id"),
    )


class ShareholderReinvestmentEntry(UUIDPrimaryKeyMixin, Base):
    """Append-only (a trigger blocks UPDATE and DELETE). The balance is the sum.

    Changing an allocation adds the difference; it never rewrites an entry.
    """

    __tablename__ = "shareholder_reinvestment_entries"

    shareholder_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shareholders.id"))
    distribution_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("shareholder_distributions.id"))
    amount: Mapped[Decimal]
    note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("amount <> 0", name="amount_non_zero"),
        Index("ix_shareholder_reinvestment_shareholder", "shareholder_id", "created_at"),
    )
