"""${message}

迁移版本 ${up_revision}。创建时间 ${create_date}。
"""

from alembic import op  # Alembic：提供创建表、索引和修改列等迁移操作。
import sqlalchemy as sa  # SQLAlchemy：描述迁移中使用的列类型。
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    """应用本次表结构变更。"""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """撤销本次表结构变更。实际数据恢复需使用备份。"""
    ${downgrades if downgrades else "pass"}
