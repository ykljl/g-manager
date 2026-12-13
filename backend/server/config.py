"""服务配置集中校验，避免以弱令牌或未明确的数据目录启动。"""

from dataclasses import dataclass, field  # Python 标准库：将环境变量封装为不可变配置对象。
from os import environ  # Python 标准库：读取部署环境提供的变量。
from pathlib import Path  # Python 标准库：使用跨平台路径对象管理受保护目录。
from re import fullmatch  # Python 标准库：限制令牌为可安全传输的字符。


from .passwords import valid_username  # 项目模块。与初始化工具共用账号校验。


def env_flag(name: str, default: bool) -> bool:
    """读取名为 name 的布尔开关，未设置时返回 default。"""
    return environ.get(name, "1" if default else "0").strip().lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class Settings:
    """保存数据库连接、独立访问令牌和后台功能开关。"""

    database_url: str = field(repr=False)
    evidence_dir: Path
    admin_username: str
    admin_password_hash: str = field(repr=False)
    collector_token: str = field(repr=False)
    require_https: bool = True
    run_scheduler: bool = True
    static_dir: Path | None = None
    telegram_token: str = field(default="", repr=False)
    telegram_chat_id: str = field(default="", repr=False)
    catalog_refresh_hours: int = 24
    deploy_mode: str = "local"
    no_auth: bool = False

    def __post_init__(self) -> None:
        """拒绝缺少独立密钥或部分填写 Telegram 的配置。"""
        if not valid_username(self.admin_username):
            raise ValueError("GM_ADMIN_USERNAME 格式无效")
        if not fullmatch(r"[0-9a-f]{32}:[0-9a-f]{64}", self.admin_password_hash):
            raise ValueError("需要设置有效的 GM_ADMIN_PASSWORD_HASH")
        if not fullmatch(r"[A-Za-z0-9._~-]{24,256}", self.collector_token) or self.collector_token.lower().startswith(
            ("change-me", "replace-me", "example-")
        ):
            raise ValueError("需要设置独立的采集凭据 GM_COLLECTOR_TOKEN")
        if bool(self.telegram_token) != bool(self.telegram_chat_id):
            raise ValueError("启用 Telegram 时需同时设置机器人令牌和聊天编号")
        if self.telegram_token and not fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", self.telegram_token):
            raise ValueError("Telegram 机器人令牌格式无效")
        if not 1 <= self.catalog_refresh_hours <= 48:
            raise ValueError("GM_CATALOG_REFRESH_HOURS 必须在 1 至 48 之间")
        if self.deploy_mode not in {"local", "server"}:
            raise ValueError("GM_DEPLOY_MODE 必须是 local 或 server")
        if self.no_auth and self.deploy_mode != "local":
            raise ValueError("仅本地模式允许启用免登录（GM_NO_AUTH）")

    @classmethod
    def from_env(cls) -> "Settings":
        """从 GM_* 环境变量加载配置，SQLite 路径由本地启动脚本传入。"""
        db_url = environ.get("GM_DATABASE_URL", "")
        if not db_url:
            raise ValueError("需要设置 GM_DATABASE_URL")
        evidence_dir = environ.get("GM_EVIDENCE_DIR", "")
        if not evidence_dir:
            raise ValueError("需要设置 GM_EVIDENCE_DIR")
        static_dir = environ.get("GM_STATIC_DIR", "")
        return cls(
            database_url=db_url,
            evidence_dir=Path(evidence_dir),
            admin_username=environ.get("GM_ADMIN_USERNAME", ""),
            admin_password_hash=environ.get("GM_ADMIN_PASSWORD_HASH", ""),
            collector_token=environ.get("GM_COLLECTOR_TOKEN", ""),
            require_https=env_flag("GM_REQUIRE_HTTPS", True),
            run_scheduler=env_flag("GM_RUN_SCHEDULER", True),
            static_dir=Path(static_dir) if static_dir else None,
            telegram_token=environ.get("GM_TELEGRAM_TOKEN", ""),
            telegram_chat_id=environ.get("GM_TELEGRAM_CHAT_ID", ""),
            catalog_refresh_hours=int(environ.get("GM_CATALOG_REFRESH_HOURS", "24")),
            deploy_mode=environ.get("GM_DEPLOY_MODE", "local").strip().lower() or "local",
            no_auth=env_flag("GM_NO_AUTH", False),
        )
