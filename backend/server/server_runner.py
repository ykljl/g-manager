"""云端运行器任务队列：核验、养号、语言检测与代理出口测试。"""

from datetime import timedelta
import json
import os
import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import remote_browser
from .database import now_utc
from .ledger import get_environment
from .models import (
    Account, BrowserProfile, CheckRun, EnvironmentNetwork, EnvironmentNetworkCheck,
    PendingAccountBinding, ProxyProfile, WarmupSession,
)
from .pending_bindings import queue_binding
from .records import safe_text
from .regions import country_code
from .runs import claim_run, expire_leases, queue_runs
from .schemas import EnvironmentCheckInput

router = APIRouter(prefix="/api")
LEASE = timedelta(minutes=15)
NETWORK_LEASE = timedelta(minutes=3)


def _is_server_deploy_mode() -> bool:
    return os.environ.get("GM_DEPLOY_MODE", "").strip().lower() == "server"


def selected_runner_settings(session, environment: BrowserProfile) -> dict | None:
    """Server runner reads only browser entries selected by the admin registry."""
    if _is_server_deploy_mode() and environment.deleted_at is None and environment.kind in {"chrome", "edge"}:
        return {"worker_id": "server-runner", "browser_profiles": {environment.external_id: environment.kind}}
    from .runner_registry import DEFAULT_CONFIG
    try:
        registry = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    profiles = registry.get("browser_profiles") or {}
    if profiles.get(environment.external_id) != environment.kind:
        return None
    return registry


def server_owns_environment(session, environment: BrowserProfile) -> bool:
    return selected_runner_settings(session, environment) is not None


def selected_environment_ids(session) -> set[int]:
    """返回所有在 runner.json 中显式选中的有效桌面环境 ID；server 模式下默认接管全部有效桌面环境。"""
    if _is_server_deploy_mode():
        return set(session.scalars(select(BrowserProfile.id).where(
            BrowserProfile.deleted_at.is_(None),
            BrowserProfile.kind.in_(("chrome", "edge")),
        )))
    from .runner_registry import DEFAULT_CONFIG
    try:
        profiles = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8")).get("browser_profiles") or {}
    except (OSError, ValueError):
        return set()
    if not isinstance(profiles, dict) or not profiles:
        return set()
    rows = session.scalars(select(BrowserProfile).where(
        BrowserProfile.deleted_at.is_(None),
        BrowserProfile.kind.in_(("chrome", "edge")),
        BrowserProfile.external_id.in_(profiles.keys()),
    )).all()
    return {env.id for env in rows if profiles.get(env.external_id) == env.kind}


def server_environment_ids(session) -> set[int]:
    """兼容旧调用名，返回当前归服务器运行器接管的环境 ID 集合。"""
    return selected_environment_ids(session)


def expire_network_leases(session) -> None:
    """回收超时的云端出口检测租约，防止按钮永久停留在测试中。"""
    now = now_utc()
    expired = session.scalars(select(EnvironmentNetworkCheck).where(
        EnvironmentNetworkCheck.status == "running",
        EnvironmentNetworkCheck.lease_expires_at <= now,
    )).all()
    for row in expired:
        row.status = "failed"
        row.completed_at = now
        row.reason = "服务器出口检测租约超时。"


def claim_server_warmup(session, worker_id: str) -> dict | None:
    """Claim a queued warmup only if its account environment belongs to this runner."""
    from .warmup import expire_sessions
    now = now_utc()
    expire_sessions(session, now)
    busy = select(CheckRun.id).where(CheckRun.status.in_(("queued", "running")),
        (CheckRun.environment_id == WarmupSession.environment_id) |
        (CheckRun.account_id == WarmupSession.account_id)).exists()
    occupied_alias = WarmupSession.__table__.alias("server_running_warmup")
    occupied = select(occupied_alias.c.id).where(occupied_alias.c.status == "running",
        (occupied_alias.c.environment_id == WarmupSession.environment_id) |
        (occupied_alias.c.account_id == WarmupSession.account_id)).exists()
    ids = selected_environment_ids(session)
    if not ids:
        return None
    candidates = session.execute(select(WarmupSession, Account, BrowserProfile)
        .join(Account, Account.id == WarmupSession.account_id)
        .join(BrowserProfile, BrowserProfile.id == WarmupSession.environment_id)
        .where(WarmupSession.status == "queued", ~busy, ~occupied,
               BrowserProfile.id.in_(ids))
        .order_by(WarmupSession.id).limit(8))
    for row, account, env in candidates:
        if (account.deleted_at is None and account.warmup_enabled and account.last_signed_in_at
                and not env.deleted_at and env.kind in {"chrome", "edge"}
                and account.browser_profile_id == env.id and env.platform_revision == row.environment_revision
                and env.proxy_id == row.proxy_id):
            break
        row.status = "cancelled"; row.completed_at = now; row.reason = "环境配置已变化，已取消养号任务。"
    else:
        return None
    row.status = "running"; row.worker_id = worker_id; row.started_at = now
    row.lease_expires_at = now + timedelta(minutes=15)
    from secrets import token_urlsafe
    from .records import digest
    token = token_urlsafe(32); row.lease_digest = digest(token)
    account.warmup_state = "running"; account.warmup_started_at = now
    proxy = session.get(ProxyProfile, env.proxy_id) if env.proxy_id else None
    return {"id": row.id, "kind": "warmup", "account_id": account.id,
        "environment_id": env.id, "environment_revision": env.platform_revision,
        "expected_country": env.expected_country, "email_digest": account.email_digest,
        "browser": {"kind": env.kind, "profile_id": env.external_id, "options": env.options},
        "proxy": {"id": proxy.id, "name": proxy.name, "host": proxy.host, "port": proxy.port,
                  "protocol": proxy.protocol, "expected_country": proxy.expected_country} if proxy else None,
        "plan": row.plan, "lease_token": token, "lease_expires_at": row.lease_expires_at}


@router.post("/environments/{environment_id}/server-check", status_code=202)
def queue_server_environment_check(environment_id: int, request: Request, data: EnvironmentCheckInput | None = None):
    """Queue a normal Google check for an environment explicitly assigned to the server runner."""
    manager = getattr(request.app.state, "remote_browsers", None)
    with request.app.state.database.write() as session:
        expire_leases(session)
        env = get_environment(session, environment_id)
        if not server_owns_environment(session, env):
            raise HTTPException(409, "请先在服务器运行器页选择该环境，并迁移浏览器配置。")
        if remote_browser.is_environment_browser_open(manager, env, local_mode=False):
            raise HTTPException(409, "该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测")
        account = session.scalar(select(Account).where(
            Account.browser_profile_id == env.id, Account.deleted_at.is_(None)))
        if not account:
            binding = session.get(PendingAccountBinding, env.id)
            if binding:
                if data and data.scope != "all":
                    raise HTTPException(409, "首次登录核验必须完整执行。")
                result = queue_binding(session, binding)
                if "queued" not in result:
                    run_id = result.get("run_id") or result.get("id")
                    result = {
                        **result,
                        "queued": [{"id": run_id, "status": result.get("status", "queued")}] if run_id else [],
                        "skipped": [],
                    }
                return result
            raise HTTPException(409, "先绑定 Google 账号。")
        return queue_runs(session, [account], scope=data.scope if data else "all")


@router.post("/environments/{environment_id}/server-locale", status_code=202)
def queue_server_locale(environment_id: int, request: Request):
    manager = getattr(request.app.state, "remote_browsers", None)
    with request.app.state.database.write() as session:
        expire_leases(session)
        env = get_environment(session, environment_id)
        if not server_owns_environment(session, env):
            raise HTTPException(409, "请先在服务器运行器页选择该环境并迁移浏览器配置。")
        if remote_browser.is_environment_browser_open(manager, env, local_mode=False):
            raise HTTPException(409, "该环境的独立浏览器正在打开中，请先关闭浏览器后再检测语言")
        account = session.scalar(select(Account).where(Account.browser_profile_id == env.id,
                                                       Account.deleted_at.is_(None)))
        if not account:
            raise HTTPException(409, "先绑定 Google 账号。")
        return queue_runs(session, [account], scope="locale")


@router.post("/environments/{environment_id}/server-network", status_code=202)
def queue_server_network(environment_id: int, request: Request):
    with request.app.state.database.write() as session:
        expire_network_leases(session)
        env = get_environment(session, environment_id)
        if not server_owns_environment(session, env):
            raise HTTPException(409, "请先在服务器运行器页选择该环境。")
        existing = session.scalar(select(EnvironmentNetworkCheck).where(
            EnvironmentNetworkCheck.environment_id == env.id,
            EnvironmentNetworkCheck.configuration_at == env.updated_at,
            EnvironmentNetworkCheck.status.in_(("queued", "running")),
        ).order_by(EnvironmentNetworkCheck.id.desc()).limit(1))
        if existing:
            return {"id": existing.id, "status": existing.status, "skipped": True}
        job = EnvironmentNetworkCheck(environment_id=env.id, configuration_at=env.updated_at,
                                      status="queued", created_at=now_utc())
        session.add(job); session.flush()
        return {"id": job.id, "status": job.status, "skipped": False}


class RunnerClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    worker_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")


@router.post("/runner/claim")
def claim_server_task(data: RunnerClaimInput, request: Request):
    """Claim the next check, warmup, or network probe exclusively for the cloud runner."""
    from .runner_registry import record_runner_heartbeat
    record_runner_heartbeat(data.worker_id)
    with request.app.state.database.write() as session:
        expire_leases(session)
        expire_network_leases(session)
        ids = selected_environment_ids(session)
        if not ids:
            return {"kind": None, "job": None}
        job = claim_run(session, data.worker_id, environment_ids=ids)
        if job:
            return {"kind": "check", "job": job}
        warm = claim_server_warmup(session, data.worker_id)
        if warm:
            return {"kind": "warmup", "job": warm}
        now = now_utc()
        candidates = session.scalars(select(EnvironmentNetworkCheck).where(
            EnvironmentNetworkCheck.status == "queued",
            EnvironmentNetworkCheck.environment_id.in_(ids),
        ).order_by(EnvironmentNetworkCheck.id).limit(8)).all()
        for network in candidates:
            env = session.get(BrowserProfile, network.environment_id)
            if not env or env.deleted_at or not server_owns_environment(session, env):
                network.status = "failed"; network.completed_at = now; network.reason = "环境已移出服务器运行器。"
                continue
            if env.updated_at != network.configuration_at:
                network.status = "failed"; network.completed_at = now; network.reason = "环境配置已变化，请重新测试。"
                continue
            network.status = "running"; network.worker_id = data.worker_id; network.started_at = now
            network.lease_token = secrets.token_urlsafe(32); network.lease_expires_at = now + NETWORK_LEASE
            proxy = session.get(ProxyProfile, env.proxy_id) if env.proxy_id else None
            return {"kind": "network", "job": {
                "id": network.id,
                "lease_token": network.lease_token,
                "environment_id": env.id,
                "configuration_at": env.updated_at.isoformat(),
                "browser": {"kind": env.kind, "profile_id": env.external_id, "proxy_id": env.proxy_id},
                "proxy": {
                    "id": proxy.id, "host": proxy.host, "port": proxy.port, "protocol": proxy.protocol,
                } if proxy and not proxy.deleted_at else None,
            }}
        return {"kind": None, "job": None}


@router.post("/runner/network/{job_id}/complete")
def complete_server_network(job_id: int, payload: dict, request: Request):
    with request.app.state.database.write() as session:
        expire_network_leases(session)
        row = session.get(EnvironmentNetworkCheck, job_id)
        if not row or row.status != "running" or not secrets.compare_digest(str(payload.get("lease_token", "")), row.lease_token or ""):
            raise HTTPException(409, "出口检测租约已失效。")
        result = payload.get("result") or {}
        if not isinstance(result, dict):
            raise HTTPException(422, "出口检测字段无效。")
        allowed = {"http_ok", "dns_ok", "tcp_ok", "exit_ip", "exit_country", "reason", "checked_at"}
        if set(result) - allowed:
            raise HTTPException(422, "出口检测字段无效。")
        now = now_utc()
        normalized = {
            "http_ok": result.get("http_ok"),
            "dns_ok": result.get("dns_ok"),
            "tcp_ok": result.get("tcp_ok"),
            "exit_ip": result.get("exit_ip"),
            "exit_country": country_code(result.get("exit_country")) if result.get("exit_country") else None,
            "reason": safe_text(result.get("reason"), 500) if result.get("reason") else None,
            "checked_at": result.get("checked_at") or now.isoformat(),
        }
        row.result = normalized
        row.completed_at = now
        row.status = "completed" if normalized.get("http_ok") else "failed"
        row.reason = normalized.get("reason")
        env = session.get(BrowserProfile, row.environment_id)
        if env and env.proxy_id:
            proxy = session.get(ProxyProfile, env.proxy_id)
            if proxy and not proxy.deleted_at:
                proxy.last_result = {
                    **normalized,
                    "expected_country": proxy.expected_country,
                    "source_url": "https://www.cloudflare.com/cdn-cgi/trace",
                }
        if (
            env and env.updated_at == row.configuration_at
            and normalized.get("http_ok") and normalized.get("exit_ip") and normalized.get("exit_country")
        ):
            session.merge(EnvironmentNetwork(
                environment_id=env.id,
                configuration_at=env.updated_at,
                checked_at=now,
                exit_ip=normalized["exit_ip"],
                exit_country=normalized["exit_country"],
                source="proxy_test" if env.proxy_id else "direct_test",
            ))
        return {"id": row.id, "status": row.status, "result": normalized, "reason": row.reason}


@router.post("/runner/locale/{run_id}/complete")
def complete_server_locale(run_id: int, payload: dict, request: Request):
    """Complete a locale-only run without fabricating Google or proxy observations."""
    from .runs import finish_run
    from .schemas import CompleteRequest
    from pydantic import ValidationError
    try:
        receipt = CompleteRequest.model_validate(payload)
    except ValidationError:
        raise HTTPException(422, "语言检测结果格式无效。") from None
    if receipt.search or receipt.terms or receipt.proxy or receipt.browser_network:
        raise HTTPException(422, "语言检测只能提交浏览器语言样本。")
    with request.app.state.database.read() as session:
        run = session.get(CheckRun, run_id)
        if not run or run.scope != "locale":
            raise HTTPException(404, "语言检测任务不存在。")
    return finish_run(request.app.state.database, request.app.state.evidence, run_id, receipt)
