"""网页管理端、采集端和健康检查的 HTTP 接口。"""

from base64 import b64decode
import binascii
from csv import writer  # Python 标准库：按 CSV 转义规则构造下载数据。
from io import StringIO  # Python 标准库：在内存中组装脱敏导出。
import platform  # Python 标准库：展示运行平台与 Python 版本信息。
from re import fullmatch  # Python 标准库：证据路径只接受规定格式的随机 ID。

from fastapi import APIRouter, HTTPException, Query, Request  # FastAPI：定义 API 路由、错误和参数。
from fastapi.responses import FileResponse, JSONResponse, Response  # FastAPI：返回图片、JSON 或 CSV。
from sqlalchemy import delete, func, select, update  # SQLAlchemy：查询、批量更新与删除记录。
from sqlalchemy.exc import SQLAlchemyError  # SQLAlchemy：健康检查时报告数据库暂不可用。

from .catalog import PRODUCTS  # 项目模块：固定的 Google 产品来源配置。
from .catalog_store import catalog_history, catalog_summary  # 项目模块：官方名单存储报告。
from .environment_routes import environment_api  # 项目模块：桌面、手机与自动/人工核验入口。
from .database import now_utc  # 项目模块：生成日志和通知时间。
from .ledger import (
    account_view, accounts_query, create_account, delete_account, delete_proxy, get_account, get_proxy,
    proxy_view, save_proxy, update_account,
)  # 项目模块：账号和代理台账业务操作。
from .models import Account, AuditLog, BrowserProfile, CheckRun, EvidenceFile, Notification, ProxyProfile, WarmupSession
from .records import audit, notification_view  # 项目模块：审计和通知输出模型。
from . import remote_browser
from .remote_browser import kill_local_profile_browsers
from .reporting import run_query, run_view  # 项目模块：构造历史核验项。
from .runs import cancel_run, claim_run, environment_preflight, expire_leases, finish_run, heartbeat, queue_runs
from .schemas import (
    AccountImport, AccountInput, AccountPatch, ClaimRequest, CompleteRequest, CreateChecks, LeaseRequest, ProxyInput,
    WarmupComplete, WarmupHeartbeatRequest, WarmupInput,
)
from .version import APP_NAME, APP_VERSION, check_latest_release
from .warmup import (
    cancel_active_sessions, claim_session, finish_session, heartbeat as warmup_heartbeat, list_sessions, run_now,
    set_warmup,
)

api = APIRouter(prefix="/api")
api.include_router(environment_api)


@api.get("/health")
def health(request: Request):
    """报告 API 和迁移后的数据库表是否可访问，不返回配置或账号数据。"""
    try:
        with request.app.state.database.read() as session:
            session.execute(select(Account.id).limit(1)).first()
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


@api.get("/system/mode")
def system_mode(request: Request):
    """返回当前后端运行模式、免登状态、软件版本与云端可视化环境浏览器能力。"""
    from .runner_registry import novnc_available, read_runner_heartbeat
    settings = request.app.state.settings
    mode = getattr(settings, "deploy_mode", "local")
    return {
        "mode": mode,
        "auth_required": not (getattr(settings, "no_auth", False) and mode == "local"),
        "remote_browser": mode == "server" and novnc_available(),
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "platform": f"{platform.system()} {platform.machine()}",
        "python_version": platform.python_version(),
        "runner": read_runner_heartbeat() if mode == "server" else None,
    }


@api.get("/system/update")
def system_update(force: bool = Query(False)):
    """检查 GitHub Releases 最新正式版本，供旧版客户端提示用户更新。"""
    return check_latest_release(force=force)


@api.get("/accounts")
def list_accounts(
    request: Request, search: str = Query("", max_length=254), group: str = Query("", max_length=100),
    account_type: str = Query("", max_length=16),
):
    """按分组、类型和搜索文本返回有效账号、历史摘要及产品支持结果。"""
    with request.app.state.database.read() as session:
        records = session.scalars(accounts_query(search.strip(), group, account_type))
        return {"accounts": [account_view(session, row) for row in records]}


@api.post("/accounts", status_code=201)
def add_account(payload: AccountInput, request: Request):
    """创建账号和独立浏览器环境绑定。"""
    with request.app.state.database.write() as session:
        return account_view(session, create_account(session, payload))


@api.post("/accounts/import", status_code=201)
def import_accounts(payload: AccountImport, request: Request):
    """在单次事务中导入账号，有一条冲突时回滚整批。"""
    with request.app.state.database.write() as session:
        accounts = []
        for number, candidate in enumerate(payload.accounts, start=1):
            try:
                row = create_account(session, candidate)
            except HTTPException as error:
                raise HTTPException(error.status_code, f"第 {number} 条记录 · {error.detail}") from error
            accounts.append(account_view(session, row))
        audit(session, "admin", "account_import", "batch", len(accounts))
        return {"accounts": accounts, "count": len(accounts)}


def csv_cell(value: object) -> str:
    """防止导出的文本在电子表格中被解释为公式。"""
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


@api.get("/accounts/export")
def export_accounts(request: Request):
    """导出台账和浏览器绑定，邮箱字段使用掩码。"""
    stream = StringIO(newline="")
    output = writer(stream)
    output.writerow([
        "code", "name", "email_masked", "account_type", "group_name", "notes", "browser_kind",
        "browser_profile_id", "proxy_id", "weekly_enabled", "last_checked_at", "last_signed_in_at",
    ])
    with request.app.state.database.read() as session:
        for row in session.scalars(accounts_query()):
            browser = session.get(BrowserProfile, row.browser_profile_id) if row.browser_profile_id else None
            output.writerow([
                csv_cell(value)
                for value in (
                    row.code, row.name, row.email_masked, row.account_type, row.group_name, row.notes,
                    browser.kind if browser else None, browser.external_id if browser else None,
                    browser.proxy_id if browser else None, row.weekly_enabled,
                    row.last_checked_at, row.last_signed_in_at,
                )
            ])
    return Response(
        "\ufeff" + stream.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="g-manager-accounts.csv"'},
    )


@api.get("/accounts/{account_id}")
def account_detail(
    account_id: int, request: Request, limit: int = Query(100, ge=1, le=200), before_id: int | None = Query(None, gt=0)
):
    """返回账号详情和分页历史。before_id 用于读取更早的记录。"""
    with request.app.state.database.read() as session:
        account = get_account(session, account_id)
        query = run_query(account).where(CheckRun.completed_at.is_not(None))
        if before_id:
            query = query.where(CheckRun.id < before_id)
        rows = list(session.scalars(query.order_by(CheckRun.id.desc()).limit(limit + 1)))
        return {
            "account": account_view(session, account),
            "history": [run_view(session, row) for row in rows[:limit]],
            "next_before_id": rows[limit - 1].id if len(rows) > limit else None,
        }


@api.patch("/accounts/{account_id}")
def edit_account(account_id: int, payload: AccountPatch, request: Request):
    """更新账号并通过同一事务记录审计。"""
    with request.app.state.database.write() as session:
        expire_leases(session)
        account = get_account(session, account_id)
        update_account(session, account, payload)
        return account_view(session, account)


@api.delete("/accounts/{account_id}", status_code=204)
def remove_account(account_id: int, request: Request):
    """删除台账记录。浏览器配置未被调用或删除。"""
    with request.app.state.database.write() as session:
        expire_leases(session)
        delete_account(session, get_account(session, account_id))
    return Response(status_code=204)


@api.patch("/accounts/{account_id}/warmup")
def edit_warmup(account_id: int, payload: WarmupInput, request: Request):
    """开关自动保活养号，并保存中午、晚上等随机时段计划。"""
    previews = getattr(request.app.state, "warmup_previews", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    kill_targets: list[tuple[str, str]] = []
    with request.app.state.database.write() as session:
        expire_leases(session)
        account = get_account(session, account_id)
        active_ids: list[int] = []
        if not payload.enabled:
            for row in session.scalars(
                select(WarmupSession).where(
                    WarmupSession.account_id == account.id,
                    WarmupSession.status.in_(("queued", "running")),
                )
            ):
                active_ids.append(row.id)
                if local_mode and row.environment_id:
                    env = session.get(BrowserProfile, row.environment_id)
                    if env:
                        kill_targets.append((env.kind, env.external_id))
        set_warmup(session, account, payload)
        view = account_view(session, account)
    if isinstance(previews, dict):
        for sid in active_ids:
            previews.pop(sid, None)
    for kind, profile_id in dict.fromkeys(kill_targets):
        kill_local_profile_browsers(kind, profile_id, headless_only=True)
    return {"account": view}


@api.post("/accounts/{account_id}/warmup/run", status_code=202)
def run_warmup(account_id: int, request: Request):
    """立即排队一次养号，用于确认采集端能按计划执行。"""
    manager = getattr(request.app.state, "remote_browsers", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    with request.app.state.database.write() as session:
        account = get_account(session, account_id)
        env = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
        if remote_browser.is_environment_browser_open(manager, env, local_mode=local_mode):
            raise HTTPException(409, "该环境的独立浏览器正在打开中，请先关闭浏览器后再执行保活养号")
        return {"session": run_now(session, account)}


@api.get("/accounts/{account_id}/warmup/sessions")
def account_warmup_sessions(account_id: int, request: Request):
    """返回指定账号最近几次自动保活养号会话的实时进度与历史记录。"""
    previews = getattr(request.app.state, "warmup_previews", {})
    with request.app.state.database.read() as session:
        account = get_account(session, account_id)
        items = list_sessions(session, account.id)
        for item in items:
            item["has_preview"] = item["id"] in previews
            item["mute_audio"] = bool((item.get("plan") or {}).get("mute_audio", True))
        return {"sessions": items}


@api.post("/accounts/{account_id}/warmup/cancel")
def cancel_account_warmup(account_id: int, request: Request):
    """手动停止指定账号当前运行中或排队中的养号任务。"""
    previews = getattr(request.app.state, "warmup_previews", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    kill_targets: list[tuple[str, str]] = []
    with request.app.state.database.write() as session:
        account = get_account(session, account_id)
        active_ids: list[int] = []
        for row in session.scalars(
            select(WarmupSession).where(
                WarmupSession.account_id == account.id,
                WarmupSession.status.in_(("queued", "running")),
            )
        ):
            active_ids.append(row.id)
            if local_mode and row.environment_id:
                env = session.get(BrowserProfile, row.environment_id)
                if env:
                    kill_targets.append((env.kind, env.external_id))
        cancelled = cancel_active_sessions(
            session, account_id=account.id, reason="管理员已手动停止本次养号",
        )
    if isinstance(previews, dict):
        for sid in active_ids:
            previews.pop(sid, None)
    for kind, profile_id in dict.fromkeys(kill_targets):
        kill_local_profile_browsers(kind, profile_id, headless_only=True)
    return {"cancelled": cancelled}


@api.post("/warmup/cancel-active")
def cancel_all_active_warmup(request: Request):
    """停止全部运行中或排队中的养号任务，用于本地软件退出前安全收尾。"""
    previews = getattr(request.app.state, "warmup_previews", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    kill_targets: list[tuple[str, str]] = []
    with request.app.state.database.write() as session:
        if local_mode:
            for row in session.scalars(
                select(WarmupSession).where(WarmupSession.status.in_(("queued", "running")))
            ):
                if row.environment_id:
                    env = session.get(BrowserProfile, row.environment_id)
                    if env:
                        kill_targets.append((env.kind, env.external_id))
        cancelled = cancel_active_sessions(session, reason="软件关闭时已自动停止本次养号")
    if isinstance(previews, dict):
        previews.clear()
    for kind, profile_id in dict.fromkeys(kill_targets):
        kill_local_profile_browsers(kind, profile_id, headless_only=True)
    return {"cancelled": cancelled}


@api.get("/warmup/{session_id}/preview")
def get_warmup_preview(session_id: int, request: Request):
    """返回正在运行中的自动保活浏览器最新一帧实时画面。"""
    previews = getattr(request.app.state, "warmup_previews", {})
    entry = previews.get(session_id)
    if not entry:
        raise HTTPException(404, "暂无实时画面")
    return Response(content=entry[0], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@api.get("/proxies")
def list_proxies(request: Request):
    """读取有效的代理台账和上次探测结果。"""
    with request.app.state.database.read() as session:
        records = session.scalars(
            select(ProxyProfile).where(ProxyProfile.deleted_at.is_(None)).order_by(ProxyProfile.id)
        )
        return {"proxies": [proxy_view(row) for row in records]}


@api.post("/proxies", status_code=201)
def add_proxy(payload: ProxyInput, request: Request):
    """新增代理记录。"""
    from .runner_registry import sync_if_server
    with request.app.state.database.write() as session:
        proxy = save_proxy(session, payload)
        sync_if_server(request, session)
        return proxy_view(proxy)


@api.patch("/proxies/{proxy_id}")
def edit_proxy(proxy_id: int, payload: ProxyInput, request: Request):
    """以完整表单更新代理元数据。"""
    from .runner_registry import sync_if_server
    with request.app.state.database.write() as session:
        expire_leases(session)
        proxy = save_proxy(session, payload, get_proxy(session, proxy_id))
        sync_if_server(request, session)
        return proxy_view(proxy)


@api.delete("/proxies/{proxy_id}", status_code=204)
def remove_proxy(proxy_id: int, request: Request):
    """删除当前没有账号绑定的代理记录。"""
    from .runner_registry import sync_if_server
    with request.app.state.database.write() as session:
        delete_proxy(session, get_proxy(session, proxy_id))
        sync_if_server(request, session)
    return Response(status_code=204)


@api.post("/checks", status_code=202)
def create_checks(payload: CreateChecks, request: Request):
    """队列化一个或多个账号的手动核验，已有任务的账号返回为 skipped。"""
    manager = getattr(request.app.state, "remote_browsers", None)
    local_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "local"
    with request.app.state.database.write() as session:
        expire_leases(session)
        accounts = [get_account(session, account_id) for account_id in dict.fromkeys(payload.account_ids)]
        for account in accounts:
            env = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
            if remote_browser.is_environment_browser_open(manager, env, local_mode=local_mode):
                raise HTTPException(409, "该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测")
        return queue_runs(session, accounts, scope=payload.scope)


@api.post("/checks/{run_id}/cancel")
def cancel_check(run_id: int, request: Request):
    """取消误排队或采集端暂未启动的检测任务。"""
    with request.app.state.database.write() as session:
        return cancel_run(session, run_id)


@api.get("/evidence/{evidence_id}")
def get_evidence(evidence_id: str, request: Request):
    """在身份验证和记录归属检查后读取图片。"""
    if not fullmatch(r"[a-f0-9]{32}", evidence_id):
        raise HTTPException(404, "未找到证据")
    with request.app.state.database.read() as session:
        found = session.scalar(
            select(EvidenceFile.id)
            .join(CheckRun, CheckRun.id == EvidenceFile.run_id)
            .join(Account, Account.id == CheckRun.account_id)
            .where(
                EvidenceFile.id == evidence_id, Account.deleted_at.is_(None),
                Account.email_digest == CheckRun.email_digest,
            )
        )
        if not found:
            raise HTTPException(404, "未找到证据")
    target = request.app.state.evidence.path(evidence_id)
    if not target.is_file() or target.is_symlink():
        raise HTTPException(404, "证据文件不可用")
    return FileResponse(target, media_type="image/png", headers={"Content-Disposition": "inline"})


def visible_notifications():
    """列表、计数和批量已读共用账号范围，排除已删除或变更身份前的通知。"""
    return (
        select(Notification)
        .join(Account, Account.id == Notification.account_id)
        .outerjoin(CheckRun, CheckRun.id == Notification.run_id)
        .where(Account.deleted_at.is_(None), (CheckRun.email_digest == Account.email_digest) | (CheckRun.id.is_(None)))
    )


@api.get("/notifications")
def list_notifications(
    request: Request, unread: bool = False, limit: int = Query(100, ge=1, le=200),
):
    """返回最新通知及跨页未读数，让旧通知也能通过全部已读处理。"""
    statement = visible_notifications()
    pending = statement.where(Notification.read_at.is_(None))
    with request.app.state.database.read() as session:
        rows = session.scalars((pending if unread else statement).order_by(Notification.id.desc()).limit(limit)).all()
        count = session.scalar(pending.with_only_columns(func.count(Notification.id)))
        return {"notifications": [notification_view(row) for row in rows], "unread_count": count}


@api.post("/notifications/read-all")
def read_all_notifications(request: Request, through_id: int = Query(ge=1)):
    """以点击时列表的最新编号为界，保留并发到达的通知和已有阅读时间。"""
    with request.app.state.database.write() as session:
        visible_ids = visible_notifications().with_only_columns(Notification.id)
        result = session.execute(
            update(Notification)
            .where(Notification.id.in_(visible_ids), Notification.id <= through_id, Notification.read_at.is_(None))
            .values(read_at=now_utc())
            .execution_options(synchronize_session=False)
        )
        if result.rowcount:
            audit(session, "admin", "notification_read_all", "notification", through_id)
        return {"updated": result.rowcount}


@api.post("/notifications/{notice_id}/read")
def read_notification(notice_id: int, request: Request):
    """标记通知为已读，多次点击可安全重试。"""
    with request.app.state.database.write() as session:
        row = session.get(Notification, notice_id)
        if not row:
            raise HTTPException(404, "未找到通知")
        account = get_account(session, row.account_id)
        run = session.get(CheckRun, row.run_id) if row.run_id else None
        if run and account.email_digest != run.email_digest:
            raise HTTPException(404, "未找到通知")
        if not row.read_at:
            row.read_at = now_utc()
            audit(session, "admin", "notification_read", "notification", row.id)
        return notification_view(row)


@api.delete("/notifications")
def delete_all_notifications(request: Request, through_id: int | None = Query(None, ge=1)):
    """删除全部可见通知；提供 through_id 时保留并发新到达的通知。"""
    with request.app.state.database.write() as session:
        visible_ids = visible_notifications().with_only_columns(Notification.id)
        condition = Notification.id.in_(visible_ids)
        if through_id is not None:
            condition = condition & (Notification.id <= through_id)
        result = session.execute(
            delete(Notification).where(condition).execution_options(synchronize_session=False)
        )
        if result.rowcount:
            audit(session, "admin", "notification_delete_all", "notification", through_id or 0)
        return {"deleted": result.rowcount}


@api.delete("/notifications/{notice_id}", status_code=204)
def delete_notification(notice_id: int, request: Request):
    """删除单条可见通知。"""
    with request.app.state.database.write() as session:
        row = session.get(Notification, notice_id)
        if not row:
            raise HTTPException(404, "未找到通知")
        account = get_account(session, row.account_id)
        run = session.get(CheckRun, row.run_id) if row.run_id else None
        if run and account.email_digest != run.email_digest:
            raise HTTPException(404, "未找到通知")
        session.delete(row)
        audit(session, "admin", "notification_delete", "notification", notice_id)
    return Response(status_code=204)


@api.get("/catalog")
def get_catalog(request: Request):
    """返回官方来源的就绪情况和最后一次成功时间。"""
    with request.app.state.database.read() as session:
        return {"catalog": catalog_summary(session)}


@api.post("/catalog/refresh")
def refresh_catalog(request: Request):
    """手动刷新各官方来源。已有刷新时直接读取当前报告。"""
    updater = request.app.state.catalog
    refreshed = updater.refresh(force=True, actor="admin")
    with request.app.state.database.read() as session:
        return {"catalog": catalog_summary(session), "refreshed": refreshed}


@api.get("/catalog/{product_id}/history")
def get_catalog_history(product_id: str, request: Request):
    """显示指定产品官方名单的版本演进和地区差异。"""
    if product_id not in PRODUCTS:
        raise HTTPException(404, "没有此官方来源")
    with request.app.state.database.read() as session:
        return {"snapshots": catalog_history(session, product_id)}


@api.get("/audit")
def get_audit(request: Request, limit: int = Query(100, ge=1, le=300)):
    """读取最近的安全审计事件。记录只含动作、对象编号和时间。"""
    with request.app.state.database.read() as session:
        rows = session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit))
        return {
            "logs": [
                {
                    "id": row.id, "actor": row.actor, "action": row.action, "entity": row.entity,
                    "entity_id": row.entity_id, "created_at": row.created_at,
                }
                for row in rows
            ]
        }


@api.delete("/audit")
def delete_all_audit(request: Request, through_id: int | None = Query(None, ge=1)):
    """清空审计日志；提供 through_id 时保留并发新写入的记录。"""
    with request.app.state.database.write() as session:
        statement = delete(AuditLog)
        if through_id is not None:
            statement = statement.where(AuditLog.id <= through_id)
        result = session.execute(statement.execution_options(synchronize_session=False))
        return {"deleted": result.rowcount}


@api.delete("/audit/{log_id}", status_code=204)
def delete_audit_log(log_id: int, request: Request):
    """删除单条审计日志。"""
    with request.app.state.database.write() as session:
        row = session.get(AuditLog, log_id)
        if not row:
            raise HTTPException(404, "未找到审计日志")
        session.delete(row)
    return Response(status_code=204)


@api.get("/collector/environments/{kind}/{profile_id}")
def collector_environment_preflight(kind: str, profile_id: str, request: Request):
    """让采集端验证云端和本机绑定一致，只返回连接元数据。"""
    with request.app.state.database.read() as session:
        return {"environment": environment_preflight(session, kind, profile_id)}


@api.post("/collector/claim")
def collector_claim(payload: ClaimRequest, request: Request):
    """采集端主动取走最早的一条已排队任务；服务器模式下禁止旧桌面采集端抢单。"""
    if getattr(request.app.state.settings, "deploy_mode", "local") == "server":
        return {"job": None}
    with request.app.state.database.write() as session:
        return {"job": claim_run(session, payload.worker_id)}


@api.post("/collector/jobs/{run_id}/heartbeat")
def collector_heartbeat(run_id: int, payload: LeaseRequest, request: Request):
    """仅认领了此任务的采集端可为其延长租约。"""
    with request.app.state.database.write() as session:
        return heartbeat(session, run_id, payload.lease_token)


@api.post("/collector/jobs/{run_id}/complete")
def collector_complete(run_id: int, payload: CompleteRequest, request: Request):
    """接收脱敏后的地区、来源和截图并返回通知。"""
    return finish_run(request.app.state.database, request.app.state.evidence, run_id, payload)


@api.post("/collector/warmup/claim")
def collector_warmup_claim(payload: ClaimRequest, request: Request):
    """采集端取走最早排队的一次自动保活养号；服务器模式下禁止旧桌面采集端抢单。"""
    if getattr(request.app.state.settings, "deploy_mode", "local") == "server":
        return {"job": None}
    with request.app.state.database.write() as session:
        return {"job": claim_session(session, payload.worker_id)}


@api.post("/collector/warmup/{session_id}/heartbeat")
def collector_warmup_heartbeat(session_id: int, payload: WarmupHeartbeatRequest, request: Request):
    """养号期间延长租约，并可选上报实时动作列表、观看秒数与预览画面。"""
    with request.app.state.database.write() as session:
        reply = warmup_heartbeat(
            session, session_id, payload.lease_token,
            actions=payload.actions, watch_seconds=payload.watch_seconds,
        )
    if payload.preview_jpeg_b64:
        try:
            raw = b64decode(payload.preview_jpeg_b64, validate=True)
        except (binascii.Error, ValueError):
            raw = b""
        if 0 < len(raw) <= 450 * 1024 and raw.startswith(b"\xff\xd8\xff"):
            previews = getattr(request.app.state, "warmup_previews", None)
            if isinstance(previews, dict):
                previews[session_id] = (raw, now_utc().isoformat())
                while len(previews) > 20:
                    previews.pop(next(iter(previews)), None)
    return reply


@api.post("/collector/warmup/{session_id}/complete")
def collector_warmup_complete(session_id: int, payload: WarmupComplete, request: Request):
    """接收观看时长、点赞与行为列表，并更新账号保活统计。"""
    result = finish_session(request.app.state.database, session_id, payload)
    previews = getattr(request.app.state, "warmup_previews", None)
    if isinstance(previews, dict):
        previews.pop(session_id, None)
    return result
