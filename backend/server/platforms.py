"""维护设备平台版本及永久占用的本机配置标识。"""

from fastapi import HTTPException  # 第三方 FastAPI。把重复使用标识报告为冲突。
from sqlalchemy import func, select  # 第三方 SQLAlchemy。匹配 Windows 配置目录的大小写行为。
from sqlalchemy.orm import Session  # 第三方 SQLAlchemy。平台变化与账号解绑共用一项事务。

from .models import BrowserProfile, EnvironmentPlatform  # 项目模型。保存当前环境与历史版本。


def ensure_available_selector(session: Session, kind: str, external_id: str) -> None:
    """检验本机标识从未被用于同类环境。Windows 文件夹不区分大小写。"""
    selector = func.lower(EnvironmentPlatform.external_id) == external_id.lower() if kind in {"chrome", "edge"} else (
        EnvironmentPlatform.external_id == external_id
    )
    if session.scalar(select(EnvironmentPlatform.environment_id).where(EnvironmentPlatform.kind == kind, selector).limit(1)):
        raise HTTPException(409, "此类平台标识已使用，请使用新的配置标识")


def save_platform_revision(session: Session, environment: BrowserProfile) -> EnvironmentPlatform:
    """在创建或切换时保存不可变的环境版本标识。"""
    row = EnvironmentPlatform(
        environment_id=environment.id, revision=environment.platform_revision,
        kind=environment.kind, external_id=environment.external_id, started_at=environment.updated_at,
    )
    session.add(row)
    return row
