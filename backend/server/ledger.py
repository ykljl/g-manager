"""账号和代理台账的增删改查。通过事务保证账号与浏览器环境一一绑定。"""

from datetime import timezone  # Python 标准库：统一代理试连时间序列化为 UTC。
from fastapi import HTTPException  # FastAPI：以明确的 HTTP 状态报告冲突与缺失记录。
from sqlalchemy import func, or_, select  # SQLAlchemy：以参数化表达式查询台账和暂存身份。
from sqlalchemy.orm import Session  # SQLAlchemy：台账修改与审计共用一次事务。

from .database import now_utc  # 项目模块：软删除时间统一使用 UTC。
from .platforms import ensure_available_selector, save_platform_revision  # 项目模块：保留每代配置标识。
from .models import Account, BrowserProfile, CheckRun, PendingAccountBinding, ProxyProfile  # 项目模块：台账、暂存和任务关系。
from .records import audit, digest, mask_email  # 项目模块：写审计日志及对邮箱去标识。
from .reporting import ACTIVE_STATUSES, latest_completed, live_products_and_indicators, merged_run_view, run_query
from .schemas import AccountInput, AccountPatch, DESKTOP_KINDS, EnvironmentAccountInput, ProxyInput  # 项目模块：校验台账字段。
from .warmup import warmup_view  # 项目模块：账号列表中的自动保活养号状态。


def get_account(session: Session, account_id: int) -> Account:
    """取出当前有效的账号，已删除账号对普通接口不可见。"""
    account = session.get(Account, account_id)
    if not account or account.deleted_at:
        raise HTTPException(404, "账号不存在")
    return account


def get_proxy(session: Session, proxy_id: int) -> ProxyProfile:
    """取出当前有效的代理台账条目。"""
    proxy = session.get(ProxyProfile, proxy_id)
    if not proxy or proxy.deleted_at:
        raise HTTPException(404, "代理不存在")
    return proxy


def assert_not_active(session: Session, account_id: int) -> None:
    """检测期间拒绝改绑和删除，防止结果进入不同账号。"""
    active = session.scalar(
        select(CheckRun.id).where(CheckRun.account_id == account_id, CheckRun.status.in_(ACTIVE_STATUSES)).limit(1)
    )
    if active:
        raise HTTPException(409, "账号还有排队或正在运行的检测任务")


def proxy_view(proxy: ProxyProfile | None) -> dict | None:
    """代理信息可见，认证凭据从未进入数据库或 API。"""
    if not proxy:
        return None
    from .runner_registry import has_proxy_credential
    result = proxy.last_result or {}
    return {
        "id": proxy.id,
        "name": proxy.name,
        "expected_country": proxy.expected_country,
        "host": proxy.host,
        "port": proxy.port,
        "protocol": proxy.protocol,
        "provider": proxy.provider,
        "expires_on": proxy.expires_on,
        "has_server_credential": has_proxy_credential(proxy),
        "last_result": proxy.last_result,
        "last_checked_at": result.get("checked_at"),
        "status": (
            "unavailable" if any(result.get(field) is False for field in ("dns_ok", "tcp_ok", "http_ok"))
            else "available" if result.get("http_ok") and result.get("exit_country")
            else "unknown"
        ),
    }


def get_environment(session: Session, environment_id: int) -> BrowserProfile:
    """读取有效端点环境，归档环境不再用于 Google 检测。"""
    environment = session.get(BrowserProfile, environment_id)
    if not environment or environment.deleted_at:
        raise HTTPException(404, "环境不存在或已归档")
    return environment


def attached_account(session: Session, environment_id: int) -> Account | None:
    """返回唯一绑定环境的有效账号；尚未绑定时返回空。"""
    return session.scalar(
        select(Account).where(Account.browser_profile_id == environment_id, Account.deleted_at.is_(None)).limit(1)
    )


def browser_for(session: Session, kind: str, external_id: str) -> BrowserProfile:
    """复用配置文件元数据。该记录与实际本机目录相互独立。"""
    browser = session.scalar(
        select(BrowserProfile).where(BrowserProfile.kind == kind, BrowserProfile.external_id == external_id)
    )
    if not browser:
        # 兼容导入也必须遵守历史标识占用规则，不能重建已替换的本机配置。
        ensure_available_selector(session, kind, external_id)
        browser = BrowserProfile(kind=kind, external_id=external_id, name=external_id[:120], options={})
        session.add(browser)
        session.flush()
        save_platform_revision(session, browser)
    elif browser.deleted_at:
        raise HTTPException(409, "此环境已归档，请使用其他环境标识")
    return browser


def validate_binding(
    session: Session, *, code: str | None, email_digest: str, browser_id: int | None, proxy_id: int | None,
    exclude_id: int | None = None, pending_environment_id: int | None = None,
) -> None:
    """检查账号、环境和未过期的首次登录核验，防止并发重复绑定。"""
    base = select(Account.id).where(Account.deleted_at.is_(None))
    if exclude_id:
        base = base.where(Account.id != exclude_id)
    for column, value, label in (
        (func.lower(Account.code), code.lower() if code else None, "账号编号"),
        (Account.email_digest, email_digest, "Google 邮箱"),
        (Account.browser_profile_id, browser_id, "浏览器配置"),
    ):
        if value is not None and session.scalar(base.where(column == value).limit(1)):
            raise HTTPException(409, f"{label}已被其他账号使用")
    pending = select(PendingAccountBinding.environment_id).where(
        PendingAccountBinding.expires_at > now_utc(),
        or_(PendingAccountBinding.email_digest == email_digest, PendingAccountBinding.environment_id == browser_id),
    )
    if pending_environment_id is not None:
        pending = pending.where(PendingAccountBinding.environment_id != pending_environment_id)
    if session.scalar(pending.limit(1)) is not None:
        raise HTTPException(409, "此 Google 账号或环境已有等待确认的绑定")
    if proxy_id:
        get_proxy(session, proxy_id)


def create_account(
    session: Session, data: AccountInput | EnvironmentAccountInput, browser: BrowserProfile | None = None,
) -> Account:
    """新增并绑定账号。完整邮箱供管理员查看，身份核验仍使用摘要。"""
    if browser is None:
        if not isinstance(data, AccountInput):
            raise ValueError("环境账号需要指定浏览器环境")
        browser = browser_for(session, data.browser_kind, data.browser_profile_id)
    proxy_id = data.proxy_id if isinstance(data, AccountInput) and "proxy_id" in data.model_fields_set else browser.proxy_id
    email_digest = digest(data.email.casefold())
    validate_binding(
        session, code=data.code, email_digest=email_digest, browser_id=browser.id, proxy_id=proxy_id,
    )
    if data.weekly_enabled and browser.kind not in DESKTOP_KINDS:
        raise HTTPException(422, "手机环境只支持人工观察")
    browser.proxy_id = proxy_id
    browser.updated_at = now_utc()
    account = Account(
        code=data.code or "", name=data.name or "", email_digest=email_digest, email_masked=mask_email(data.email),
        email=data.email, account_type=data.account_type, group_name=data.group_name, notes=data.notes, tags=data.tags,
        browser_profile_id=browser.id, proxy_id=proxy_id, weekly_enabled=data.weekly_enabled,
    )
    return register_account(session, account, browser)


def register_account(session: Session, account: Account, browser: BrowserProfile) -> Account:
    """保存已经检查过冲突的资料，并统一分配正式账号编号和审计。"""
    browser.browser_locale = None
    session.add(account)
    session.flush()
    if not account.code:
        # 事务写锁保证历史编号检测与更新连续执行。对碰巧同名的旧导入编号保留原值。
        prefix = f"GM-AUTO-{account.id:06d}"
        candidate = prefix
        suffix = 2
        while session.scalar(
            select(Account.id).where(Account.deleted_at.is_(None), func.lower(Account.code) == candidate.lower()).limit(1)
        ):
            candidate = f"{prefix}-{suffix}"
            suffix += 1
        account.code = candidate
    if not account.name:
        account.name = f"账号 {account.id}"
    audit(session, "admin", "account_create", "account", account.id)
    audit(session, "admin", "environment_attach", "environment", browser.id)
    return account


def bind_account(
    session: Session, account: Account, environment: BrowserProfile | None, *, pending_environment_id: int | None = None,
) -> None:
    """调整账号绑定及代理镜像，保留旧环境和旧核验记录。"""
    assert_not_active(session, account.id)
    previous = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
    target_id = environment.id if environment else None
    if account.browser_profile_id == target_id:
        return
    validate_binding(
        session, code=account.code, email_digest=account.email_digest, browser_id=target_id,
        proxy_id=environment.proxy_id if environment else None, exclude_id=account.id,
        pending_environment_id=pending_environment_id,
    )
    if previous:
        previous.updated_at = now_utc()
        previous.browser_locale = None
        audit(session, "admin", "environment_detach", "environment", previous.id)
    account.browser_profile_id = target_id
    account.proxy_id = environment.proxy_id if environment else None
    account.last_checked_at = None
    account.last_signed_in_at = None
    if environment:
        environment.browser_locale = None
        if pending_environment_id is None:
            environment.updated_at = now_utc()
        audit(session, "admin", "environment_attach", "environment", environment.id)
    if not environment or environment.kind not in DESKTOP_KINDS:
        account.weekly_enabled = False
        # 手机环境或解绑后不能自动打开浏览器，同时停止自动保活养号。
        account.warmup_enabled = False
        account.warmup_next_at = None
        account.warmup_state = "idle"


def update_account(session: Session, account: Account, data: AccountPatch) -> None:
    """应用旧版表单或选择环境的绑定表单，始终以环境代理为准。"""
    assert_not_active(session, account.id)
    values = data.model_dump(exclude_unset=True)
    for field in values.keys() - {"proxy_id", "environment_id"}:
        if values[field] is None:
            raise HTTPException(422, f"字段 {field} 不接受空值")
    old_browser = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
    browser = old_browser
    requested_fields = values.keys() & {"browser_kind", "browser_profile_id"}
    if "environment_id" in values:
        if requested_fields:
            raise HTTPException(422, "请只使用一种环境绑定方式")
        browser = get_environment(session, values["environment_id"]) if values["environment_id"] else None
    elif requested_fields:
        if old_browser is None and len(requested_fields) != 2:
            raise HTTPException(422, "未绑定账号需要同时填写浏览器类型和配置标识")
        browser = browser_for(
            session, values["browser_kind"] if "browser_kind" in values else old_browser.kind,
            values["browser_profile_id"] if "browser_profile_id" in values else old_browser.external_id,
        )

    email = values.get("email")
    email_digest = digest(email.casefold()) if email else account.email_digest
    if email and account.email is None and email_digest != account.email_digest:
        # 旧数据只有摘要，补全展示地址需要和已经核验的账号保持一致。
        raise HTTPException(409, "补全邮箱须与原绑定账号一致")
    proxy_id = values.get("proxy_id", browser.proxy_id if browser else None)
    if proxy_id and not browser:
        raise HTTPException(422, "代理应绑定到设备环境")
    validate_binding(
        session, code=values.get("code", account.code), email_digest=email_digest,
        browser_id=browser.id if browser else None, proxy_id=proxy_id, exclude_id=account.id,
    )
    bind_account(session, account, browser)
    if values.get("weekly_enabled") and (not browser or browser.kind not in DESKTOP_KINDS):
        raise HTTPException(422, "每周核验只适用于已绑定桌面环境的账号")
    if browser and "proxy_id" in values and proxy_id != browser.proxy_id:
        browser.proxy_id = proxy_id
        browser.updated_at = now_utc()
        browser.browser_locale = None
    account.proxy_id = proxy_id
    if email:
        if email_digest != account.email_digest:
            account.last_checked_at = None
            account.last_signed_in_at = None
            # 身份变化后旧登录状态不再有效，保活养号必须重新核验后再开启。
            account.warmup_enabled = False
            account.warmup_next_at = None
            account.warmup_state = "idle"
            if browser:
                browser.updated_at = now_utc()
                browser.browser_locale = None
        account.email_digest = email_digest
        account.email_masked = mask_email(email)
        account.email = email
    for field in ("code", "name", "account_type", "group_name", "notes", "tags", "weekly_enabled"):
        if field in values:
            setattr(account, field, values[field])
    audit(session, "admin", "account_update", "account", account.id)


def account_view(session: Session, account: Account) -> dict:
    """把数据库中的账号、环境、最新结果及当前产品支持状态连接成网页数据。"""
    browser = session.get(BrowserProfile, account.browser_profile_id) if account.browser_profile_id else None
    proxy = session.get(ProxyProfile, browser.proxy_id) if browser and browser.proxy_id else None
    latest = latest_completed(session, account, environment=browser, include_legacy=True) if browser else None
    active = session.scalar(
        run_query(account).where(CheckRun.status.in_(ACTIVE_STATUSES)).order_by(CheckRun.id.desc()).limit(1)
    )
    products, indicators = live_products_and_indicators(
        session, account, latest, environment=browser, include_legacy=True,
    )
    return {
        "id": account.id,
        "sequence": account.id,
        "code": account.code,
        "name": account.name,
        "email_masked": account.email_masked,
        "email": account.email,
        "account_type": account.account_type,
        "group_name": account.group_name,
        "notes": account.notes,
        "tags": account.tags,
        "environment_id": browser.id if browser else None,
        "environment_name": browser.name if browser else None,
        "browser_kind": browser.kind if browser else None,
        "browser_profile_id": browser.external_id if browser else None,
        "browser_options": browser.options if browser else {},
        "proxy_id": browser.proxy_id if browser else None,
        "proxy": proxy_view(proxy),
        "weekly_enabled": account.weekly_enabled,
        "warmup": warmup_view(account),
        "last_checked_at": account.last_checked_at,
        "last_signed_in_at": account.last_signed_in_at,
        "status": active.status if active else latest.status if latest else "unchecked",
        "latest": merged_run_view(session, account, browser, latest, include_legacy=True),
        "active_run": {"id": active.id, "status": active.status, "trigger": active.trigger, "scope": active.scope} if active else None,
        "products": products,
        "indicators": indicators,
    }


def accounts_query(search: str = "", group: str = "", account_type: str = ""):
    """构造有效账号列表查询，按需要筛选分组、账号类型或可见文本。"""
    query = select(Account).where(Account.deleted_at.is_(None)).order_by(Account.id)
    if group:
        query = query.where(Account.group_name == group)
    if account_type:
        query = query.where(Account.account_type == account_type)
    if search:
        searchable = (
            Account.code.icontains(search, autoescape=True)
            | Account.name.icontains(search, autoescape=True)
            | Account.email_masked.icontains(search, autoescape=True)
            | Account.email.icontains(search, autoescape=True)
        )
        if "@" in search:
            searchable |= Account.email_digest == digest(search.casefold())
        query = query.where(searchable)
    return query


def save_proxy(session: Session, data: ProxyInput, proxy: ProxyProfile | None = None) -> ProxyProfile:
    """按输入创建或更新代理，保存最近一次探测直到连接参数被改动。"""
    names = select(ProxyProfile.id).where(ProxyProfile.name == data.name)
    if proxy:
        names = names.where(ProxyProfile.id != proxy.id)
    if session.scalar(names.limit(1)):
        raise HTTPException(409, "代理名称已存在")
    values = data.model_dump(exclude={"connection_probe"})
    if not proxy:
        proxy = ProxyProfile(**values)
        session.add(proxy)
        session.flush()
        action = "proxy_create"
    else:
        # 修改连接地址会让旧出口结果失效。历史结果仍由任务表独立保存。
        if any(getattr(proxy, key) != getattr(data, key) for key in ("host", "port", "protocol", "expected_country")):
            if session.scalar(
                select(CheckRun.id).where(CheckRun.proxy_id == proxy.id, CheckRun.status.in_(ACTIVE_STATUSES)).limit(1)
            ):
                raise HTTPException(409, "代理仍有排队或正在运行的核验任务")
            proxy.last_result = None
            # 更新所有当前引用此代理的环境，以便前端识别过去一次真实浏览器路线结果已过期。
            changed_at = now_utc()
            environments = session.scalars(select(BrowserProfile).where(
                BrowserProfile.proxy_id == proxy.id, BrowserProfile.deleted_at.is_(None),
            ))
            for environment in environments:
                environment.updated_at = changed_at
                environment.browser_locale = None
        for key, value in values.items():
            setattr(proxy, key, value)
        action = "proxy_update"
    if data.connection_probe:
        endpoint = data.connection_probe.endpoint
        if not endpoint or (endpoint.host, endpoint.port, endpoint.protocol) != (proxy.host, proxy.port, proxy.protocol):
            raise HTTPException(409, "代理端点已变更，请重新测试连接")
        checked_iso = data.connection_probe.checked_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        proxy.last_result = {
            "checked_at": checked_iso,
            "dns_ok": True,
            "tcp_ok": True,
            "http_ok": True,
            "exit_ip": data.connection_probe.exit_ip,
            "exit_country": data.connection_probe.exit_country,
            "reason": None,
            "expected_country": proxy.expected_country,
            "source_url": "https://www.cloudflare.com/cdn-cgi/trace",
        }
    audit(session, "admin", action, "proxy", proxy.id)
    return proxy


def delete_account(session: Session, account: Account) -> None:
    """软删除账号台账并保留历史，没有删除浏览器配置的操作。"""
    assert_not_active(session, account.id)
    account.deleted_at = now_utc()
    if account.browser_profile_id:
        environment = session.get(BrowserProfile, account.browser_profile_id)
        environment.updated_at = now_utc()
        environment.browser_locale = None
    audit(session, "admin", "account_delete", "account", account.id)


def delete_proxy(session: Session, proxy: ProxyProfile) -> None:
    """仅当代理未绑定有效账号时归档代理，以保留已结束任务。"""
    if session.scalar(select(BrowserProfile.id).where(
        BrowserProfile.proxy_id == proxy.id, BrowserProfile.deleted_at.is_(None)
    ).limit(1)):
        raise HTTPException(409, "代理仍绑定到有效设备环境")
    proxy.deleted_at = now_utc()
    audit(session, "admin", "proxy_delete", "proxy", proxy.id)
