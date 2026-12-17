"""Partners, ownership versions and the net-revenue driver plan.

Revision ID: 0037_partners
Revises: 0036_user_must_change_password
Create Date: 2026-12-17

The partners' sheet shares each period's net income: the driver takes a
percent of revenue less fuel and other expenses, maintenance comes after,
direct vehicle stakes are paid next, and the rest is a pool split by
ownership percent after a management fee. Ownership versions hold those
rates from a date; partners and stakes are entered in the app (no names in
the repository). Driver plans gain NET_REVENUE_SHARE.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037_partners"
down_revision: str | None = "0036_user_must_change_password"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_METHODS = ("FIXED_MONTHLY", "DAILY_WAGE", "REVENUE_PERCENTAGE", "FIXED_PLUS_INCENTIVE")
NEW_METHODS = (*OLD_METHODS, "NET_REVENUE_SHARE")
METHOD_CHECK = "ck_driver_compensation_plans_compensation_method"


def _methods(values: tuple[str, ...]) -> str:
    return "method IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _set_methods(values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f(METHOD_CHECK), "driver_compensation_plans", type_="check")
    op.execute(
        f"ALTER TABLE driver_compensation_plans ADD CONSTRAINT {METHOD_CHECK} "
        f"CHECK ({_methods(values)})"
    )


def upgrade() -> None:
    _set_methods(NEW_METHODS)
    op.create_table(
        "partners",
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_partners")),
        sa.UniqueConstraint("name", name=op.f("uq_partners_name")),
    )
    op.create_table(
        "ownership_versions",
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("driver_share_percent", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("management_fee_percent", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("fee_remainder_partner_id", sa.UUID(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "driver_share_percent >= 0 AND driver_share_percent <= 100",
            name=op.f("ck_ownership_versions_driver_share_range"),
        ),
        sa.CheckConstraint(
            "management_fee_percent >= 0 AND management_fee_percent <= 100",
            name=op.f("ck_ownership_versions_management_fee_range"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name=op.f("fk_ownership_versions_created_by_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["fee_remainder_partner_id"],
            ["partners.id"],
            name=op.f("fk_ownership_versions_fee_remainder_partner_id_partners"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ownership_versions")),
    )
    op.create_index(
        "uq_ownership_versions_live_effective_from",
        "ownership_versions",
        ["effective_from"],
        unique=True,
        postgresql_where="voided_at IS NULL",
    )
    op.create_table(
        "management_fixed_fees",
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column("monthly_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "monthly_amount >= 0", name=op.f("ck_management_fixed_fees_monthly_amount_range")
        ),
        sa.ForeignKeyConstraint(
            ["partner_id"],
            ["partners.id"],
            name=op.f("fk_management_fixed_fees_partner_id_partners"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ownership_versions.id"],
            name=op.f("fk_management_fixed_fees_version_id_ownership_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_management_fixed_fees")),
        sa.UniqueConstraint(
            "version_id", "partner_id", name=op.f("uq_management_fixed_fees_version_id")
        ),
    )
    op.create_table(
        "ownership_stakes",
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("partner_id", sa.UUID(), nullable=False),
        sa.Column("vehicle_id", sa.UUID(), nullable=True),
        sa.Column("percent", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("contribution", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "percent > 0 AND percent <= 100", name=op.f("ck_ownership_stakes_percent_range")
        ),
        sa.ForeignKeyConstraint(
            ["partner_id"], ["partners.id"], name=op.f("fk_ownership_stakes_partner_id_partners")
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"], ["vehicles.id"], name=op.f("fk_ownership_stakes_vehicle_id_vehicles")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ownership_versions.id"],
            name=op.f("fk_ownership_stakes_version_id_ownership_versions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ownership_stakes")),
        sa.UniqueConstraint(
            "version_id",
            "partner_id",
            "vehicle_id",
            name=op.f("uq_ownership_stakes_version_id"),
            postgresql_nulls_not_distinct=True,
        ),
    )


def downgrade() -> None:
    op.drop_table("ownership_stakes")
    op.drop_table("management_fixed_fees")
    op.drop_index(
        "uq_ownership_versions_live_effective_from",
        table_name="ownership_versions",
        postgresql_where="voided_at IS NULL",
    )
    op.drop_table("ownership_versions")
    op.drop_table("partners")
    # Plans of the new kind cannot exist under the old rules; they are ended
    # data of a feature being removed, so they go with it.
    op.execute("DELETE FROM driver_compensation_plans WHERE method = 'NET_REVENUE_SHARE'")
    _set_methods(OLD_METHODS)
