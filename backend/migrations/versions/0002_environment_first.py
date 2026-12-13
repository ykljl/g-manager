"""将本地浏览器配置升级为独立环境台账，保留已有账号和检测历史。"""

from datetime import UTC, datetime  # Python 标准库：为迁移前已有的环境提供统一时间。
from alembic import op  # Alembic：管理数据库迁移，包括 SQLite 所需的批处理。
import sqlalchemy as sa  # SQLAlchemy：定义新列并编写跨数据库的数据更新。

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """先扩展字段，再回填旧数据，最后应用约束并创建人工观察表。"""
    bind = op.get_bind()
    # 新字段期初可为空，以便回填环境曾被使用的时间及原有代理绑定。
    with op.batch_alter_table("browser_profiles") as batch:
        batch.add_column(sa.Column("name", sa.String(120), nullable=True))
        batch.add_column(sa.Column("expected_country", sa.String(2)))
        batch.add_column(sa.Column("proxy_id", sa.Integer()))
        batch.add_column(sa.Column("notes", sa.Text(), nullable=True))
        batch.add_column(sa.Column("created_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("deleted_at", sa.DateTime(timezone=True)))
        batch.create_foreign_key("fk_environments_proxy", "proxy_profiles", ["proxy_id"], ["id"])

    environments = sa.table(
        "browser_profiles", sa.column("id", sa.Integer), sa.column("external_id", sa.String),
        sa.column("name", sa.String), sa.column("proxy_id", sa.Integer), sa.column("notes", sa.Text),
        sa.column("created_at", sa.DateTime(timezone=True)), sa.column("updated_at", sa.DateTime(timezone=True)),
        sa.column("expected_country", sa.String),
    )
    accounts = sa.table(
        "accounts", sa.column("id", sa.Integer), sa.column("browser_profile_id", sa.Integer),
        sa.column("proxy_id", sa.Integer), sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("deleted_at", sa.DateTime(timezone=True)),
    )
    proxies = sa.table("proxy_profiles", sa.column("id", sa.Integer), sa.column("expected_country", sa.String))
    now = datetime.now(UTC)
    bound_accounts = accounts.c.browser_profile_id == environments.c.id
    active_proxy_id = (
        sa.select(accounts.c.proxy_id).where(bound_accounts, accounts.c.deleted_at.is_(None))
        .order_by(accounts.c.id.desc()).limit(1).scalar_subquery()
    )
    first_created = sa.select(sa.func.min(accounts.c.created_at)).where(bound_accounts).scalar_subquery()
    bind.execute(
        environments.update().values(
            name=sa.func.substr(environments.c.external_id, 1, 120), notes="", proxy_id=active_proxy_id,
            created_at=sa.func.coalesce(first_created, now), updated_at=now,
        )
    )
    bind.execute(
        environments.update().where(environments.c.proxy_id.is_not(None)).values(
            expected_country=sa.select(proxies.c.expected_country)
            .where(proxies.c.id == environments.c.proxy_id).scalar_subquery()
        )
    )
    with op.batch_alter_table("browser_profiles") as batch:
        batch.alter_column("name", existing_type=sa.String(120), nullable=False)
        batch.alter_column("notes", existing_type=sa.Text(), nullable=False)
        batch.alter_column("created_at", existing_type=sa.DateTime(timezone=True), nullable=False)
        batch.alter_column("updated_at", existing_type=sa.DateTime(timezone=True), nullable=False)
    with op.batch_alter_table("accounts") as batch:
        # 解绑只清除关联字段，账号编号、历史数据和审计全部保留。
        batch.alter_column("browser_profile_id", existing_type=sa.Integer(), nullable=True)
    with op.batch_alter_table("region_check_runs") as batch:
        batch.add_column(sa.Column("environment_id", sa.Integer()))
        batch.add_column(sa.Column("browser_network", sa.JSON()))
        batch.create_foreign_key("fk_runs_environment", "browser_profiles", ["environment_id"], ["id"])
        batch.create_index("ix_runs_environment", ["environment_id", "id"])

    runs = sa.table(
        "region_check_runs", sa.column("account_id", sa.Integer), sa.column("environment_id", sa.Integer),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    logs = sa.table(
        "audit_logs", sa.column("entity", sa.String), sa.column("entity_id", sa.String),
        sa.column("action", sa.String), sa.column("created_at", sa.DateTime(timezone=True)),
    )
    # 若旧检测以后账号有修改，旧表不足以确认当时的配置环境，结果保留在账号历史。
    old_binding_unverified = sa.exists(
        sa.select(1).select_from(logs).where(
            logs.c.entity == "account", logs.c.entity_id == sa.cast(runs.c.account_id, sa.String),
            logs.c.action == "account_update", logs.c.created_at > runs.c.created_at,
        )
    )
    previous_binding = sa.select(accounts.c.browser_profile_id).where(accounts.c.id == runs.c.account_id).scalar_subquery()
    bind.execute(runs.update().where(~old_binding_unverified).values(environment_id=previous_binding))

    op.create_table(
        "environment_observations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("browser_profiles.id"), nullable=False),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id")),
        sa.Column("account_email_digest", sa.String(64)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exit_ip", sa.String(45)),
        sa.Column("exit_country", sa.String(2)),
        sa.Column("search_location", sa.String(240)),
        sa.Column("search_source_original", sa.String(240)),
        sa.Column("terms_country_original", sa.String(160)),
        sa.Column("terms_effective_date", sa.Date()),
        sa.Column("notes", sa.String(1000)),
    )
    op.create_index("ix_observations_environment", "environment_observations", ["environment_id", "id"])


def downgrade() -> None:
    """仅在账号仍绑定旧版可识别环境时还原结构。回退前应备份人工记录。"""
    orphan_count = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM accounts WHERE browser_profile_id IS NULL"))
    if orphan_count.scalar_one():
        raise RuntimeError("存在未绑定环境的账号，无法恢复到要求每个账号绑定环境的旧结构")
    op.drop_index("ix_observations_environment", table_name="environment_observations")
    op.drop_table("environment_observations")
    with op.batch_alter_table("region_check_runs") as batch:
        batch.drop_index("ix_runs_environment")
        batch.drop_constraint("fk_runs_environment", type_="foreignkey")
        batch.drop_column("browser_network")
        batch.drop_column("environment_id")
    with op.batch_alter_table("accounts") as batch:
        batch.alter_column("browser_profile_id", existing_type=sa.Integer(), nullable=False)
    with op.batch_alter_table("browser_profiles") as batch:
        batch.drop_constraint("fk_environments_proxy", type_="foreignkey")
        for name in ("deleted_at", "updated_at", "created_at", "notes", "proxy_id", "expected_country", "name"):
            batch.drop_column(name)
