"""Stored per-shift GPS distance and gap figures (performance).

Revision ID: 0037_shift_track_summaries
Revises: 0036_user_must_change_password
Create Date: 2026-12-03

Reports and profitability read these instead of every raw GPS point.
Derived data only: a shift without a row is computed from its points, and
`python -m app.cli refresh-track-summaries` fills rows for existing shifts.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037_shift_track_summaries"
down_revision: str | None = "0036_user_must_change_password"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "shift_track_summaries",
        sa.Column("shift_id", sa.Uuid(), nullable=False),
        sa.Column("max_gap_seconds", sa.Integer(), nullable=False),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("distance_m", sa.Float(), nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inner_gap_seconds", sa.Integer(), nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["shift_id"],
            ["shifts.id"],
            name=op.f("fk_shift_track_summaries_shift_id_shifts"),
        ),
        sa.PrimaryKeyConstraint("shift_id", name=op.f("pk_shift_track_summaries")),
    )


def downgrade() -> None:
    op.drop_table("shift_track_summaries")
