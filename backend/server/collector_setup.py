"""为 Windows 客户端提供注册环境所需的最小台账投影。"""

from fastapi import APIRouter, HTTPException, Request  # FastAPI。该路由沿用独立采集令牌认证。
from sqlalchemy import select  # SQLAlchemy。一次查询取得环境和绑定的代理。

from .database import now_utc  # 项目模块。由服务器为证据写入统一时间。
from .ledger import get_environment  # 项目模块。只接受当前存在、未归档的环境。
from .models import BrowserProfile, EnvironmentNetwork, ProxyProfile  # 项目模块。隔离保存环境与证据。
from .schemas import EnvironmentNetworkInput, LocaleProbe
from .browser_locale import store_locale

router = APIRouter(prefix="/api/collector")


@router.post("/environments/{environment_id}/locale")
def record_environment_locale(environment_id: int, payload: LocaleProbe, request: Request):
    """桌面端独立检测，不覆盖出口或账号核验记录。"""
    with request.app.state.database.write() as session:
        environment = get_environment(session, environment_id)
        if environment.kind not in {"chrome", "edge"} or environment.updated_at != payload.configuration_at:
            raise HTTPException(409, "环境配置已变化，请重新检测")
        if not store_locale(environment, payload.browser_locale, language_only=payload.language_only):
            raise HTTPException(409, "测量时间无效或已有更新的结果")
    return {"saved": True}


@router.get("/environments")
def collector_environments(request: Request):
    """列出可以在 Windows 注册的环境。客户端仍需在本机明确批准端点。"""
    with request.app.state.database.read() as session:
        rows = session.execute(
            select(BrowserProfile, ProxyProfile)
            .outerjoin(ProxyProfile, BrowserProfile.proxy_id == ProxyProfile.id)
            .where(
                BrowserProfile.deleted_at.is_(None),
                BrowserProfile.kind.in_(("chrome", "edge")),
            )
            .order_by(BrowserProfile.name, BrowserProfile.id)
        )
        return {"environments": [
            {
                "id": environment.id,
                "name": environment.name,
                "kind": environment.kind,
                "external_id": environment.external_id,
                "expected_country": environment.expected_country,
                "options": environment.options,
                "configuration_at": environment.updated_at,
                "proxy": {
                    # 完整的 ID 和端点用于本机绑定核对。只有本机凭据库持有秘密。
                    "id": proxy.id, "name": proxy.name, "host": proxy.host,
                    "port": proxy.port, "protocol": proxy.protocol,
                } if proxy and not proxy.deleted_at else None,
            }
            for environment, proxy in rows
        ]}


@router.post("/environments/{environment_id}/network")
def record_environment_network(environment_id: int, payload: EnvironmentNetworkInput, request: Request):
    """合并当前环境的一次成功实测，检测期间修改配置就丢弃旧结果。"""
    with request.app.state.database.write() as session:
        environment = get_environment(session, environment_id)
        if environment.kind not in {"chrome", "edge"} or environment.updated_at != payload.configuration_at:
            raise HTTPException(409, "环境配置已变化，请重新检测")
        session.merge(EnvironmentNetwork(
            environment_id=environment_id, configuration_at=environment.updated_at,
            checked_at=now_utc(), exit_ip=payload.exit_ip, exit_country=payload.exit_country, source="browser",
        ))
    return {"saved": True}
