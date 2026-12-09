"""Initial schema

Clean-slate baseline (2026-12-09): replaces the earlier migration history.
Databases created from the old history must be recreated
(scripts/configure_postgres_db.sh, then make migrate and make ingest).

Revision ID: 0001a1b2c3d4
Revises:
Create Date: 2026-12-09 05:57:21.515015+00:00

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001a1b2c3d4"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "requestor",
        sa.Column("requestor_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Unicode(length=100), nullable=False),
        sa.Column("access_key", sa.Unicode(length=100), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("first_created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("requestor_id"),
    )
    op.create_table(
        "trademe_suburb",
        sa.Column("suburb_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("name", sa.Unicode(length=150), nullable=False),
        sa.Column("district_id", sa.Integer(), nullable=False),
        sa.Column("district", sa.Unicode(length=150), nullable=False),
        sa.Column("region_id", sa.Integer(), nullable=False),
        sa.Column("region", sa.Unicode(length=150), nullable=False),
        sa.Column("first_created", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("suburb_id"),
    )
    op.create_index(
        op.f("ix_trademe_suburb_name"), "trademe_suburb", ["name"], unique=False
    )
    # Trigram index for the suburb resolver's case-insensitive LIKE matching.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
    op.execute(
        "CREATE INDEX ix_trademe_suburb_name_trgm ON trademe_suburb "
        "USING gin (name gin_trgm_ops);"
    )
    op.create_table(
        "request",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("requestor_id", sa.Uuid(), nullable=False),
        sa.Column("provider_type", sa.Unicode(length=100), nullable=True),
        sa.Column(
            "request_properties",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "response_properties",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("status", sa.Unicode(length=100), nullable=False),
        sa.Column("failure_code", sa.Unicode(length=100), nullable=True),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "total_duration_seconds", sa.Numeric(precision=11, scale=3), nullable=True
        ),
        sa.Column("first_created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["requestor_id"],
            ["requestor.requestor_id"],
        ),
        sa.PrimaryKeyConstraint("request_id"),
    )
    op.create_index(
        "ix_request_metadata_gin",
        "request",
        ["metadata"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_request_request_properties_gin",
        "request",
        ["request_properties"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_request_response_properties_gin",
        "request",
        ["response_properties"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_table(
        "task",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_type", sa.Unicode(length=100), nullable=False),
        sa.Column("status", sa.Unicode(length=100), nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("failure_code", sa.Unicode(length=100), nullable=True),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "task_process_duration_seconds",
            sa.Numeric(precision=11, scale=3),
            nullable=True,
        ),
        sa.Column(
            "total_duration_seconds", sa.Numeric(precision=11, scale=3), nullable=True
        ),
        sa.Column("first_created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_updated", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["request_id"],
            ["request.request_id"],
        ),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index(
        "ix_task_metadata_gin",
        "task",
        ["metadata"],
        unique=False,
        postgresql_using="gin",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_task_metadata_gin", table_name="task", postgresql_using="gin")
    op.drop_table("task")
    op.drop_index(
        "ix_request_response_properties_gin",
        table_name="request",
        postgresql_using="gin",
    )
    op.drop_index(
        "ix_request_request_properties_gin",
        table_name="request",
        postgresql_using="gin",
    )
    op.drop_index(
        "ix_request_metadata_gin", table_name="request", postgresql_using="gin"
    )
    op.drop_table("request")
    op.drop_index("ix_trademe_suburb_name_trgm", table_name="trademe_suburb")
    op.drop_index(op.f("ix_trademe_suburb_name"), table_name="trademe_suburb")
    op.drop_table("trademe_suburb")
    op.drop_table("requestor")
