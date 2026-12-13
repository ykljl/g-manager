"""为账号台账增加可独立编辑的多标签字段。"""

from alembic import op  # 第三方 Alembic。执行现有数据库的增量迁移。
import sqlalchemy as sa  # 第三方 SQLAlchemy。声明跨 SQLite/PostgreSQL 的 JSON 字段。

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """历史账号使用空标签数组，原来的分组和其他资料仍由旧接口读取。"""
    op.add_column("accounts", sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    """移除本版本增加的标签字段。"""
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("tags")
