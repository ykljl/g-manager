"""为环境出口证据标记实际浏览器、代理试连和直连来源。"""

from alembic import op  # 第三方 Alembic。将现有浏览器证据标为原先的采集来源。
import sqlalchemy as sa  # 第三方 SQLAlchemy。声明跨数据库的来源字段。

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """旧行来自浏览器测量，使用数据库默认值回填。"""
    op.add_column("environment_network", sa.Column("source", sa.String(16), nullable=False, server_default="browser"))


def downgrade() -> None:
    """移除来源字段。"""
    with op.batch_alter_table("environment_network") as batch:
        batch.drop_column("source")
