"""审计、通知和显示层共用的数据转换工具。"""

from hashlib import sha256  # Python 标准库：生成邮箱和租约的核验摘要。
from re import sub  # Python 标准库：遮蔽结果中意外出现的邮箱和链接。
from sqlalchemy import select  # SQLAlchemy：构造查找通知的语句。
from sqlalchemy.orm import Session  # SQLAlchemy：复用调用方事务。

from .models import AuditLog, Notification  # 项目模块：审计事件和通知的存储模型。


def digest(value: str) -> str:
    """计算 UTF-8 文本的 SHA-256 十六进制摘要，采集端用同规则比对邮箱。"""
    return sha256(value.encode("utf-8")).hexdigest()


def safe_text(value: str | None, limit: int) -> str | None:
    """压缩多余空白并遮蔽疑似邮箱或 URL，防止意外写入页面凭据。"""
    if not value:
        return None
    value = sub(r"\b(?:https?|socks5h?)://\S+", "[链接已隐藏]", value)
    value = sub(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}", "[邮箱已隐藏]", value)
    return " ".join(value.split())[:limit] or None


def mask_email(email: str) -> str:
    """保留邮箱首字符及域名，隐藏邮箱用户名的大部分内容。"""
    user, domain = email.rsplit("@", 1)
    return f"{user[0]}***@{domain.lower()}"


def audit(session: Session, actor: str, action: str, entity: str, entity_id: int | str) -> None:
    """把指定操作追加到当前事务的审计日志中。"""
    session.add(AuditLog(actor=actor, action=action, entity=entity, entity_id=str(entity_id)))


def notice(
    session: Session, *, dedupe_key: str, account_id: int, kind: str, level: str, message: str,
    run_id: int | None = None, source_url: str | None = None,
) -> None:
    """为一次地区或账号变化创建通知。相同事件重试时复用已有通知。"""
    if session.scalar(select(Notification.id).where(Notification.dedupe_key == dedupe_key)) is None:
        session.add(
            Notification(
                dedupe_key=dedupe_key, account_id=account_id, run_id=run_id, kind=kind, level=level,
                message=message, source_url=source_url,
            )
        )


def notification_view(item: Notification) -> dict:
    """将通知行转换成浏览器和采集端共用的 JSON 数据。"""
    return {
        "id": item.id,
        "account_id": item.account_id,
        "run_id": item.run_id,
        "level": item.level,
        "kind": item.kind,
        "message": item.message,
        "source_url": item.source_url,
        "read_at": item.read_at,
        "created_at": item.created_at,
    }
