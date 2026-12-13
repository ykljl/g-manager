"""记录核验任务的复检范围，支持只重测单项。"""

from alembic import op  # 第三方 Alembic：应用 SQLite 和 PostgreSQL 的版本化迁移。
import sqlalchemy as sa  # 第三方 SQLAlchemy：声明字段与默认值。

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为已有核验任务补上 all，旧任务仍按完整核验解释。"""
    op.add_column(
        "region_check_runs",
        sa.Column("scope", sa.String(16), server_default="all", nullable=False),
    )


def downgrade() -> None:
    """回退时只丢弃复检范围，历史结果本身保留。"""
    with op.batch_alter_table("region_check_runs") as batch:
        batch.drop_column("scope")
