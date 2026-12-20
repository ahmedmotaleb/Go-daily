"""Partners and how each period's net income is shared (the partners' sheet).

An ownership version holds, from its effective date, every rate the split
uses: the driver's share of net revenue, the management fee on the partner
pool, each partner's stake (in the pool, or directly in one vehicle), and the
fixed monthly part of the management fee. Versions are never edited; a change
is a new version from a later date, and a wrong one is voided with a reason.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Index, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.fleet import Vehicle

Percent = Numeric(7, 4)


class Partner(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "partners"

    name: Mapped[str] = mapped_column(String(150), unique=True)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=True)


class OwnershipVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "ownership_versions"

    effective_from: Mapped[date]
    # Driver's share of (revenue - fuel - other expenses), e.g. 33.33.
    driver_share_percent: Mapped[Decimal] = mapped_column(Percent)
    # Management fee taken off the partner pool, e.g. 10.
    management_fee_percent: Mapped[Decimal] = mapped_column(Percent)
    # Who receives what is left of the fee after the fixed amounts.
    fee_remainder_partner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("partners.id"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    voided_at: Mapped[datetime | None]
    void_reason: Mapped[str | None] = mapped_column(Text)

    stakes: Mapped[list[OwnershipStake]] = relationship(
        back_populates="version", lazy="selectin", order_by="OwnershipStake.percent.desc()"
    )
    fixed_fees: Mapped[list[ManagementFixedFee]] = relationship(
        back_populates="version", lazy="selectin"
    )
    fee_remainder_partner: Mapped[Partner | None] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "driver_share_percent >= 0 AND driver_share_percent <= 100", name="driver_share_range"
        ),
        CheckConstraint(
            "management_fee_percent >= 0 AND management_fee_percent <= 100",
            name="management_fee_range",
        ),
        # One live version per start date.
        Index(
            "uq_ownership_versions_live_effective_from",
            "effective_from",
            unique=True,
            postgresql_where="voided_at IS NULL",
        ),
    )


class OwnershipStake(UUIDPrimaryKeyMixin, Base):
    """A partner's percent of the pool (vehicle_id null) or of one vehicle's net income."""

    __tablename__ = "ownership_stakes"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ownership_versions.id"))
    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("partners.id"))
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("vehicles.id"))
    percent: Mapped[Decimal] = mapped_column(Percent)
    # Capital paid in, for reference only (the split uses `percent`).
    contribution: Mapped[Decimal | None]

    version: Mapped[OwnershipVersion] = relationship(back_populates="stakes")
    partner: Mapped[Partner] = relationship(lazy="joined")
    vehicle: Mapped[Vehicle | None] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint("percent > 0 AND percent <= 100", name="percent_range"),
        UniqueConstraint(
            "version_id", "partner_id", "vehicle_id", postgresql_nulls_not_distinct=True
        ),
    )


class ManagementFixedFee(UUIDPrimaryKeyMixin, Base):
    """A fixed monthly amount of the management fee paid to one partner."""

    __tablename__ = "management_fixed_fees"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ownership_versions.id"))
    partner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("partners.id"))
    monthly_amount: Mapped[Decimal]

    version: Mapped[OwnershipVersion] = relationship(back_populates="fixed_fees")
    partner: Mapped[Partner] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint("monthly_amount >= 0", name="monthly_amount_range"),
        UniqueConstraint("version_id", "partner_id"),
    )
