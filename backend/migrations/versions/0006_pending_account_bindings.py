"""允许首次登录核验在账号台账登记之前使用采集队列。"""

from alembic import op  # 第三方 Alembic。管理 SQLite 和 PostgreSQL 的迁移。
import sqlalchemy as sa  # 第三方 SQLAlchemy。声明临时绑定所需的列、外键和索引。

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留已有任务，允许新建尚未关联正式账号的核验任务。"""
    with op.batch_alter_table("region_check_runs") as batch:
        batch.alter_column("account_id", existing_type=sa.Integer(), nullable=True)
    op.create_table(
        "pending_account_bindings",
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("browser_profiles.id"), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("region_check_runs.id"), nullable=False, unique=True),
        sa.Column("email_digest", sa.String(64), nullable=False),
        sa.Column("email_masked", sa.String(254), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("weekly_enabled", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pending_account_bindings_email_digest", "pending_account_bindings", ["email_digest"])
    op.create_index("ix_pending_account_bindings_expires_at", "pending_account_bindings", ["expires_at"])


def downgrade() -> None:
    """清理暂存资料和未形成账号的任务，保留已验证账号与其证据。"""
    op.drop_table("pending_account_bindings")
    op.execute(sa.text("DELETE FROM region_check_runs WHERE account_id IS NULL"))
    with op.batch_alter_table("region_check_runs") as batch:
        batch.alter_column("account_id", existing_type=sa.Integer(), nullable=False)
