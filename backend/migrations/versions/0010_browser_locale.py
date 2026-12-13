"""独立保存浏览器实测区域，不从旧配置回填。"""

from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("browser_profiles", sa.Column("browser_locale", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("browser_profiles", "browser_locale")
