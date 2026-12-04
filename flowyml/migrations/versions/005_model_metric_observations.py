"""Track the identity of production metric observations mirrored between stores."""

import sqlalchemy as sa
from alembic import op

revision = "005_model_metric_observations"
down_revision = "004_step_heartbeats"
branch_labels = None
depends_on = None


def upgrade():
    # Older CLI revisions left the model metrics table to SDK initialization.
    schema = sa.MetaData()
    metrics = sa.Table(
        "model_metrics",
        schema,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project", sa.String()),
        sa.Column("model_name", sa.String()),
        sa.Column("run_id", sa.String()),
        sa.Column("metric_name", sa.String()),
        sa.Column("metric_value", sa.Float()),
        sa.Column("environment", sa.String()),
        sa.Column("tags", sa.Text()),
        sa.Column("created_at", sa.String(), server_default=sa.func.current_timestamp()),
    )
    observations = sa.Table(
        "model_metric_observations",
        schema,
        sa.Column("metric_id", sa.Integer(), sa.ForeignKey("model_metrics.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("observation_id", sa.String(), nullable=False),
    )
    for table in (metrics, observations):
        op.execute(sa.schema.CreateTable(table, if_not_exists=True))


def downgrade():
    op.drop_table("model_metric_observations")
