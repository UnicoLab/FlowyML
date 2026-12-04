"""Keep the latest worker heartbeat and resource sample for each run step."""

import sqlalchemy as sa
from alembic import op

revision = "004_step_heartbeats"
down_revision = "003_sdk_run_tables"
branch_labels = None
depends_on = None


def upgrade():
    # The SDK may already have created this table before an operator applies offline SQL.
    schema = sa.MetaData()
    sa.Table("runs", schema, sa.Column("run_id", sa.String(), primary_key=True))
    heartbeats = sa.Table(
        "step_heartbeats",
        schema,
        sa.Column("run_id", sa.String(), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("step_name", sa.String(), primary_key=True),
        sa.Column("run_start", sa.String(), nullable=False),
        sa.Column("last_heartbeat", sa.Float(), nullable=False),
        sa.Column("metrics", sa.Text()),
    )
    op.execute(sa.schema.CreateTable(heartbeats, if_not_exists=True))


def downgrade():
    op.drop_table("step_heartbeats")
