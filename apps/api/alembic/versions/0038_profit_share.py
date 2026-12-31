"""Profit sharing: expense scopes, day review, terms, ownership and the two closes.

Revision ID: 0038_profit_share
Revises: 0037_shift_track_summaries
Create Date: 2026-12-31

Existing expenses keep behaving exactly as before: they become
SHARED_OPERATING or OWNER_MAINTENANCE by category and never DRIVER_ONLY, so
no past reimbursement changes. Two triggers back the services: ownership
percentages must total 100.00 at commit, and reinvestment entries are
append-only.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0038_profit_share"
down_revision: Union[str, Sequence[str], None] = "0037_shift_track_summaries"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Default scope of the existing categories; anything else stays shared.
OWNER_CATEGORIES = "('REPAIR', 'TIRES', 'PARTS')"
NEW_CATEGORIES = [
    # code, name_ar, P&L group, default scope, sort
    ("TIRE_REPAIR", "تصليح كوتش", "MAINTENANCE", "SHARED_OPERATING", 10),
    ("SPARK_PLUGS", "بوجيهات", "MAINTENANCE", "OWNER_MAINTENANCE", 11),
    ("MAJOR_REPAIR", "إصلاح ميكانيكي كبير", "MAINTENANCE", "OWNER_MAINTENANCE", 12),
    ("ACCIDENT", "حوادث", "OTHER", "DRIVER_ONLY", 13),
]
SOURCES_OLD = "'MANUAL', 'SETTLEMENT', 'EXPENSE', 'FUEL', 'REVENUE_RECEIPT', 'CASH_COLLECTION'"
SOURCES_NEW = SOURCES_OLD + ", 'WEEKLY_CLOSE', 'DRIVER_CHARGE'"
LEDGER_CHECK = "ck_driver_ledger_entries_ledger_source"

OWNERSHIP_TOTAL_FN = """
CREATE OR REPLACE FUNCTION ownership_shares_total() RETURNS trigger AS $$
DECLARE
    target uuid;
    total numeric;
BEGIN
    IF TG_TABLE_NAME = 'ownership_versions' THEN
        target := NEW.id;
    ELSIF TG_OP = 'DELETE' THEN
        target := OLD.version_id;
    ELSE
        target := NEW.version_id;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM ownership_versions WHERE id = target) THEN
        RETURN NULL;
    END IF;
    SELECT COALESCE(SUM(percentage), 0) INTO total FROM ownership_shares WHERE version_id = target;
    IF total <> 100 THEN
        RAISE EXCEPTION 'ownership shares total %, not 100', total USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""
REINVESTMENT_IMMUTABLE_FN = """
CREATE OR REPLACE FUNCTION reinvestment_entries_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'shareholder_reinvestment_entries is append-only (% blocked)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""


def _ledger_sources(values: str) -> None:
    op.drop_constraint(op.f(LEDGER_CHECK), "driver_ledger_entries", type_="check")
    op.create_check_constraint(
        op.f(LEDGER_CHECK), "driver_ledger_entries", f"source_type IN ({values})"
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "shareholders",
        sa.Column("full_name", sa.String(length=150), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shareholders")),
        sa.UniqueConstraint("full_name", name=op.f("uq_shareholders_full_name")),
    )
    op.create_table(
        "vehicle_pools",
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_pools")),
        sa.UniqueConstraint("name", name=op.f("uq_vehicle_pools_name")),
    )
    op.create_table(
        "monthly_shareholder_closes",
        sa.Column("vehicle_id", sa.UUID(), nullable=True),
        sa.Column("pool_id", sa.UUID(), nullable=True),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("gross_revenue", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("shared_expenses", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("operating_remainder", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("driver_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("company_gross_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("owner_maintenance", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("net_profit", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("loss_brought_forward", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("management_fee_percent", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("management_fee", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("distributable_profit", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("loss_carried_forward", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("closed_by_id", sa.UUID(), nullable=True),
        sa.Column(
            "closed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("voided_by_id", sa.UUID(), nullable=True),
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
            "(vehicle_id IS NULL) <> (pool_id IS NULL)",
            name=op.f("ck_monthly_shareholder_closes_one_unit"),
        ),
        sa.CheckConstraint(
            "EXTRACT(DAY FROM month) = 1", name=op.f("ck_monthly_shareholder_closes_month_start")
        ),
        sa.CheckConstraint(
            "loss_brought_forward >= 0 AND loss_carried_forward >= 0 AND management_fee >= 0 AND distributable_profit >= 0 AND (loss_carried_forward = 0 OR distributable_profit = 0)",
            name=op.f("ck_monthly_shareholder_closes_signs"),
        ),
        sa.CheckConstraint(
            "operating_remainder = gross_revenue - shared_expenses AND driver_share + company_gross_share = operating_remainder AND net_profit = company_gross_share - owner_maintenance AND net_profit - loss_brought_forward = management_fee + distributable_profit - loss_carried_forward",
            name=op.f("ck_monthly_shareholder_closes_adds_up"),
        ),
        sa.ForeignKeyConstraint(
            ["closed_by_id"],
            ["users.id"],
            name=op.f("fk_monthly_shareholder_closes_closed_by_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["vehicle_pools.id"],
            name=op.f("fk_monthly_shareholder_closes_pool_id_vehicle_pools"),
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name=op.f("fk_monthly_shareholder_closes_vehicle_id_vehicles"),
        ),
        sa.ForeignKeyConstraint(
            ["voided_by_id"],
            ["users.id"],
            name=op.f("fk_monthly_shareholder_closes_voided_by_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monthly_shareholder_closes")),
    )
    op.create_index(
        "uq_monthly_shareholder_closes_pool",
        "monthly_shareholder_closes",
        ["pool_id", "month"],
        unique=True,
        postgresql_where=sa.text("voided_at IS NULL AND pool_id IS NOT NULL"),
    )
    op.create_index(
        "uq_monthly_shareholder_closes_vehicle",
        "monthly_shareholder_closes",
        ["vehicle_id", "month"],
        unique=True,
        postgresql_where=sa.text("voided_at IS NULL AND vehicle_id IS NOT NULL"),
    )
    op.create_table(
        "ownership_versions",
        sa.Column("vehicle_id", sa.UUID(), nullable=True),
        sa.Column("pool_id", sa.UUID(), nullable=True),
        sa.Column(
            "management_fee_percent",
            sa.Numeric(precision=5, scale=2),
            server_default="10.00",
            nullable=False,
        ),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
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
        postgresql.ExcludeConstraint(
            (sa.column("pool_id"), "="),
            (sa.text("daterange(effective_from, effective_to, '[]')"), "&&"),
            using="gist",
            name="ex_ownership_versions_pool_overlap",
        ),
        postgresql.ExcludeConstraint(
            (sa.column("vehicle_id"), "="),
            (sa.text("daterange(effective_from, effective_to, '[]')"), "&&"),
            using="gist",
            name="ex_ownership_versions_vehicle_overlap",
        ),
        sa.CheckConstraint(
            "(vehicle_id IS NULL) <> (pool_id IS NULL)", name=op.f("ck_ownership_versions_one_unit")
        ),
        sa.CheckConstraint(
            "EXTRACT(DAY FROM effective_from) = 1",
            name=op.f("ck_ownership_versions_starts_on_first"),
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name=op.f("ck_ownership_versions_effective_range"),
        ),
        sa.CheckConstraint(
            "management_fee_percent >= 0 AND management_fee_percent <= 100",
            name=op.f("ck_ownership_versions_fee_range"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name=op.f("fk_ownership_versions_created_by_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["vehicle_pools.id"],
            name=op.f("fk_ownership_versions_pool_id_vehicle_pools"),
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"], ["vehicles.id"], name=op.f("fk_ownership_versions_vehicle_id_vehicles")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ownership_versions")),
    )
    op.create_table(
        "vehicle_day_logs",
        sa.Column("vehicle_id", sa.UUID(), nullable=False),
        sa.Column("service_date", sa.Date(), nullable=False),
        sa.Column(
            "day_status",
            sa.Enum(
                "WORK_SHIFT",
                "DAY_OFF",
                name="day_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING_REVIEW",
                "APPROVED",
                "REJECTED",
                name="day_log_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("target_amount", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column(
            "submitted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("reviewed_by_id", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["reviewed_by_id"], ["users.id"], name=op.f("fk_vehicle_day_logs_reviewed_by_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"], ["vehicles.id"], name=op.f("fk_vehicle_day_logs_vehicle_id_vehicles")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_day_logs")),
        sa.UniqueConstraint("vehicle_id", "service_date", name="uq_vehicle_day_logs_day"),
    )
    op.create_index(
        "ix_vehicle_day_logs_status", "vehicle_day_logs", ["status", "service_date"], unique=False
    )
    op.create_table(
        "vehicle_pool_members",
        sa.Column("pool_id", sa.UUID(), nullable=False),
        sa.Column("vehicle_id", sa.UUID(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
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
        postgresql.ExcludeConstraint(
            (sa.column("vehicle_id"), "="),
            (sa.text("daterange(effective_from, effective_to, '[]')"), "&&"),
            using="gist",
            name="ex_vehicle_pool_members_overlap",
        ),
        sa.CheckConstraint(
            "EXTRACT(DAY FROM effective_from) = 1",
            name=op.f("ck_vehicle_pool_members_starts_on_first"),
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name=op.f("ck_vehicle_pool_members_effective_range"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vehicle_pool_members_created_by_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["vehicle_pools.id"],
            name=op.f("fk_vehicle_pool_members_pool_id_vehicle_pools"),
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name=op.f("fk_vehicle_pool_members_vehicle_id_vehicles"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_pool_members")),
    )
    op.create_index(
        "ix_vehicle_pool_members_pool", "vehicle_pool_members", ["pool_id"], unique=False
    )
    op.create_table(
        "vehicle_profit_terms",
        sa.Column("vehicle_id", sa.UUID(), nullable=False),
        sa.Column("driver_numerator", sa.SmallInteger(), nullable=False),
        sa.Column("driver_denominator", sa.SmallInteger(), nullable=False),
        sa.Column(
            "revenue_source",
            sa.Enum(
                "DRIVER_ENTERED",
                "PLATFORM_STATEMENT",
                name="revenue_source",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("daily_target", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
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
        postgresql.ExcludeConstraint(
            (sa.column("vehicle_id"), "="),
            (sa.text("daterange(effective_from, effective_to, '[]')"), "&&"),
            using="gist",
            name="ex_vehicle_profit_terms_overlap",
        ),
        sa.CheckConstraint(
            "daily_target IS NULL OR daily_target > 0",
            name=op.f("ck_vehicle_profit_terms_target_positive"),
        ),
        sa.CheckConstraint(
            "driver_denominator > 0 AND driver_numerator >= 0 AND driver_numerator <= driver_denominator",
            name=op.f("ck_vehicle_profit_terms_driver_ratio"),
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name=op.f("ck_vehicle_profit_terms_effective_range"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vehicle_profit_terms_created_by_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name=op.f("fk_vehicle_profit_terms_vehicle_id_vehicles"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vehicle_profit_terms")),
    )
    op.create_table(
        "weekly_driver_closes",
        sa.Column("driver_id", sa.UUID(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("gross_revenue", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("shared_expenses", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("operating_remainder", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("driver_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("company_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("driver_charges", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("net_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "paid_amount", sa.Numeric(precision=14, scale=2), server_default="0", nullable=False
        ),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("closed_by_id", sa.UUID(), nullable=True),
        sa.Column(
            "closed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("voided_by_id", sa.UUID(), nullable=True),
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
        postgresql.ExcludeConstraint(
            (sa.column("driver_id"), "="),
            (sa.text("daterange(period_start, period_end, '[]')"), "&&"),
            where=sa.text("voided_at IS NULL"),
            using="gist",
            name="ex_weekly_driver_closes_overlap",
        ),
        sa.CheckConstraint(
            "driver_charges >= 0 AND paid_amount >= 0",
            name=op.f("ck_weekly_driver_closes_non_negative"),
        ),
        sa.CheckConstraint(
            "operating_remainder = gross_revenue - shared_expenses AND driver_share + company_share = operating_remainder AND net_amount = driver_share - driver_charges",
            name=op.f("ck_weekly_driver_closes_adds_up"),
        ),
        sa.CheckConstraint(
            "period_end = period_start + 6", name=op.f("ck_weekly_driver_closes_one_week")
        ),
        sa.ForeignKeyConstraint(
            ["closed_by_id"], ["users.id"], name=op.f("fk_weekly_driver_closes_closed_by_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["drivers.id"], name=op.f("fk_weekly_driver_closes_driver_id_drivers")
        ),
        sa.ForeignKeyConstraint(
            ["voided_by_id"], ["users.id"], name=op.f("fk_weekly_driver_closes_voided_by_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_weekly_driver_closes")),
    )
    op.create_index(
        "ix_weekly_driver_closes_period", "weekly_driver_closes", ["period_start"], unique=False
    )
    op.create_table(
        "monthly_close_vehicles",
        sa.Column("close_id", sa.UUID(), nullable=False),
        sa.Column("vehicle_id", sa.UUID(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("is_live", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("gross_revenue", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("shared_expenses", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("driver_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("company_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("owner_maintenance", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["close_id"],
            ["monthly_shareholder_closes.id"],
            name=op.f("fk_monthly_close_vehicles_close_id_monthly_shareholder_closes"),
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name=op.f("fk_monthly_close_vehicles_vehicle_id_vehicles"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_monthly_close_vehicles")),
    )
    op.create_index(
        "ix_monthly_close_vehicles_close", "monthly_close_vehicles", ["close_id"], unique=False
    )
    op.create_index(
        "uq_monthly_close_vehicles_live",
        "monthly_close_vehicles",
        ["vehicle_id", "month"],
        unique=True,
        postgresql_where=sa.text("is_live"),
    )
    op.create_table(
        "ownership_shares",
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("shareholder_id", sa.UUID(), nullable=False),
        sa.Column("percentage", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "percentage > 0 AND percentage <= 100",
            name=op.f("ck_ownership_shares_percentage_range"),
        ),
        sa.ForeignKeyConstraint(
            ["shareholder_id"],
            ["shareholders.id"],
            name=op.f("fk_ownership_shares_shareholder_id_shareholders"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["ownership_versions.id"],
            name=op.f("fk_ownership_shares_version_id_ownership_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ownership_shares")),
        sa.UniqueConstraint("version_id", "shareholder_id", name="uq_ownership_shares_holder"),
    )
    op.create_index(
        "ix_ownership_shares_shareholder", "ownership_shares", ["shareholder_id"], unique=False
    )
    op.create_table(
        "shareholder_distributions",
        sa.Column("close_id", sa.UUID(), nullable=False),
        sa.Column("shareholder_id", sa.UUID(), nullable=False),
        sa.Column("percentage", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("distributable_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("paid_out_amount", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("reinvested_amount", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("allocation_note", sa.Text(), nullable=True),
        sa.Column("allocated_by_id", sa.UUID(), nullable=True),
        sa.Column("allocated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "(paid_out_amount IS NULL AND reinvested_amount IS NULL) OR (paid_out_amount IS NOT NULL AND reinvested_amount IS NOT NULL AND paid_out_amount >= 0 AND reinvested_amount >= 0 AND paid_out_amount + reinvested_amount = distributable_amount)",
            name=op.f("ck_shareholder_distributions_allocation_adds_up"),
        ),
        sa.CheckConstraint(
            "distributable_amount >= 0",
            name=op.f("ck_shareholder_distributions_amount_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["allocated_by_id"],
            ["users.id"],
            name=op.f("fk_shareholder_distributions_allocated_by_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["close_id"],
            ["monthly_shareholder_closes.id"],
            name=op.f("fk_shareholder_distributions_close_id_monthly_shareholder_closes"),
        ),
        sa.ForeignKeyConstraint(
            ["shareholder_id"],
            ["shareholders.id"],
            name=op.f("fk_shareholder_distributions_shareholder_id_shareholders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shareholder_distributions")),
        sa.UniqueConstraint(
            "close_id", "shareholder_id", name="uq_shareholder_distributions_holder"
        ),
    )
    op.create_index(
        "ix_shareholder_distributions_shareholder",
        "shareholder_distributions",
        ["shareholder_id"],
        unique=False,
    )
    op.create_table(
        "weekly_driver_close_lines",
        sa.Column("close_id", sa.UUID(), nullable=False),
        sa.Column("vehicle_id", sa.UUID(), nullable=False),
        sa.Column("terms_id", sa.UUID(), nullable=False),
        sa.Column("gross_revenue", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("shared_expenses", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("driver_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("company_share", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "driver_share + company_share = gross_revenue - shared_expenses",
            name=op.f("ck_weekly_driver_close_lines_adds_up"),
        ),
        sa.ForeignKeyConstraint(
            ["close_id"],
            ["weekly_driver_closes.id"],
            name=op.f("fk_weekly_driver_close_lines_close_id_weekly_driver_closes"),
        ),
        sa.ForeignKeyConstraint(
            ["terms_id"],
            ["vehicle_profit_terms.id"],
            name=op.f("fk_weekly_driver_close_lines_terms_id_vehicle_profit_terms"),
        ),
        sa.ForeignKeyConstraint(
            ["vehicle_id"],
            ["vehicles.id"],
            name=op.f("fk_weekly_driver_close_lines_vehicle_id_vehicles"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_weekly_driver_close_lines")),
    )
    op.create_index(
        "ix_weekly_driver_close_lines_close",
        "weekly_driver_close_lines",
        ["close_id"],
        unique=False,
    )
    op.create_index(
        "ix_weekly_driver_close_lines_vehicle",
        "weekly_driver_close_lines",
        ["vehicle_id"],
        unique=False,
    )
    op.create_table(
        "shareholder_reinvestment_entries",
        sa.Column("shareholder_id", sa.UUID(), nullable=False),
        sa.Column("distribution_id", sa.UUID(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "amount <> 0", name=op.f("ck_shareholder_reinvestment_entries_amount_non_zero")
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_shareholder_reinvestment_entries_created_by_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["distribution_id"],
            ["shareholder_distributions.id"],
            name=op.f(
                "fk_shareholder_reinvestment_entries_distribution_id_shareholder_distributions"
            ),
        ),
        sa.ForeignKeyConstraint(
            ["shareholder_id"],
            ["shareholders.id"],
            name=op.f("fk_shareholder_reinvestment_entries_shareholder_id_shareholders"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shareholder_reinvestment_entries")),
    )
    op.create_index(
        "ix_shareholder_reinvestment_shareholder",
        "shareholder_reinvestment_entries",
        ["shareholder_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "shift_closeout_items",
        sa.Column("closeout_id", sa.UUID(), nullable=False),
        sa.Column("expense_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["closeout_id"],
            ["shift_closeouts.id"],
            name=op.f("fk_shift_closeout_items_closeout_id_shift_closeouts"),
        ),
        sa.ForeignKeyConstraint(
            ["expense_id"],
            ["expenses.id"],
            name=op.f("fk_shift_closeout_items_expense_id_expenses"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shift_closeout_items")),
        sa.UniqueConstraint("expense_id", name=op.f("uq_shift_closeout_items_expense_id")),
    )
    op.create_index(
        "ix_shift_closeout_items_closeout", "shift_closeout_items", ["closeout_id"], unique=False
    )
    op.add_column(
        "expense_categories",
        sa.Column(
            "default_scope",
            sa.Enum(
                "SHARED_OPERATING",
                "OWNER_MAINTENANCE",
                "DRIVER_ONLY",
                name="expense_scope",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="SHARED_OPERATING",
            nullable=False,
        ),
    )
    op.add_column(
        "expenses",
        sa.Column(
            "scope",
            sa.Enum(
                "SHARED_OPERATING",
                "OWNER_MAINTENANCE",
                "DRIVER_ONLY",
                name="expense_scope",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="SHARED_OPERATING",
            nullable=False,
        ),
    )
    op.add_column(
        "maintenance_records",
        sa.Column(
            "scope",
            sa.Enum(
                "SHARED_OPERATING",
                "OWNER_MAINTENANCE",
                "DRIVER_ONLY",
                name="expense_scope",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="OWNER_MAINTENANCE",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_expenses_charge_has_driver"),
        "expenses",
        "scope <> 'DRIVER_ONLY' OR driver_id IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_maintenance_records_scope_not_driver"),
        "maintenance_records",
        "scope <> 'DRIVER_ONLY'",
    )
    _ledger_sources(SOURCES_NEW)
    op.execute(
        "UPDATE expense_categories SET default_scope = 'OWNER_MAINTENANCE' "
        f"WHERE code IN {OWNER_CATEGORIES}"
    )
    op.execute(
        "UPDATE expenses SET scope = 'OWNER_MAINTENANCE' FROM expense_categories c "
        f"WHERE c.id = expenses.category_id AND c.code IN {OWNER_CATEGORIES}"
    )
    op.execute("UPDATE expense_categories SET default_scope = 'DRIVER_ONLY' WHERE code = 'FINE'")
    op.execute(
        "UPDATE maintenance_records SET scope = 'SHARED_OPERATING' FROM maintenance_types t "
        "WHERE t.id = maintenance_records.type_id AND t.code = 'ENGINE_OIL_CHANGE'"
    )
    for code, name, group, scope, sort in NEW_CATEGORIES:
        op.execute(
            sa.text(
                "INSERT INTO expense_categories "
                "(id, code, name_ar, pnl_group, default_scope, is_active, sort_order) "
                "VALUES (gen_random_uuid(), :code, :name, :group, :scope, true, :sort) "
                "ON CONFLICT (code) DO NOTHING"
            ).bindparams(code=code, name=name, group=group, scope=scope, sort=sort)
        )
    op.execute(OWNERSHIP_TOTAL_FN)
    for table, events in (
        ("ownership_versions", "INSERT"),
        ("ownership_shares", "INSERT OR UPDATE OR DELETE"),
    ):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER trg_{table}_total AFTER {events} ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ownership_shares_total()"
        )
    op.execute(REINVESTMENT_IMMUTABLE_FN)
    op.execute(
        "CREATE TRIGGER trg_reinvestment_no_update_delete BEFORE UPDATE OR DELETE "
        "ON shareholder_reinvestment_entries "
        "FOR EACH ROW EXECUTE FUNCTION reinvestment_entries_immutable()"
    )
    op.execute(
        "CREATE TRIGGER trg_reinvestment_no_truncate BEFORE TRUNCATE "
        "ON shareholder_reinvestment_entries "
        "FOR EACH STATEMENT EXECUTE FUNCTION reinvestment_entries_immutable()"
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Ledger entries posted by the weekly close have no meaning in the old schema.
    op.execute(
        "DELETE FROM driver_ledger_entries WHERE source_type IN ('WEEKLY_CLOSE', 'DRIVER_CHARGE')"
    )
    _ledger_sources(SOURCES_OLD)
    op.drop_constraint(op.f("ck_expenses_charge_has_driver"), "expenses", type_="check")
    op.drop_constraint(
        op.f("ck_maintenance_records_scope_not_driver"), "maintenance_records", type_="check"
    )
    op.drop_column("maintenance_records", "scope")
    op.drop_column("expenses", "scope")
    op.drop_column("expense_categories", "default_scope")
    op.drop_index("ix_shift_closeout_items_closeout", table_name="shift_closeout_items")
    op.drop_table("shift_closeout_items")
    op.drop_index(
        "ix_shareholder_reinvestment_shareholder", table_name="shareholder_reinvestment_entries"
    )
    op.drop_table("shareholder_reinvestment_entries")
    op.drop_index("ix_weekly_driver_close_lines_vehicle", table_name="weekly_driver_close_lines")
    op.drop_index("ix_weekly_driver_close_lines_close", table_name="weekly_driver_close_lines")
    op.drop_table("weekly_driver_close_lines")
    op.drop_index(
        "ix_shareholder_distributions_shareholder", table_name="shareholder_distributions"
    )
    op.drop_table("shareholder_distributions")
    op.drop_index("ix_ownership_shares_shareholder", table_name="ownership_shares")
    op.drop_table("ownership_shares")
    op.drop_index(
        "uq_monthly_close_vehicles_live",
        table_name="monthly_close_vehicles",
        postgresql_where=sa.text("is_live"),
    )
    op.drop_index("ix_monthly_close_vehicles_close", table_name="monthly_close_vehicles")
    op.drop_table("monthly_close_vehicles")
    op.drop_index("ix_weekly_driver_closes_period", table_name="weekly_driver_closes")
    op.drop_table("weekly_driver_closes")
    op.drop_table("vehicle_profit_terms")
    op.drop_index("ix_vehicle_pool_members_pool", table_name="vehicle_pool_members")
    op.drop_table("vehicle_pool_members")
    op.drop_index("ix_vehicle_day_logs_status", table_name="vehicle_day_logs")
    op.drop_table("vehicle_day_logs")
    op.drop_table("ownership_versions")
    op.drop_index(
        "uq_monthly_shareholder_closes_vehicle",
        table_name="monthly_shareholder_closes",
        postgresql_where=sa.text("voided_at IS NULL AND vehicle_id IS NOT NULL"),
    )
    op.drop_index(
        "uq_monthly_shareholder_closes_pool",
        table_name="monthly_shareholder_closes",
        postgresql_where=sa.text("voided_at IS NULL AND pool_id IS NOT NULL"),
    )
    op.drop_table("monthly_shareholder_closes")
    op.drop_table("vehicle_pools")
    op.drop_table("shareholders")
    op.execute("DROP FUNCTION IF EXISTS ownership_shares_total()")
    op.execute("DROP FUNCTION IF EXISTS reinvestment_entries_immutable()")
    # Categories stay if expenses use them (history is never deleted).
    op.execute(
        "DELETE FROM expense_categories WHERE code IN "
        "('TIRE_REPAIR', 'SPARK_PLUGS', 'MAJOR_REPAIR', 'ACCIDENT') "
        "AND NOT EXISTS (SELECT 1 FROM expenses e WHERE e.category_id = expense_categories.id)"
    )
