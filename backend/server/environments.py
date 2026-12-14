"""管理独立设备环境，并把手机人工观察与自动核验分开保存。"""

from datetime import datetime, timedelta, timezone  # Python 标准库：允许手机时钟有少量误差，并统一同步代理探测时间。
from uuid import uuid4  # Python 标准库：生成不复用旧浏览器会话的新平台标识。
from fastapi import HTTPException  # FastAPI：报告绑定、归档和格式冲突。
from sqlalchemy import select  # SQLAlchemy：查询环境、任务和观察记录。
from sqlalchemy.orm import Session  # SQLAlchemy：所有写入使用调用方的事务。

from .database import now_utc  # 项目模块：统一场景中的 UTC 时间。
from .ledger import account_view, assert_not_active, attached_account, bind_account, get_environment, get_proxy, proxy_view
from .models import (
    Account, BrowserProfile, CheckRun, EnvironmentNetwork, EnvironmentNetworkCheck, EnvironmentObservation, EnvironmentPlatform,
    PendingAccountBinding, ProxyProfile, SearchResult, TermsResult,
)
from .platforms import ensure_available_selector, save_platform_revision
from .pending_bindings import inspect_binding  # 项目模块：读取尚未形成账号的登录确认进度。
from .records import audit, safe_text  # 项目模块：登记编辑审计和清理潜在账号文本。
from .regions import search_location_region  # 项目模块：从明确地点名称识别地区。
from .reporting import ACTIVE_STATUSES, SOURCE_LABELS, latest_completed, merged_run_view, run_query, run_view
from .schemas import (
    EnvironmentConnectionProbeInput, EnvironmentInput, EnvironmentPatch, EnvironmentProbeInput, MOBILE_KINDS,
    MobileObservationInput,
)

TEST_SOURCES = {"proxy_test", "direct_test"}


def store_connection_probe(session: Session, environment: BrowserProfile, probe: EnvironmentProbeInput) -> None:
    """核对当前端点并保存成功试连。表单和列表共用同一套网络证据。"""
    if environment.kind not in {"chrome", "edge"}:
        raise HTTPException(422, "只有本机 Chrome 或 Edge 环境可以保存 Windows 连接测试")
    proxy = get_proxy(session, environment.proxy_id) if environment.proxy_id else None
    expected = (proxy.host, proxy.port, proxy.protocol) if proxy else None
    endpoint = probe.endpoint
    tested = (endpoint.host, endpoint.port, endpoint.protocol) if endpoint else None
    if tested != expected:
        raise HTTPException(409, "代理端点已变更，请刷新环境后重新测试")
    session.merge(EnvironmentNetwork(
        environment_id=environment.id, configuration_at=environment.updated_at, checked_at=probe.checked_at,
        exit_ip=probe.exit_ip, exit_country=probe.exit_country, source="proxy_test" if proxy else "direct_test",
    ))
    if proxy:
        checked_at_utc = probe.checked_at.astimezone(timezone.utc)
        checked_iso = checked_at_utc.isoformat().replace("+00:00", "Z")
        previous = proxy.last_result or {}
        previous_ts = None
        if isinstance(previous.get("checked_at"), str):
            try:
                previous_ts = datetime.fromisoformat(previous["checked_at"].replace("Z", "+00:00"))
            except ValueError:
                previous_ts = None
        if previous_ts is None or previous_ts <= checked_at_utc:
            proxy.last_result = {
                "checked_at": checked_iso,
                "dns_ok": True,
                "tcp_ok": True,
                "http_ok": True,
                "exit_ip": probe.exit_ip,
                "exit_country": probe.exit_country,
                "reason": None,
                "expected_country": proxy.expected_country,
                "source_url": "https://www.cloudflare.com/cdn-cgi/trace",
            }


def record_connection_probe(session: Session, environment: BrowserProfile, probe: EnvironmentConnectionProbeInput) -> None:
    """在写事务内核对列表快照，仅保存当前环境的新出口，保留配置时间和账号核验记录。"""
    if probe.configuration_at != environment.updated_at or probe.proxy_id != environment.proxy_id:
        raise HTTPException(409, "环境配置已变更，请刷新环境后重新测试")
    now = now_utc()
    if not now - timedelta(minutes=5) <= probe.checked_at <= now + timedelta(minutes=5):
        raise HTTPException(422, "试连时间与服务器相差超过五分钟，请核对电脑时间后重新测试")
    current = session.get(EnvironmentNetwork, environment.id)
    if current and current.configuration_at == environment.updated_at and current.checked_at >= probe.checked_at:
        # 两台客户端可能先后开始、逆序结束。保留时间较新的测量结果。
        raise HTTPException(409, "当前配置已有同一时刻或更新的出口记录，请刷新环境")
    store_connection_probe(session, environment, probe)
    audit(session, "admin", "environment_connection_probe", "environment", environment.id)


def create_environment(session: Session, data: EnvironmentInput) -> BrowserProfile:
    """新增浏览器或手机台账，不需要账号登录或代理凭据。"""
    ensure_available_selector(session, data.kind, data.external_id)
    if data.proxy_id:
        get_proxy(session, data.proxy_id)
    values = data.model_dump(exclude={"connection_probe"})
    values["options"] = data.options.model_dump(exclude_unset=True)
    environment = BrowserProfile(**values)
    session.add(environment)
    session.flush()
    save_platform_revision(session, environment)
    if data.connection_probe:
        store_connection_probe(session, environment, data.connection_probe)
    audit(session, "admin", "environment_create", "environment", environment.id)
    return environment


def update_environment(session: Session, environment: BrowserProfile, data: EnvironmentPatch) -> None:
    """保存编辑字段。平台或标识变更将开启独立版本，同时保留既有记录。"""
    values = data.model_dump(exclude_unset=True, exclude={"connection_probe", "detach_account"})
    for key in values.keys() - {"expected_country", "proxy_id"}:
        if values[key] is None:
            raise HTTPException(422, f"字段 {key} 不接受空值")
    account = attached_account(session, environment.id)
    if account:
        assert_not_active(session, account.id)
    if session.get(PendingAccountBinding, environment.id):
        raise HTTPException(409, "请先完成或取消此环境的账号绑定")
    if values.get("proxy_id"):
        get_proxy(session, values["proxy_id"])

    kind = values.get("kind", environment.kind)
    external_id = values.get("external_id", environment.external_id)
    if kind != environment.kind and external_id.casefold() == environment.external_id.casefold():
        if kind == "adspower":
            raise HTTPException(422, "切换到 AdsPower 时请输入未使用过的实际配置 ID")
        # 新浏览器目录采用随机标识；切回之前的平台也不会继承旧会话。
        external_id = f"{kind}-{uuid4().hex}"
        values["external_id"] = external_id
    identity_changed = (kind, external_id) != (environment.kind, environment.external_id)
    if not identity_changed and data.detach_account:
        raise HTTPException(422, "仅切换平台或标识时可随编辑确认解绑")

    previous_route = (environment.kind, environment.external_id, environment.proxy_id)
    previous_options = environment.options
    previous_version = environment.updated_at
    if identity_changed:
        if session.scalar(select(CheckRun.id).where(
            CheckRun.environment_id == environment.id, CheckRun.status.in_(ACTIVE_STATUSES),
        ).limit(1)):
            raise HTTPException(409, "请先完成或取消此环境的核验任务")
        if account and not data.detach_account:
            raise HTTPException(409, "切换平台前，请明确确认解绑当前 Google 账号")
        if data.connection_probe:
            raise HTTPException(422, "切换后请重新打开新平台并检测出口")
        ensure_available_selector(session, kind, external_id)
        platform = session.get(EnvironmentPlatform, (environment.id, environment.platform_revision))
        network = session.get(EnvironmentNetwork, environment.id)
        if network and network.configuration_at >= platform.started_at:
            # 保留旧平台最后一次网络证据，而当前页只读取新配置产生的测量。
            platform.archived_network = {
                "checked_at": network.checked_at.isoformat(), "exit_ip": network.exit_ip,
                "exit_country": network.exit_country, "source": network.source,
            }
        if account:
            bind_account(session, account, None)
        environment.platform_revision += 1

    for key, value in values.items():
        setattr(environment, key, value)
    if account and not identity_changed:
        account.proxy_id = environment.proxy_id
    environment.updated_at = now_utc()
    if previous_options != environment.options or previous_route != (kind, external_id, environment.proxy_id):
        environment.browser_locale = None
    if identity_changed:
        save_platform_revision(session, environment)
        audit(session, "admin", "environment_platform_switch", "environment", environment.id)
    elif data.connection_probe:
        store_connection_probe(session, environment, data.connection_probe)
    elif previous_route == (environment.kind, environment.external_id, environment.proxy_id):
        network = session.get(EnvironmentNetwork, environment.id)
        if network and network.source in TEST_SOURCES and network.configuration_at == previous_version:
            # 修改名称、备注和区域偏好不会改变同一网络或代理的试连结果。
            network.configuration_at = environment.updated_at
    audit(session, "admin", "environment_update", "environment", environment.id)


def archive_environment(session: Session, environment: BrowserProfile) -> None:
    """归档环境台账并留下证据和硬件配置，让用户先明确解绑已有账号。"""
    if attached_account(session, environment.id):
        raise HTTPException(409, "请先解绑此环境的账号")
    environment.deleted_at = environment.updated_at = now_utc()
    audit(session, "admin", "environment_delete", "environment", environment.id)


def observation_view(row: EnvironmentObservation) -> dict:
    """显示用户明确提供的出口、搜索文字、条款文字和观察时间。"""
    search_country, _subdivision = search_location_region(row.search_location)
    return {
        "id": row.id,
        "environment_id": row.environment_id,
        "environment_revision": row.environment_revision,
        "source": "device_manual",
        "observed_at": row.observed_at,
        "created_at": row.created_at,
        "exit_ip": row.exit_ip,
        "exit_country": row.exit_country,
        "search_location": row.search_location,
        "search_country": search_country,
        "search_source_original": row.search_source_original,
        "search_source_chinese": SOURCE_LABELS.get(row.search_source_original.casefold(), "未知定位依据")
        if row.search_source_original else None,
        "terms_country_original": row.terms_country_original,
        "terms_effective_date": row.terms_effective_date,
        "terms_signed_in_verified": False,
        "notes": row.notes,
    }


def record_observation(
    session: Session, environment_id: int, data: MobileObservationInput, *, actor: str = "admin",
) -> dict:
    """在指定 Android/iOS 环境附加人工记录，且不参与账号的自动产品判定。"""
    environment = get_environment(session, environment_id)
    if environment.kind not in MOBILE_KINDS:
        raise HTTPException(409, "只有手机环境支持人工设备观察")
    now = now_utc()
    if not now - timedelta(days=365) <= data.observed_at <= now + timedelta(minutes=5):
        raise HTTPException(422, "观察时间须在过去一年内，且不能比服务器晚超过五分钟")
    values = data.model_dump()
    for key, limit in (("search_location", 240), ("search_source_original", 240),
                       ("terms_country_original", 160), ("notes", 1000)):
        values[key] = safe_text(values[key], limit)
    if not any(value for key, value in values.items() if key != "observed_at"):
        raise HTTPException(422, "请至少填写一项观察数据或备注")
    account = attached_account(session, environment.id)
    row = EnvironmentObservation(
        environment_id=environment.id,
        environment_revision=environment.platform_revision,
        account_id=account.id if account else None,
        account_email_digest=account.email_digest if account else None,
        **values,
    )
    session.add(row)
    session.flush()
    audit(session, actor, "environment_observation_create", "environment", environment.id)
    return observation_view(row)


def observation_query(environment_id: int, revision: int, account: Account | None):
    """人工观察按环境、平台版本和账号隔离。未绑定记录仅在未绑定时可见。"""
    return select(EnvironmentObservation).where(
        EnvironmentObservation.environment_id == environment_id,
        EnvironmentObservation.environment_revision == revision,
        EnvironmentObservation.account_id == (account.id if account else None),
        EnvironmentObservation.account_email_digest == (account.email_digest if account else None),
    )


def latest_run_view(
    session: Session, account: Account | None, environment: BrowserProfile, run: CheckRun | None,
) -> dict | None:
    """单项复检只更新一项，列表仍要展示另一项与最近一次有效出口结果。"""
    return merged_run_view(session, account, environment, run)


def environment_view(session: Session, env: BrowserProfile) -> dict:
    """将环境、关联账号、探测任务与最近的人工观察组合为可显示记录。"""
    account = attached_account(session, env.id)
    account_info = account_view(session, account) if account else None
    latest = latest_completed(session, account, environment=env) if account else None
    observation = session.scalar(
        observation_query(env.id, env.platform_revision, account).order_by(EnvironmentObservation.observed_at.desc(), EnvironmentObservation.id.desc()).limit(1)
    )
    active = account_info["active_run"] if account_info else None
    pending, binding_failure = inspect_binding(session, env) if not account else (None, None)
    if pending and pending["status"] in {"queued", "running"}:
        active = {"id": pending["run_id"], "status": pending["status"]}
    network_check = session.scalar(select(EnvironmentNetworkCheck).where(
        EnvironmentNetworkCheck.environment_id == env.id,
        EnvironmentNetworkCheck.configuration_at == env.updated_at,
        EnvironmentNetworkCheck.status.in_(("queued", "running")),
    ).order_by(EnvironmentNetworkCheck.id.desc()).limit(1))
    network = session.get(EnvironmentNetwork, env.id)
    return {
        "id": env.id,
        "name": env.name,
        "kind": env.kind,
        "external_id": env.external_id,
        "platform_revision": env.platform_revision,
        "expected_country": env.expected_country,
        "proxy_id": env.proxy_id,
        "proxy": proxy_view(session.get(ProxyProfile, env.proxy_id)) if env.proxy_id else None,
        "account": account_info,
        "pending_account": pending,
        "binding_failure": binding_failure,
        "latest": latest_run_view(session, account, env, latest),
        "active_run": active,
        "active_network_check": {"id": network_check.id, "status": network_check.status}
        if network_check else None,
        "latest_observation": observation_view(observation) if observation else None,
        "network": {"checked_at": network.checked_at, "exit_ip": network.exit_ip, "exit_country": network.exit_country,
                    "source": network.source}
        if network and network.configuration_at == env.updated_at else None,
        "status": active["status"] if active else latest.status if latest else "observed" if observation else "unchecked",
        "created_at": env.created_at,
        "updated_at": env.updated_at,
        "notes": env.notes,
        "options": env.options,
        "browser_locale": env.browser_locale,
    }


def environment_history(
    session: Session, environment: BrowserProfile, limit: int, before_id: int | None,
    platform_revision: int | None = None,
) -> dict:
    """默认返回当前平台历史。显式选择旧版本时仍按当前账号身份隔离。"""
    revision = platform_revision or environment.platform_revision
    platforms = list(session.scalars(select(EnvironmentPlatform).where(
        EnvironmentPlatform.environment_id == environment.id,
    ).order_by(EnvironmentPlatform.revision.desc())))
    if not any(platform.revision == revision for platform in platforms):
        raise HTTPException(404, "环境平台版本不存在")
    account = attached_account(session, environment.id)
    rows: list[CheckRun] = []
    if account:
        history = run_query(account).where(
            CheckRun.completed_at.is_not(None), CheckRun.environment_id == environment.id,
            CheckRun.environment_revision == revision,
        )
        if before_id:
            history = history.where(CheckRun.id < before_id)
        rows = list(session.scalars(history.order_by(CheckRun.id.desc()).limit(limit + 1)))
    observations = session.scalars(
        observation_query(environment.id, revision, account).order_by(EnvironmentObservation.observed_at.desc(), EnvironmentObservation.id.desc()).limit(200)
    )
    return {
        "environment": environment_view(session, environment),
        "history_platform_revision": revision,
        "platforms": [
            {"revision": platform.revision, "kind": platform.kind, "external_id": platform.external_id,
             "started_at": platform.started_at, "archived_network": platform.archived_network}
            for platform in platforms
        ],
        "history": [run_view(session, row) for row in rows[:limit]],
        "observations": [observation_view(row) for row in observations],
        "next_before_id": rows[limit - 1].id if len(rows) > limit else None,
    }
