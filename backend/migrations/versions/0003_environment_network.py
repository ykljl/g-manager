"""为未绑定 Google 账号的环境保存独立出口证据。"""

from alembic import op  # 第三方 Alembic。以迁移事务新增一张表。
import sqlalchemy as sa  # 第三方 SQLAlchemy。声明跨 SQLite/PostgreSQL 的列和外键。

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """每个环境最多保留一条最新的出口检测。"""
    op.create_table(
        "environment_network",
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("browser_profiles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("configuration_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exit_ip", sa.String(45), nullable=False),
        sa.Column("exit_country", sa.String(2), nullable=False),
    )


def downgrade() -> None:
    """移除本版本创建的独立证据表。"""
    op.drop_table("environment_network")
