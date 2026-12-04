"""Preserve training history when synchronizing run summaries."""

import sqlalchemy as sa
from alembic import context, op

from flowyml.storage.sql import upgrade_metric_summaries

revision = "002_metric_summaries"
down_revision = "001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        op.add_column("metrics", sa.Column("is_summary", sa.Boolean(), server_default=sa.false()))
        op.create_index("ix_metrics_run_origin", "metrics", ["is_summary", "run_id", "id"])
        op.execute("UPDATE metrics SET is_summary = NULL")
    else:
        upgrade_metric_summaries(op.get_bind())


def downgrade() -> None:
    op.drop_index("ix_metrics_run_origin", table_name="metrics")
    op.drop_column("metrics", "is_summary")
