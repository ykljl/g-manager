"""环境台账的管理 API。手机提交口另由独立的临时票据路由保护。"""

from fastapi import APIRouter, HTTPException, Query, Request  # FastAPI：声明环境接口及参数约束。
from fastapi.responses import Response  # FastAPI：返回归档或解绑后的 204。
from sqlalchemy import select  # SQLAlchemy：按可见状态和名称查询环境。

from . import remote_browser
from .environments import (
    archive_environment, create_environment, environment_history, environment_view, record_connection_probe,
    record_observation, update_environment,
)
from .ledger import account_view, attached_account, bind_account, get_account, get_environment
from .models import BrowserProfile, PendingAccountBinding
from .pending_bindings import cancel_binding, queue_binding, start_binding  # 项目模块：管理首次登录的临时状态。
from .runs import expire_leases, queue_runs
from .schemas import (
    DESKTOP_KINDS, EnvironmentAccountInput, EnvironmentCheckInput, EnvironmentConnectionProbeInput, EnvironmentInput,
    EnvironmentPatch, ExistingAccountInput, MobileObservationInput, PendingAccountInput,
)

environment_api = APIRouter(prefix="/environments")


@environment_api.get("")
def list_environments(request: Request):
    """列出独立环境，即使尚未绑定账号或完成核验也可显示。"""
    with request.app.state.database.read() as session:
        statement = select(BrowserProfile).where(BrowserProfile.deleted_at.is_(None)).order_by(
            BrowserProfile.name, BrowserProfile.id,
        )
        return {"environments": [environment_view(session, row) for row in session.scalars(statement)]}


@environment_api.post("", status_code=201)
def add_environment(data: EnvironmentInput, request: Request):
    """登记桌面浏览器、Android 或 iOS。"""
    from .runner_registry import sync_if_server
    with request.app.state.database.write() as session:
        env = create_environment(session, data)
        sync_if_server(request, session)
        return environment_view(session, env)


@environment_api.get("/{environment_id}")
def get_environment_detail(
    environment_id: int, request: Request, limit: int = Query(100, ge=1, le=200),
    before_id: int | None = Query(None, gt=0), platform_revision: int | None = Query(None, gt=0),
):
    """读取单个环境以及严格匹配该环境的核验历史。"""
    with request.app.state.database.read() as session:
        return environment_history(session, get_environment(session, environment_id), limit, before_id, platform_revision)


@environment_api.patch("/{environment_id}")
def edit_environment(environment_id: int, data: EnvironmentPatch, request: Request):
    """编辑环境元数据，并让关联账号显示最新的代理绑定。"""
    from .runner_registry import sync_if_server
    with request.app.state.database.write() as session:
        expire_leases(session)
        environment = get_environment(session, environment_id)
        update_environment(session, environment, data)
        sync_if_server(request, session)
        return environment_view(session, environment)


@environment_api.post("/{environment_id}/connection-probe")
def save_connection_probe(environment_id: int, data: EnvironmentConnectionProbeInput, request: Request):
    """接收桌面端列表的一次成功试连，返回该环境最新行供界面原位更新。"""
    with request.app.state.database.write() as session:
        environment = get_environment(session, environment_id)
        record_connection_probe(session, environment, data)
        return environment_view(session, environment)


@environment_api.delete("/{environment_id}", status_code=204)
def delete_environment(environment_id: int, request: Request):
    """在账号已解绑后归档环境。设备、浏览器配置和历史不会被删除。"""
    from .runner_registry import sync_if_server
    with request.app.state.database.write() as session:
        expire_leases(session)
        environment = get_environment(session, environment_id)
        binding = session.get(PendingAccountBinding, environment_id)
        if binding:
            cancel_binding(session, binding)
        archive_environment(session, environment)
        sync_if_server(request, session)
    return Response(status_code=204)


@environment_api.post("/{environment_id}/account", status_code=201)
def attach_environment_account(
    environment_id: int, data: EnvironmentAccountInput | ExistingAccountInput, request: Request,
):
    """读取此环境原有的已验证绑定。新增绑定须通过登录核验。"""
    with request.app.state.database.write() as session:
        expire_leases(session)
        env = get_environment(session, environment_id)
        if isinstance(data, ExistingAccountInput):
            account = get_account(session, data.account_id)
            if account.browser_profile_id == env.id and account.last_signed_in_at:
                return account_view(session, account)
        if env.kind not in DESKTOP_KINDS:
            raise HTTPException(409, "手机环境只能保存人工观察，无法确认 Google 账号登录")
        raise HTTPException(409, "请先发起 Google 登录核验，确认登录后才会绑定账号")


@environment_api.post("/{environment_id}/pending-account", status_code=201)
def begin_environment_account_binding(environment_id: int, data: PendingAccountInput, request: Request):
    """保存等待登录的短期资料，先不写入账号台账。"""
    with request.app.state.database.write() as session:
        expire_leases(session)
        return start_binding(session, get_environment(session, environment_id), data)


@environment_api.delete("/{environment_id}/pending-account", status_code=204)
def cancel_environment_account_binding(environment_id: int, request: Request):
    """取消未完成的绑定，并使该任务的采集租约立即失效。"""
    with request.app.state.database.write() as session:
        expire_leases(session)
        get_environment(session, environment_id)
        binding = session.get(PendingAccountBinding, environment_id)
        if binding:
            cancel_binding(session, binding)
    return Response(status_code=204)


@environment_api.delete("/{environment_id}/account", status_code=204)
def detach_environment_account(environment_id: int, request: Request):
    """从此环境解绑 Google 账号，保留完整账号记录。"""
    with request.app.state.database.write() as session:
        expire_leases(session)
        env = get_environment(session, environment_id)
        account = attached_account(session, env.id)
        if account:
            bind_account(session, account, None)
    return Response(status_code=204)


@environment_api.post("/{environment_id}/check", status_code=202)
def queue_environment_check(environment_id: int, request: Request, data: EnvironmentCheckInput | None = None):
    """Queue environment consistency check for both local and server deploy modes."""
    manager = getattr(request.app.state, "remote_browsers", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    with request.app.state.database.write() as session:
        expire_leases(session)
        env = get_environment(session, environment_id)
        if env.kind not in DESKTOP_KINDS:
            raise HTTPException(409, "手机环境只支持人工观察")
        if remote_browser.is_environment_browser_open(manager, env, local_mode=local_mode):
            raise HTTPException(409, "该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测")
        scope = data.scope if data else "all"
        account = attached_account(session, env.id)
        if account:
            return queue_runs(session, [account], scope=scope)
        binding = session.get(PendingAccountBinding, environment_id)
        if binding:
            if scope != "all":
                raise HTTPException(409, "首次登录核验必须完整执行，不能只重测单项")
            return queue_binding(session, binding)
        raise HTTPException(409, "请先发起 Google 账号绑定")


@environment_api.post("/{environment_id}/locale-check", status_code=202)
def queue_environment_locale(environment_id: int, request: Request):
    """在云端 worker 排队只读浏览器语言检测。"""
    from .models import Account
    manager = getattr(request.app.state, "remote_browsers", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    with request.app.state.database.write() as session:
        expire_leases(session)
        environment = get_environment(session, environment_id)
        if environment.kind not in DESKTOP_KINDS:
            raise HTTPException(409, "手机环境不支持浏览器语言检测")
        if remote_browser.is_environment_browser_open(manager, environment, local_mode=local_mode):
            raise HTTPException(409, "该环境的独立浏览器正在打开中，请先关闭浏览器后再检测语言")
        account = attached_account(session, environment.id)
        if not account:
            raise HTTPException(409, "先绑定 Google 账号")
        queued = queue_runs(session, [account], scope="locale")
        return queued


@environment_api.post("/{environment_id}/network-check", status_code=202)
def queue_environment_network(environment_id: int, request: Request):
    """通过服务器出口代理执行独立出口诊断，不打开 Google 页面。"""
    from .models import EnvironmentNetworkCheck
    from .database import now_utc
    with request.app.state.database.write() as session:
        environment = get_environment(session, environment_id)
        if environment.kind not in DESKTOP_KINDS:
            raise HTTPException(409, "手机环境不支持服务器出口测试")
        job = EnvironmentNetworkCheck(environment_id=environment.id, configuration_at=environment.updated_at,
                                      status="queued", created_at=now_utc())
        session.add(job); session.flush()
        return {"id": job.id, "status": job.status}


@environment_api.post("/{environment_id}/observation", status_code=201)
def add_mobile_observation(environment_id: int, data: MobileObservationInput, request: Request):
    """从已登录管理后台登记一条手机观察，与临时票据提交共用校验规则。"""
    with request.app.state.database.write() as session:
        return record_observation(session, environment_id, data)
