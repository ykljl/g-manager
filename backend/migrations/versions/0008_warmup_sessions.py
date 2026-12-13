"""增加自动保活养号的账号字段与浏览会话表。"""

from alembic import op  # 第三方 Alembic。应用 SQLite 和 PostgreSQL 的版本化迁移。
import sqlalchemy as sa  # 第三方 SQLAlchemy。声明字段、索引和默认值。

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为已有账号补上默认关闭的保活状态，并建立独立会话表。"""
    op.add_column("accounts", sa.Column("warmup_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("accounts", sa.Column("warmup_state", sa.String(16), server_default="idle", nullable=False))
    op.add_column("accounts", sa.Column("warmup_plan", sa.JSON(), server_default="{}", nullable=False))
    op.add_column("accounts", sa.Column("warmup_next_at", sa.DateTime(timezone=True)))
    op.add_column("accounts", sa.Column("warmup_started_at", sa.DateTime(timezone=True)))
    op.add_column("accounts", sa.Column("warmup_completed_at", sa.DateTime(timezone=True)))
    op.add_column("accounts", sa.Column("warmup_stats", sa.JSON(), server_default="{}", nullable=False))
    op.create_table(
        "warmup_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("browser_profiles.id", name="fk_warmup_environment")),
        sa.Column("environment_revision", sa.Integer()),
        sa.Column("proxy_id", sa.Integer(), sa.ForeignKey("proxy_profiles.id")),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False, server_default="schedule"),
        sa.Column("plan", sa.JSON()),
        sa.Column("actions", sa.JSON()),
        sa.Column("watch_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("liked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reason_code", sa.String(48)),
        sa.Column("reason", sa.String(500)),
        sa.Column("worker_id", sa.String(64)),
        sa.Column("lease_digest", sa.String(64)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("scheduled_for", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_warmup_account", "warmup_sessions", ["account_id", "id"])
    op.create_index("ix_warmup_queue", "warmup_sessions", ["status", "created_at", "id"])


def downgrade() -> None:
    """回退前需先备份。已有保活历史会随会话表一起删除。"""
    op.drop_index("ix_warmup_queue", table_name="warmup_sessions")
    op.drop_index("ix_warmup_account", table_name="warmup_sessions")
    op.drop_table("warmup_sessions")
    with op.batch_alter_table("accounts") as batch:
        for column in (
            "warmup_stats", "warmup_completed_at", "warmup_started_at",
            "warmup_next_at", "warmup_plan", "warmup_state", "warmup_enabled",
        ):
            batch.drop_column(column)
