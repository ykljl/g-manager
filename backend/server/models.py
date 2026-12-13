"""地区核验表结构。业务记录、采集证据和官方名单都使用独立主键。"""

from datetime import date, datetime  # Python 标准库：描述各表中的日期和时间字段。

from sqlalchemy import JSON, Date, ForeignKey, Index, String, Text, UniqueConstraint  # SQLAlchemy：字段类型与数据库约束。
from sqlalchemy.orm import Mapped, mapped_column  # SQLAlchemy：用 Python 类型声明表列。

from .database import Base, UTCDateTime, now_utc  # 项目模块：共享数据库模型与时区约定。


class BrowserProfile(Base):
    """独立端点环境。设备或浏览器可先建档，Google 账号后续再绑定。"""

    __tablename__ = "browser_profiles"
    __table_args__ = (UniqueConstraint("kind", "external_id", name="uq_browser_kind_external"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(160))
    platform_revision: Mapped[int] = mapped_column(default=1, server_default="1")
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    browser_locale: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    name: Mapped[str] = mapped_column(String(120))
    expected_country: Mapped[str | None] = mapped_column(String(2))
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_profiles.id", name="fk_environments_proxy"))
    notes: Mapped[str] = mapped_column(Text(), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class EnvironmentPlatform(Base):
    """保存每代设备选择标识，历史标识保持占用，避免再次打开旧登录会话。"""

    __tablename__ = "environment_platforms"
    __table_args__ = (UniqueConstraint("kind", "external_id", name="uq_environment_platform_selector"),)

    environment_id: Mapped[int] = mapped_column(ForeignKey("browser_profiles.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(160))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    archived_network: Mapped[dict | None] = mapped_column(JSON)


class EnvironmentNetwork(Base):
    """当前环境的一条出口证据，允许在绑定 Google 账号前采集。"""

    __tablename__ = "environment_network"

    environment_id: Mapped[int] = mapped_column(ForeignKey("browser_profiles.id", ondelete="CASCADE"), primary_key=True)
    configuration_at: Mapped[datetime] = mapped_column(UTCDateTime())
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime())
    exit_ip: Mapped[str] = mapped_column(String(45))
    exit_country: Mapped[str] = mapped_column(String(2))
    source: Mapped[str] = mapped_column(String(16), server_default="browser")


class EnvironmentNetworkCheck(Base):
    """Queue a server-side proxy/network probe without visiting Google pages."""

    __tablename__ = "environment_network_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    environment_id: Mapped[int] = mapped_column(ForeignKey("browser_profiles.id", ondelete="CASCADE"), index=True)
    configuration_at: Mapped[datetime] = mapped_column(UTCDateTime())
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued", index=True)
    worker_id: Mapped[str | None] = mapped_column(String(64))
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    result: Mapped[dict | None] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)


class ProxyProfile(Base):
    """代理台账和最后一次实测结果。认证信息保留在 Windows 本机。"""

    __tablename__ = "proxy_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    expected_country: Mapped[str] = mapped_column(String(2))
    host: Mapped[str] = mapped_column(String(253))
    port: Mapped[int]
    protocol: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(120), default="")
    expires_on: Mapped[date | None] = mapped_column(Date)
    last_result: Mapped[dict | None] = mapped_column(JSON)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Account(Base):
    """Google 账号台账。完整地址只用于管理权限下的展示，摘要用于核验身份。"""

    __tablename__ = "accounts"
    __table_args__ = (Index("ix_accounts_active_code", "deleted_at", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(120))
    email_digest: Mapped[str] = mapped_column(String(64))
    email_masked: Mapped[str] = mapped_column(String(254))
    email: Mapped[str | None] = mapped_column(String(254))
    account_type: Mapped[str] = mapped_column(String(16))
    group_name: Mapped[str] = mapped_column(String(100), default="")
    notes: Mapped[str] = mapped_column(Text(), default="")
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    browser_profile_id: Mapped[int | None] = mapped_column(ForeignKey("browser_profiles.id"))
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_profiles.id"))
    weekly_enabled: Mapped[bool] = mapped_column(default=False)
    # 自动保活养号：开关、当前状态、随机时段计划和累计行为统计。
    warmup_enabled: Mapped[bool] = mapped_column(default=False)
    warmup_state: Mapped[str] = mapped_column(String(16), default="idle", server_default="idle")
    warmup_plan: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    warmup_next_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    warmup_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    warmup_completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    warmup_stats: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_signed_in_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class WarmupSession(Base):
    """一次自动保活养号浏览。保留行为计划、实际操作和租约状态。"""

    __tablename__ = "warmup_sessions"
    __table_args__ = (
        Index("ix_warmup_account", "account_id", "id"),
        Index("ix_warmup_queue", "status", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("browser_profiles.id", name="fk_warmup_environment"))
    environment_revision: Mapped[int | None]
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_profiles.id"))
    status: Mapped[str] = mapped_column(String(16))
    trigger: Mapped[str] = mapped_column(String(16), default="schedule")
    plan: Mapped[dict | None] = mapped_column(JSON)
    actions: Mapped[list | None] = mapped_column(JSON)
    watch_seconds: Mapped[int] = mapped_column(default=0, server_default="0")
    liked: Mapped[bool] = mapped_column(default=False)
    reason_code: Mapped[str | None] = mapped_column(String(48))
    reason: Mapped[str | None] = mapped_column(String(500))
    worker_id: Mapped[str | None] = mapped_column(String(64))
    lease_digest: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    scheduled_for: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)


class CheckRun(Base):
    """一次队列任务及其完成状态。历史中保留提交时的产品判定。"""

    __tablename__ = "region_check_runs"
    __table_args__ = (
        Index("ix_runs_account_id", "account_id", "id"),
        Index("ix_runs_queue", "status", "created_at", "id"),
        Index("ix_runs_environment", "environment_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    environment_id: Mapped[int | None] = mapped_column(ForeignKey("browser_profiles.id", name="fk_runs_environment"))
    environment_revision: Mapped[int | None]
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_profiles.id"))
    status: Mapped[str] = mapped_column(String(16))
    email_digest: Mapped[str] = mapped_column(String(64))
    trigger: Mapped[str] = mapped_column(String(16), default="manual")
    # 复检范围：all 读全部 Google 页面，location 只读我的位置，terms 只读服务条款地区。
    scope: Mapped[str] = mapped_column(String(16), default="all")
    reason_code: Mapped[str | None] = mapped_column(String(48))
    reason: Mapped[str | None] = mapped_column(String(500))
    worker_id: Mapped[str | None] = mapped_column(String(64))
    lease_digest: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)
    proxy_result: Mapped[dict | None] = mapped_column(JSON)
    browser_network: Mapped[dict | None] = mapped_column(JSON)
    products: Mapped[list | None] = mapped_column(JSON)
    indicators: Mapped[list | None] = mapped_column(JSON)


class PendingAccountBinding(Base):
    """保存待核验的资料，直到采集端确认身份才建立正式账号。"""

    __tablename__ = "pending_account_bindings"

    environment_id: Mapped[int] = mapped_column(ForeignKey("browser_profiles.id"), primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("region_check_runs.id"), unique=True)
    email_digest: Mapped[str] = mapped_column(String(64), index=True)
    email_masked: Mapped[str] = mapped_column(String(254))
    email: Mapped[str | None] = mapped_column(String(254))
    notes: Mapped[str] = mapped_column(Text())
    tags: Mapped[list[str]] = mapped_column(JSON)
    weekly_enabled: Mapped[bool]
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)


class EvidenceFile(Base):
    """截图文件的随机标识及所属任务。客户端只看到受保护的 API 路径。"""

    __tablename__ = "evidence_files"
    __table_args__ = (UniqueConstraint("run_id", "kind", name="uq_evidence_run_kind"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("region_check_runs.id"))
    kind: Mapped[str] = mapped_column(String(16))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)


class SearchResult(Base):
    """Google 搜索估算地及原文定位依据。"""

    __tablename__ = "search_location_results"

    run_id: Mapped[int] = mapped_column(ForeignKey("region_check_runs.id"), primary_key=True)
    estimated_location: Mapped[str | None] = mapped_column(String(240))
    estimated_country: Mapped[str | None] = mapped_column(String(2))
    estimated_region: Mapped[str | None] = mapped_column(String(160))
    source_label_original: Mapped[str | None] = mapped_column(String(240))
    source_label_chinese: Mapped[str | None] = mapped_column(String(120))
    evidence_url: Mapped[str] = mapped_column(String(350))
    evidence_id: Mapped[str | None] = mapped_column(ForeignKey("evidence_files.id"))
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime())


class TermsResult(Base):
    """条款页面显示版本及此账号的登录核验状态。"""

    __tablename__ = "terms_region_results"

    run_id: Mapped[int] = mapped_column(ForeignKey("region_check_runs.id"), primary_key=True)
    terms_country_original: Mapped[str | None] = mapped_column(String(160))
    terms_country_chinese: Mapped[str | None] = mapped_column(String(120))
    terms_country_code: Mapped[str | None] = mapped_column(String(2))
    terms_effective_date: Mapped[date | None] = mapped_column(Date)
    terms_url: Mapped[str] = mapped_column(String(350))
    signed_in_verified: Mapped[bool]
    evidence_id: Mapped[str | None] = mapped_column(ForeignKey("evidence_files.id"))
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime())


class EnvironmentObservation(Base):
    """手机用户指定时间的人工记录。该表与自动采集结果和产品判定相互独立。"""

    __tablename__ = "environment_observations"
    __table_args__ = (Index("ix_observations_environment", "environment_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    environment_id: Mapped[int] = mapped_column(ForeignKey("browser_profiles.id"))
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    account_email_digest: Mapped[str | None] = mapped_column(String(64))
    environment_revision: Mapped[int] = mapped_column(default=1, server_default="1")
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)
    exit_ip: Mapped[str | None] = mapped_column(String(45))
    exit_country: Mapped[str | None] = mapped_column(String(2))
    search_location: Mapped[str | None] = mapped_column(String(240))
    search_source_original: Mapped[str | None] = mapped_column(String(240))
    terms_country_original: Mapped[str | None] = mapped_column(String(160))
    terms_effective_date: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(String(1000))


class CatalogState(Base):
    """官方来源当前可用性，将抓取失败与名单历史分开存放。"""

    __tablename__ = "product_support_catalog"

    product_id: Mapped[str] = mapped_column(String(24), primary_key=True)
    last_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    current_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("product_support_snapshots.id"))
    available: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None] = mapped_column(String(500))


class CatalogSnapshot(Base):
    """保存每次地区名单变更，重复抓取同一当前版本时仅刷新成功时间。"""

    __tablename__ = "product_support_snapshots"
    __table_args__ = (Index("ix_catalog_product_order", "product_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[str] = mapped_column(String(24))
    version_hash: Mapped[str] = mapped_column(String(128))
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime())
    snapshot: Mapped[dict] = mapped_column(JSON)
    changes: Mapped[dict] = mapped_column(JSON)


class Notification(Base):
    """网页通知并兼作 Telegram 待发记录。"""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("region_check_runs.id"))
    level: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(48))
    message: Mapped[str] = mapped_column(String(500))
    source_url: Mapped[str | None] = mapped_column(String(350))
    dedupe_key: Mapped[str] = mapped_column(String(128), unique=True)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    telegram_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    telegram_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)


class AuditLog(Base):
    """只记录受控动作、对象编号和时间，避免保存表单原文及密钥。"""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=now_utc)
