"""自动保活养号：随机时段排队、租约、行为结果与统计。

养号只读取账号已有的登录状态：由 Windows 采集端在专用浏览器配置中播放视频、
偶尔点赞、做几次普通 Google 搜索，不提交密码、不改账号设置。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta  # Python 标准库：时段计算与租约。
from hmac import compare_digest  # Python 标准库：常数时间比较租约摘要。
from random import Random  # Python 标准库：在配置的时段内随机取一个开始时间。
from secrets import token_urlsafe  # Python 标准库：生成短期且不可猜测的租约。
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # Python 标准库：按环境时区计算中午和晚上。

from fastapi import HTTPException  # FastAPI：报告无效租约、状态冲突和缺失记录。
from sqlalchemy import select  # SQLAlchemy：查询排队会话和账号任务。
from sqlalchemy.orm import Session  # SQLAlchemy：入队、完成和统计共用同一事务。

from .browser_locale import record_job_locale
from .database import Database, now_utc  # 项目模块：提交时序和事务。
from .models import Account, BrowserProfile, CheckRun, ProxyProfile, WarmupSession  # 项目模块：账号、环境与保活会话。
from .records import audit, digest, safe_text  # 项目模块：审计、租约摘要和文本脱敏。
from .reporting import ACTIVE_STATUSES  # 项目模块：与核验任务共用进行中状态。
from .schemas import DESKTOP_KINDS, WarmupComplete, WarmupInput  # 项目模块：已校验的保活输入。

WARMUP_LEASE = timedelta(minutes=50)
# 两次养号之间的最短间隔，避免把随机时段挤在一起。
DEFAULT_PLAN = {
    "timezone": "",
    "windows": [{"start": "11:30", "end": "14:00"}, {"start": "19:30", "end": "22:30"}],
    "watch_minutes": [8, 20],
    "videos": [1, 3],
    "like_chance": 0.35,
    "search_chance": 0.5,
    "google_chance": 0.4,
    "gap_minutes": 90,
    "mute_audio": True,
}
REASONS = {
    "invalid_login": "Google 登录状态不可用，养号未执行",
    "account_mismatch": "Google 当前账号与台账不匹配，养号已停止",
    "security_challenge": "Google 提示需要人工验证，养号已暂停",
    "consent_required": "Google 正在等待手动确认隐私选项，养号已暂停",
    "browser_unavailable": "采集端未能打开绑定的浏览器环境",
    "browser_sign_in_unsupported": "Google 暂不允许在此浏览器登录",
    "proxy_binding_mismatch": "本机和台账的代理绑定不一致，已暂停打开 Google",
    "proxy_credentials_missing": "Windows 凭据库未提供绑定代理的认证资料",
    "browser_network_unverified": "未能验证浏览器实际出口，已暂停打开 Google",
    "network_error": "采集端访问 Google 或 YouTube 失败",
    "internal_error": "采集端返回运行错误，请查看 Windows 采集端日志",
    "collector_timeout": "采集端租约过期，本次养号已作废",
    "cancelled": "管理员取消了排队中的养号",
    "data_missing": "本次养号没有取得可用的观看记录",
    "idle_session": "浏览器没有播放任何视频",
}


def plan_with_defaults(plan: dict | None) -> dict:
    """合并用户计划与默认值，并保证时段和分钟范围始终有效。"""
    merged = dict(DEFAULT_PLAN)
    for key, value in (plan or {}).items():
        if key in DEFAULT_PLAN and value not in (None, "", []):
            merged[key] = value
    windows = [
        {"start": window["start"], "end": window["end"]}
        for window in merged.get("windows") or []
        if isinstance(window, dict) and window.get("start") and window.get("end")
    ]
    merged["windows"] = windows or [dict(item) for item in DEFAULT_PLAN["windows"]]
    for key in ("watch_minutes", "videos"):
        values = merged.get(key)
        if not isinstance(values, list) or len(values) != 2 or values[0] > values[1]:
            merged[key] = list(DEFAULT_PLAN[key])
    for key in ("like_chance", "search_chance", "google_chance"):
        try:
            merged[key] = min(max(float(merged[key]), 0.0), 1.0)
        except (TypeError, ValueError):
            merged[key] = DEFAULT_PLAN[key]
    try:
        merged["gap_minutes"] = min(max(int(merged["gap_minutes"]), 15), 720)
    except (TypeError, ValueError):
        merged["gap_minutes"] = DEFAULT_PLAN["gap_minutes"]
    merged["mute_audio"] = bool((plan or {}).get("mute_audio", DEFAULT_PLAN["mute_audio"]))
    return merged


def plan_timezone(plan: dict, environment: BrowserProfile | None) -> ZoneInfo:
    """计划时区优先；未指定时使用环境固定时区或浏览器实测时区，最后回退 UTC。"""
    candidates = [plan.get("timezone")]
    if environment:
        candidates.extend([(environment.options or {}).get("timezone"), (environment.browser_locale or {}).get("timezone")])
    for candidate in candidates:
        if isinstance(candidate, str) and candidate and candidate != "exit-ip":
            try:
                return ZoneInfo(candidate)
            except (ZoneInfoNotFoundError, ValueError):
                continue
    return ZoneInfo("UTC")


def slot_bounds(plan: dict, zone: ZoneInfo, day: date) -> list[tuple[datetime, datetime]]:
    """把配置的每日时段换算成指定时区下的一天区间。跨零点时延伸到次日。"""
    bounds = []
    for window in plan["windows"]:
        try:
            start = datetime.combine(day, time.fromisoformat(window["start"]), tzinfo=zone)
            end = datetime.combine(day, time.fromisoformat(window["end"]), tzinfo=zone)
        except ValueError:
            continue
        if end <= start:
            end += timedelta(days=1)
        bounds.append((start, end))
    return sorted(bounds)


def next_slot(
    now: datetime, plan: dict, zone: ZoneInfo, *, not_before: datetime | None = None,
    rng: Random | None = None,
) -> datetime:
    """在下一个可用时段内随机取一个开始时间，返回 UTC 时间。"""
    rng = rng or Random()
    earliest = max(now, not_before) if not_before else now
    local = earliest.astimezone(zone)
    for offset in range(0, 8):
        day = (local + timedelta(days=offset)).date()
        for start, end in slot_bounds(plan, zone, day):
            low = max(start, earliest.astimezone(zone) if offset == 0 else start)
            if end <= low:
                continue
            chosen = low + timedelta(seconds=rng.uniform(0, (end - low).total_seconds()))
            return (chosen if chosen > now else now + timedelta(minutes=1)).astimezone(UTC)
    # 配置的时段全部无效时按一小时后再试，避免账号停在无计划状态。
    return now + timedelta(hours=1)


def schedule_next(session: Session, account: Account, now: datetime, *, rng: Random | None = None) -> None:
    """为账号计算下一次随机养号时间。环境或计划无效时清空计划时间。"""
    plan = plan_with_defaults(account.warmup_plan)
    environment = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
    if not environment or environment.deleted_at or environment.kind not in DESKTOP_KINDS:
        account.warmup_next_at = None
        return
    zone = plan_timezone(plan, environment)
    # 只有本账号有过完成记录才需留出间隔；首次启用直接从可用时段随机选择。
    last = account.warmup_completed_at
    not_before = last + timedelta(minutes=plan["gap_minutes"]) if last else None
    account.warmup_next_at = next_slot(now, plan, zone, not_before=not_before, rng=rng)


def active_session(session: Session, account_id: int) -> WarmupSession | None:
    """返回该账号排队中或正在运行的养号会话。"""
    return session.scalar(
        select(WarmupSession)
        .where(WarmupSession.account_id == account_id, WarmupSession.status.in_(ACTIVE_STATUSES))
        .order_by(WarmupSession.id.desc())
        .limit(1)
    )


def expire_sessions(session: Session, now: datetime) -> None:
    """把失联的养号会话标为失败，并让账号重新排程。"""
    expired = session.scalars(
        select(WarmupSession).where(
            WarmupSession.status == "running", WarmupSession.lease_expires_at <= now,
        )
    )
    for row in expired:
        row.status = "failed"
        row.reason_code = "collector_timeout"
        row.reason = REASONS["collector_timeout"]
        row.completed_at = now
        account = session.get(Account, row.account_id)
        if account:
            account.warmup_state = "idle"
            account.warmup_completed_at = now
            if account.warmup_enabled:
                schedule_next(session, account, now)
        audit(session, "scheduler", "warmup_lease_expired", "warmup", row.id)


def queue_session(
    session: Session, account: Account, environment: BrowserProfile, *, trigger: str, now: datetime,
) -> WarmupSession:
    """为账号创建一条待领取的养号会话。"""
    row = WarmupSession(
        account_id=account.id, environment_id=environment.id,
        environment_revision=environment.platform_revision, proxy_id=environment.proxy_id,
        status="queued", trigger=trigger, plan=plan_with_defaults(account.warmup_plan),
        actions=[], watch_seconds=0, liked=False, scheduled_for=account.warmup_next_at or now,
        created_at=now,
    )
    session.add(row)
    session.flush()
    account.warmup_state = "queued"
    audit(session, "admin" if trigger == "manual" else "scheduler", f"warmup_queue_{trigger}", "warmup", row.id)
    return row


def schedule_warmup(session: Session, *, now: datetime | None = None, rng: Random | None = None) -> list[int]:
    """到点的已开启账号加入队列；与正在核验的环境错开。"""
    now = now or now_utc()
    expire_sessions(session, now)
    accounts = session.scalars(
        select(Account)
        .join(BrowserProfile, BrowserProfile.id == Account.browser_profile_id)
        .where(
            Account.deleted_at.is_(None), Account.warmup_enabled.is_(True), Account.last_signed_in_at.is_not(None),
            BrowserProfile.deleted_at.is_(None), BrowserProfile.kind.in_(DESKTOP_KINDS),
        )
    )
    queued: list[int] = []
    for account in accounts:
        if active_session(session, account.id):
            continue
        if account.warmup_next_at is None:
            schedule_next(session, account, now, rng=rng)
            continue
        if account.warmup_next_at > now:
            continue
        environment = session.get(BrowserProfile, account.browser_profile_id)
        if not environment or environment.deleted_at or environment.kind not in DESKTOP_KINDS:
            continue
        # 同一环境正在做地区核验时先让路，十分钟后重新判断。
        if session.scalar(
            select(CheckRun.id).where(
                CheckRun.environment_id == environment.id, CheckRun.status.in_(ACTIVE_STATUSES),
            ).limit(1)
        ):
            account.warmup_next_at = now + timedelta(minutes=10)
            continue
        queued.append(queue_session(session, account, environment, trigger="schedule", now=now).id)
    return queued


def claim_session(session: Session, worker_id: str) -> dict | None:
    """领取最早排队的养号会话，只下发执行计划与本机连接元数据。"""
    now = now_utc()
    expire_sessions(session, now)
    # 同环境核验优先，跳过被占用的环境，不让队首阻塞其他账号。
    busy = select(CheckRun.id).where(
        CheckRun.status.in_(ACTIVE_STATUSES),
        (CheckRun.environment_id == WarmupSession.environment_id) | (CheckRun.account_id == WarmupSession.account_id),
    ).exists()
    running = WarmupSession.__table__.alias("running_warmup")
    occupied = select(running.c.id).where(
        running.c.status == "running",
        (running.c.environment_id == WarmupSession.environment_id) | (running.c.account_id == WarmupSession.account_id),
    ).exists()
    candidates = session.execute(
        select(WarmupSession, Account, BrowserProfile)
        .outerjoin(Account, Account.id == WarmupSession.account_id)
        .outerjoin(BrowserProfile, BrowserProfile.id == WarmupSession.environment_id)
        .where(WarmupSession.status == "queued", ~busy, ~occupied)
        .order_by(WarmupSession.id)
    )
    for row, account, environment in candidates:
        # 不将排队时的任务转交给重新绑定的环境或不同代理。
        if (
            account and not account.deleted_at and account.warmup_enabled and account.last_signed_in_at
            and environment and not environment.deleted_at and environment.kind in DESKTOP_KINDS
            and account.browser_profile_id == row.environment_id
            and environment.platform_revision == row.environment_revision and environment.proxy_id == row.proxy_id
        ):
            break
        row.status = "cancelled"
        row.reason_code = "cancelled"
        row.reason = REASONS["cancelled"]
        row.completed_at = now
        if account:
            account.warmup_state = "idle"
            account.warmup_next_at = None
    else:
        return None
    lease_token = token_urlsafe(32)
    row.status = "running"
    row.worker_id = worker_id
    row.environment_id = environment.id
    row.environment_revision = environment.platform_revision
    row.proxy_id = environment.proxy_id
    row.started_at = now
    row.lease_expires_at = now + WARMUP_LEASE
    row.lease_digest = digest(lease_token)
    account.warmup_state = "running"
    account.warmup_started_at = now
    audit(session, f"collector:{worker_id}", "warmup_claim", "warmup", row.id)
    proxy = session.get(ProxyProfile, environment.proxy_id) if environment.proxy_id else None
    return {
        "id": row.id,
        "kind": "warmup",
        "account_id": account.id,
        "environment_id": environment.id,
        "environment_revision": environment.platform_revision,
        "expected_country": environment.expected_country,
        "email_digest": account.email_digest,
        "browser": {"kind": environment.kind, "profile_id": environment.external_id, "options": environment.options},
        "proxy": (
            {
                "id": proxy.id, "name": proxy.name, "host": proxy.host, "port": proxy.port,
                "protocol": proxy.protocol, "expected_country": proxy.expected_country,
            }
            if proxy else None
        ),
        "plan": plan_with_defaults(row.plan),
        "lease_token": lease_token,
        "lease_expires_at": row.lease_expires_at,
    }


def authorize_lease(session: Session, session_id: int, lease_token: str, *, replay: bool = False) -> WarmupSession:
    """校验养号会话与令牌；只有相同已提交请求允许幂等重试。"""
    row = session.get(WarmupSession, session_id)
    if not row or not row.lease_digest or not compare_digest(row.lease_digest, digest(lease_token)):
        raise HTTPException(404, "没有找到对应的养号租约")
    if replay and row.completed_at and row.reason_code != "collector_timeout":
        return row
    if row.status != "running" or row.lease_expires_at <= now_utc():
        raise HTTPException(409, "养号租约已经过期或结束")
    return row


def heartbeat(
    session: Session,
    session_id: int,
    lease_token: str,
    *,
    actions: list | None = None,
    watch_seconds: int | None = None,
) -> dict:
    """延长当前合法养号租约，并在提供实时动作或观看秒数时更新进度。"""
    row = authorize_lease(session, session_id, lease_token)
    row.lease_expires_at = now_utc() + WARMUP_LEASE
    if actions is not None:
        row.actions = [action_view(item) for item in actions][:40]
    if watch_seconds is not None:
        row.watch_seconds = int(min(max(watch_seconds, 0), 7200))
    return {"id": row.id, "lease_expires_at": row.lease_expires_at}


def action_view(action) -> dict:
    """限制回传的行为条目，避免把页面文本写进云端。"""
    detail = safe_text(getattr(action, "detail", None), 200)
    return {"kind": action.kind, "detail": detail, "seconds": int(action.seconds)}


def finish_session(database: Database, session_id: int, payload: WarmupComplete) -> dict:
    """保存一次养号的实际行为、更新账号统计并重新排程。"""
    with database.write() as session:
        row = authorize_lease(session, session_id, payload.lease_token, replay=True)
        if row.completed_at is not None:
            return {"id": row.id, "status": row.status, "next_at": None}
        now = now_utc()
        account = session.get(Account, row.account_id)
        row.status = payload.status
        row.reason_code = payload.reason_code if payload.reason_code in REASONS else None
        row.reason = REASONS.get(row.reason_code) if row.reason_code else safe_text(payload.reason, 500)
        row.actions = [action_view(item) for item in payload.actions][:40]
        row.watch_seconds = int(payload.watch_seconds)
        row.liked = bool(payload.liked)
        row.completed_at = now
        if account:
            if row.environment_id and payload.browser_locale:
                record_job_locale(session.get(BrowserProfile, row.environment_id), account, row, payload.browser_locale)
            account.warmup_state = "idle"
            account.warmup_completed_at = now
            stats = dict(account.warmup_stats or {})
            if row.status in {"completed", "partial"}:
                stats["sessions"] = int(stats.get("sessions") or 0) + 1
                stats["watch_minutes"] = int(stats.get("watch_minutes") or 0) + row.watch_seconds // 60
                stats["likes"] = int(stats.get("likes") or 0) + (1 if row.liked else 0)
            stats["last_status"] = row.status
            stats["last_at"] = now.isoformat()
            account.warmup_stats = stats
            if account.warmup_enabled:
                schedule_next(session, account, now)
            else:
                account.warmup_next_at = None
        audit(session, f"collector:{row.worker_id}", f"warmup_finish_{row.status}", "warmup", row.id)
        return {"id": row.id, "status": row.status, "next_at": account.warmup_next_at if account else None}


def set_warmup(session: Session, account: Account, payload: WarmupInput, *, now: datetime | None = None) -> Account:
    """开关自动保活并保存随机时段计划。关闭时同时停止排队中与运行中的会话。"""
    now = now or now_utc()
    environment = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
    if payload.plan is not None:
        account.warmup_plan = payload.plan.model_dump()
    if payload.enabled:
        if not environment or environment.deleted_at or environment.kind not in DESKTOP_KINDS:
            raise HTTPException(422, "自动保活养号需要先绑定桌面浏览器环境")
        if not account.last_signed_in_at:
            raise HTTPException(409, "请先完成一次 Google 登录核验再开启自动保活")
        if session.scalar(
            select(CheckRun.id).where(
                CheckRun.account_id == account.id, CheckRun.status.in_(ACTIVE_STATUSES),
            ).limit(1)
        ):
            raise HTTPException(409, "账号还有排队或正在运行的检测任务")
        if not active_session(session, account.id):
            schedule_next(session, account, now)
            account.warmup_state = "idle"
        account.warmup_enabled = True
    else:
        account.warmup_enabled = False
        cancel_active_sessions(
            session, account_id=account.id, reason=REASONS["cancelled"], now=now,
        )
        account.warmup_next_at = None
        account.warmup_state = "idle"
    audit(session, "admin", f"warmup_{'enable' if payload.enabled else 'disable'}", "account", account.id)
    return account


def run_now(session: Session, account: Account, *, now: datetime | None = None) -> dict:
    """手动触发一次养号，用于验证采集端是否按计划执行。"""
    now = now or now_utc()
    environment = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
    if not environment or environment.deleted_at or environment.kind not in DESKTOP_KINDS:
        raise HTTPException(422, "自动保活养号需要先绑定桌面浏览器环境")
    if not account.last_signed_in_at:
        raise HTTPException(409, "请先完成一次 Google 登录核验再发起养号")
    active = active_session(session, account.id)
    if active:
        return {"id": active.id, "status": active.status, "skipped": True}
    row = queue_session(session, account, environment, trigger="manual", now=now)
    return {"id": row.id, "status": row.status, "skipped": False}


def warmup_view(account: Account) -> dict:
    """列表与详情共用的保活状态，关闭时不显示下一次时间。"""
    stats = account.warmup_stats or {}
    return {
        "enabled": bool(account.warmup_enabled),
        "state": account.warmup_state if account.warmup_enabled else "disabled",
        "next_at": account.warmup_next_at if account.warmup_enabled else None,
        "started_at": account.warmup_started_at,
        "last_at": account.warmup_completed_at,
        "last_status": stats.get("last_status"),
        "sessions": int(stats.get("sessions") or 0),
        "watch_minutes": int(stats.get("watch_minutes") or 0),
        "likes": int(stats.get("likes") or 0),
        "plan": plan_with_defaults(account.warmup_plan),
    }


def session_view(row: WarmupSession) -> dict:
    """返回一次养号会话的可读结果。"""
    return {
        "id": row.id,
        "account_id": row.account_id,
        "environment_id": row.environment_id,
        "status": row.status,
        "trigger": row.trigger,
        "worker_id": row.worker_id,
        "watch_seconds": row.watch_seconds,
        "liked": row.liked,
        "actions": row.actions or [],
        "plan": row.plan or {},
        "reason_code": row.reason_code,
        "reason": row.reason,
        "scheduled_for": row.scheduled_for,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "created_at": row.created_at,
    }


def list_sessions(session: Session, account_id: int, limit: int = 10) -> list[dict]:
    """按最新顺序返回指定账号最近的保活养号记录。"""
    rows = session.scalars(
        select(WarmupSession)
        .where(WarmupSession.account_id == account_id)
        .order_by(WarmupSession.id.desc())
        .limit(limit)
    )
    return [session_view(row) for row in rows]


def cancel_active_sessions(
    session: Session,
    *,
    account_id: int | None = None,
    reason: str = "软件关闭时已自动停止本次养号",
    now: datetime | None = None,
) -> int:
    """将运行中或排队中的养号任务标记为已取消，并恢复账号空闲与排程状态。"""
    now = now or now_utc()
    statement = select(WarmupSession).where(WarmupSession.status.in_(ACTIVE_STATUSES))
    if account_id is not None:
        statement = statement.where(WarmupSession.account_id == account_id)
    rows = list(session.scalars(statement))
    for row in rows:
        row.status = "cancelled"
        row.reason_code = "cancelled"
        row.reason = safe_text(reason, 500)
        row.completed_at = now
        account = session.get(Account, row.account_id)
        if account:
            account.warmup_state = "idle"
            if account.warmup_enabled:
                schedule_next(session, account, now)
            else:
                account.warmup_next_at = None
        audit(session, "admin", "warmup_cancelled", "warmup", row.id)
    return len(rows)
