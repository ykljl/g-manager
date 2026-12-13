"""将平台选择标识和核验证据按环境版本保留。"""

from alembic import op  # 第三方 Alembic。应用 SQLite 和 PostgreSQL 的版本化迁移。
import sqlalchemy as sa  # 第三方 SQLAlchemy。声明字段及现有台账的种子数据。

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保存已有平台作为初始版本，并给能确认归属的核验结果标注版本。"""
    op.add_column("browser_profiles", sa.Column("platform_revision", sa.Integer(), server_default="1", nullable=False))
    # 旧版保存的是单向摘要，空值保留给用户补全或在后续登录验证时记录。
    op.add_column("accounts", sa.Column("email", sa.String(254)))
    op.add_column("pending_account_bindings", sa.Column("email", sa.String(254)))
    op.add_column("region_check_runs", sa.Column("environment_revision", sa.Integer()))
    op.add_column("environment_observations", sa.Column("environment_revision", sa.Integer(), server_default="1", nullable=False))
    op.create_table(
        "environment_platforms",
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("browser_profiles.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(160), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_network", sa.JSON()),
        sa.UniqueConstraint("kind", "external_id", name="uq_environment_platform_selector"),
    )
    # 保留未关联到确定环境的旧记录。未知归属的记录只能在账号历史中回查。
    op.execute(sa.text(
        "INSERT INTO environment_platforms (environment_id, revision, kind, external_id, started_at) "
        "SELECT id, 1, kind, external_id, created_at FROM browser_profiles"
    ))
    op.execute(sa.text("UPDATE region_check_runs SET environment_revision = 1 WHERE environment_id IS NOT NULL"))


def downgrade() -> None:
    """仅在尚未使用平台切换时允许撤销。回退前先备份。"""
    count = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM environment_platforms WHERE revision > 1"))
    if count.scalar_one():
        raise RuntimeError("已有环境历史版本，回退会失去平台归属，请使用升级前的备份")
    op.drop_table("environment_platforms")
    with op.batch_alter_table("pending_account_bindings") as batch:
        batch.drop_column("email")
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("email")
    with op.batch_alter_table("environment_observations") as batch:
        batch.drop_column("environment_revision")
    with op.batch_alter_table("region_check_runs") as batch:
        batch.drop_column("environment_revision")
    with op.batch_alter_table("browser_profiles") as batch:
        batch.drop_column("platform_revision")
