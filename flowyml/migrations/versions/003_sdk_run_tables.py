"""Align the original run, artifact and trace tables with SDK records."""

from alembic import context, op
from sqlalchemy import inspect

from flowyml.storage.legacy_schema import change_legacy_tables, restore_legacy_trace_key, upgrade_legacy_tables

revision = "003_sdk_run_tables"
down_revision = "002_metric_summaries"
branch_labels = None
depends_on = None


def upgrade():
    if context.is_offline_mode():
        # The first SDK opening completes JSON and timestamp conversion for historical rows.
        change_legacy_tables(op, {"runs", "artifacts", "traces"}, offline=True)
    else:
        upgrade_legacy_tables(op.get_bind())


def downgrade():
    if context.is_offline_mode() or "parent_trace_id" in {
        col["name"] for col in inspect(op.get_bind()).get_columns("traces")
    }:
        restore_legacy_trace_key(op)
