"""首次登录核验的暂存资料及清理规则，与采集队列共用事务。"""

from datetime import datetime, timedelta  # Python 标准库：定义首次绑定和采集时限。

from fastapi import HTTPException  # FastAPI：返回环境和账号冲突。
from sqlalchemy import select  # SQLAlchemy：只读取和当前环境关联的绑定任务。
from sqlalchemy.orm import Session  # SQLAlchemy：暂存和正式登记在调用方事务中执行。

from .database import now_utc  # 项目模块：统一比较有效期。
from .ledger import bind_account, register_account, validate_binding  # 项目模块：复用账号去重、重绑和编号。
from .models import Account, BrowserProfile, CheckRun, PendingAccountBinding  # 项目模块：暂存资料、队列和台账。
from .records import audit, digest, mask_email  # 项目模块：记审计和脱敏邮箱。
from .schemas import DESKTOP_KINDS, PendingAccountInput  # 项目模块：限定可以提供自动登录证据的环境。

BINDING_TRIGGER = "binding"
BINDING_LIFETIME = timedelta(minutes=30)
BINDING_REASONS = {
    "binding_expired": "登录确认已过期，请重新绑定 Google 账号",
    "collector_timeout": "采集端租约过期，已取消本次绑定",
    "cancelled": "本次绑定已取消",
    "login_unverified": "未能确认此环境已登录指定 Google 账号，请重新绑定",
    "account_mismatch": "Google 当前登录账号与填写的邮箱不匹配，请切换到正确账号后重新绑定",
    "binding_conflict": "此 Google 账号或环境已被其他账号使用，请检查后重新绑定",
}


def binding_view(binding: PendingAccountBinding, run: CheckRun) -> dict:
    """仅向管理界面返回掩码和生命周期，避免输出完整邮箱或摘要。"""
    return {
        "email_masked": binding.email_masked,
        "status": run.status,
        "expires_at": min(binding.expires_at, run.lease_expires_at) if run.lease_expires_at else binding.expires_at,
        "run_id": run.id,
    }


def installed_unbound_account(session: Session, email_digest: str) -> Account | None:
    """查找以前登记但已经解绑的账号，以便保留编号、标签和证据历史。"""
    return session.scalar(select(Account).where(
        Account.email_digest == email_digest, Account.browser_profile_id.is_(None), Account.deleted_at.is_(None),
    ).limit(1))


def start_binding(session: Session, environment: BrowserProfile, data: PendingAccountInput) -> dict:
    """登记临时绑定及对应任务，等待用户操作后才允许采集端认领。"""
    if environment.kind not in DESKTOP_KINDS:
        raise HTTPException(409, "手机环境支持人工观察，无法确认 Google 账号登录")
    email_digest = digest(data.email.casefold())
    binding = session.get(PendingAccountBinding, environment.id)
    if binding:
        if (
            binding.email_digest == email_digest and binding.notes == data.notes
            and binding.tags == data.tags and binding.weekly_enabled == data.weekly_enabled
        ):
            return binding_view(binding, session.get(CheckRun, binding.run_id))
        raise HTTPException(409, "此环境已有等待确认的绑定，请先取消")
    existing = installed_unbound_account(session, email_digest)
    validate_binding(
        session, code=None, email_digest=email_digest, browser_id=environment.id, proxy_id=environment.proxy_id,
        exclude_id=existing.id if existing else None,
    )
    run = CheckRun(
        environment_id=environment.id, environment_revision=environment.platform_revision,
        proxy_id=environment.proxy_id, email_digest=email_digest, status="awaiting_login", trigger=BINDING_TRIGGER,
    )
    session.add(run)
    session.flush()
    binding = PendingAccountBinding(
        environment_id=environment.id, run_id=run.id, email_digest=email_digest, email_masked=mask_email(data.email),
        email=data.email, notes=data.notes, tags=data.tags, weekly_enabled=data.weekly_enabled, expires_at=now_utc() + BINDING_LIFETIME,
    )
    session.add(binding)
    audit(session, "admin", "binding_start", "environment", environment.id)
    return binding_view(binding, run)


def queue_binding(session: Session, binding: PendingAccountBinding) -> dict:
    """将已确认登录的首次核验入队，或返回重复提交的同一个任务。"""
    run = session.get(CheckRun, binding.run_id)
    if run.status == "awaiting_login":
        run.status = "queued"
        audit(session, "admin", "binding_queue", "run", run.id)
    return {"queued": [{"id": run.id, "account_id": None, "status": run.status}], "skipped": []}


def discard_binding(
    session: Session, binding: PendingAccountBinding, run: CheckRun, reason_code: str, reason: str,
    *, status: str = "failed", actor: str = "scheduler", keep_receipt: bool = False,
) -> None:
    """清理失败绑定和身份摘要，仅留下安全的状态与审计。"""
    run.status = status
    run.reason_code = reason_code
    run.reason = reason
    run.completed_at = now_utc()
    run.email_digest = ""
    if not keep_receipt:
        run.lease_digest = None
    session.delete(binding)
    audit(session, actor, f"binding_{status}", "run", run.id)


def cancel_binding(session: Session, binding: PendingAccountBinding) -> None:
    """管理员取消后废止采集租约，避免已在路上的结果重新建立记录。"""
    run = session.get(CheckRun, binding.run_id)
    discard_binding(
        session, binding, run, "cancelled", BINDING_REASONS["cancelled"], status="cancelled", actor="admin",
    )


def expire_bindings(session: Session, now: datetime) -> None:
    """定时释放未提交、未认领或采集端已失联的临时绑定。"""
    expired = session.execute(
        select(PendingAccountBinding, CheckRun).join(CheckRun, CheckRun.id == PendingAccountBinding.run_id)
        .where((PendingAccountBinding.expires_at <= now) | (CheckRun.lease_expires_at <= now))
    )
    for binding, run in expired:
        reason = "binding_expired" if binding.expires_at <= now else "collector_timeout"
        discard_binding(session, binding, run, reason, BINDING_REASONS[reason])
    session.flush()


def inspect_binding(session: Session, environment: BrowserProfile) -> tuple[dict | None, dict | None]:
    """返回本平台绑定或最近一次失败，在清理事务执行前也隐藏已过期的资料。"""
    binding = session.get(PendingAccountBinding, environment.id)
    if binding:
        run = session.get(CheckRun, binding.run_id)
        now = now_utc()
        if binding.expires_at <= now:
            return None, {"reason_code": "binding_expired", "reason": BINDING_REASONS["binding_expired"]}
        if run.lease_expires_at and run.lease_expires_at <= now:
            return None, {"reason_code": "collector_timeout", "reason": BINDING_REASONS["collector_timeout"]}
        return binding_view(binding, run), None
    last = session.scalar(select(CheckRun).where(
        CheckRun.environment_id == environment.id, CheckRun.environment_revision == environment.platform_revision,
        CheckRun.trigger == BINDING_TRIGGER,
    ).order_by(CheckRun.id.desc()).limit(1))
    if last and last.account_id is None and last.completed_at and last.status != "cancelled":
        return None, {"reason_code": last.reason_code, "reason": last.reason}
    return None, None


def promote_binding(session: Session, binding: PendingAccountBinding, run: CheckRun) -> Account:
    """核验身份后分配正式编号，并把同一次证据任务关联至新账号。"""
    environment = session.get(BrowserProfile, binding.environment_id)
    account = installed_unbound_account(session, binding.email_digest)
    if account:
        bind_account(session, account, environment, pending_environment_id=environment.id)
        if binding.email:
            account.email = binding.email
    else:
        validate_binding(
            session, code=None, email_digest=binding.email_digest, browser_id=environment.id,
            proxy_id=environment.proxy_id, pending_environment_id=environment.id,
        )
        account = register_account(session, Account(
            code="", name="", email_digest=binding.email_digest, email_masked=binding.email_masked,
            email=binding.email, account_type="unknown", notes=binding.notes, tags=binding.tags, browser_profile_id=environment.id,
            proxy_id=environment.proxy_id, weekly_enabled=binding.weekly_enabled,
        ), environment)
    run.account_id = account.id
    session.delete(binding)
    return account
