"""后台调度器。周检、名单更新和 Telegram 通知不依赖网页处于打开状态。"""

import asyncio  # Python 标准库：将阻塞任务放入线程，在后台按间隔运行。
import json  # Python 标准库：编码 Telegram 请求正文。
import logging  # Python 标准库：记录错误类别，不输出令牌或异常详情。
from datetime import timedelta  # Python 标准库：通知重试窗口。
from urllib.error import HTTPError, URLError  # Python 标准库：识别 Telegram 网络错误。
from urllib.request import HTTPRedirectHandler, Request, build_opener  # Python 标准库：向固定官方地址发送 HTTPS 通知。

from sqlalchemy import select  # SQLAlchemy：查询未发送的通知。

from .catalog_store import CatalogUpdater  # 项目模块：为各独立官方来源执行到期刷新。
from .config import Settings  # 项目模块：控制后台开关和可选通知配置。
from .database import Database, now_utc  # 项目模块：提供排队事务及统一时钟。
from .models import Account, CheckRun, Notification  # 项目模块：选择当前账号的真实通知。
from .runs import schedule_weekly  # 项目模块：选择用户显式开启的周检。
from .warmup import schedule_warmup  # 项目模块：按随机时段排队自动保活养号。

LOGGER = logging.getLogger("g-manager.scheduler")


class NoTelegramRedirect(HTTPRedirectHandler):
    """拒绝重定向，避免机器人令牌或通知被发送给其他主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """返回 None 让 urllib 直接报告重定向而不跟随。"""
        return None


def send_notifications(database: Database, settings: Settings) -> None:
    """可选向 Telegram 发送近期未发送的通知。网络失败后稍后再试。"""
    if not settings.telegram_token:
        return
    now = now_utc()
    with database.write() as session:
        rows = session.scalars(
            select(Notification)
            .join(Account, Account.id == Notification.account_id)
            .outerjoin(CheckRun, CheckRun.id == Notification.run_id)
            .where(
                Notification.telegram_sent_at.is_(None),
                Notification.created_at > now - timedelta(days=7),
                Account.deleted_at.is_(None),
                (CheckRun.email_digest == Account.email_digest) | (CheckRun.id.is_(None)),
                (Notification.telegram_attempt_at.is_(None))
                | (Notification.telegram_attempt_at < now - timedelta(minutes=15)),
            )
            .order_by(Notification.id)
            .limit(10)
        )
        pending = [(item.id, item.account_id, item.message) for item in rows]
        for identifier, _account_id, _message in pending:
            session.get(Notification, identifier).telegram_attempt_at = now
    opener = build_opener(NoTelegramRedirect())
    for identifier, account_id, message in pending:
        body = json.dumps({"chat_id": settings.telegram_chat_id, "text": f"g-manager · 账号 #{account_id}\n{message}"})
        request = Request(
            f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
            data=body.encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with opener.open(request, timeout=8) as response:
                delivered = json.loads(response.read(4096)).get("ok") is True
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            delivered = False
        if delivered:
            with database.write() as session:
                session.get(Notification, identifier).telegram_sent_at = now_utc()


def queue_due(database: Database) -> None:
    """在一次事务内检查租约到期、每周任务和养号时段。"""
    with database.write() as session:
        schedule_weekly(session)
        schedule_warmup(session)


async def scheduler_loop(database: Database, settings: Settings, updater: CatalogUpdater) -> None:
    """每分钟检查定时计划，每个子任务失败时其余任务仍可继续。"""
    while True:
        for function, args in ((queue_due, (database,)), (send_notifications, (database, settings))):
            try:
                await asyncio.to_thread(function, *args)
            except Exception as error:
                LOGGER.warning("后台任务 %s 暂停本轮 (%s)", function.__name__, type(error).__name__)
        try:
            await asyncio.to_thread(updater.refresh, force=False, actor="scheduler")
        except Exception as error:
            LOGGER.warning("官方名单检查暂停本轮 (%s)", type(error).__name__)
        await asyncio.sleep(60)
