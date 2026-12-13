"""云端 runner 独立出口检测队列。"""

from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "environment_network_checks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("browser_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("configuration_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("worker_id", sa.String(64)),
        sa.Column("lease_token", sa.String(64)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("result", sa.JSON()),
        sa.Column("reason", sa.String(240)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_environment_network_checks_environment_id", "environment_network_checks", ["environment_id"])
    op.create_index("ix_environment_network_checks_status", "environment_network_checks", ["status"])


def downgrade() -> None:
    op.drop_index("ix_environment_network_checks_status", table_name="environment_network_checks")
    op.drop_index("ix_environment_network_checks_environment_id", table_name="environment_network_checks")
    op.drop_table("environment_network_checks")
