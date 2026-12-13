"""核验任务队列、租约、证据提交与变化通知。"""

from datetime import timedelta  # Python 标准库：设置租约与每周核验的时间间隔。
from hmac import compare_digest  # Python 标准库：常数时间比较任务令牌摘要。
from pathlib import Path  # Python 标准库：保存当前事务正在写入的图片路径。
from secrets import token_urlsafe  # Python 标准库：生成短期且不可猜测的租约。
from sqlalchemy import func, select  # SQLAlchemy：查询账号任务与日期。
from sqlalchemy.orm import Session  # SQLAlchemy：任务入队、结果和通知共享同一个事务。

from fastapi import HTTPException  # FastAPI：按协议报告无效租约、资源不存在或状态冲突。

from .browser_locale import record_job_locale
from .catalog_store import account_products  # 项目模块：独立计算各产品的官方名单状态。
from .database import Database, now_utc  # 项目模块：提交时序和事务。
from .evidence import EvidenceStore  # 项目模块：受保护的证据图片。
from .ledger import get_account, get_environment  # 项目模块：提取绑定的账号与代理。
from .models import Account, BrowserProfile, CheckRun, Notification, PendingAccountBinding, ProxyProfile, SearchResult, TermsResult
from .models import WarmupSession
from .pending_bindings import BINDING_REASONS, cancel_binding, discard_binding, expire_bindings, promote_binding
from .records import audit, digest, notice, notification_view, safe_text  # 项目模块：摘要、文本脱敏和通知。
from .regions import country_code, country_name_zh, search_location_region  # 项目模块：根据原文规范化地区。
from .reporting import (
    ACTIVE_STATUSES, SOURCE_LABELS, build_indicators, latest_completed, missing_google_fields, missing_google_reason,
    missing_scope_fields, newest_network_run, newest_section,
)  # 项目模块：历史与信号判断。
from .schemas import CompleteRequest, DESKTOP_KINDS, BrowserNetworkInput  # 项目模块：已校验的采集端提交内容。

LEASE_DURATION = timedelta(minutes=15)
WEEKLY_INTERVAL = timedelta(days=7)
REASONS = {
    "invalid_login": "Google 登录状态不可用或未能核验当前登录账号",
    "login_unverified": "Google 登录状态不可用或未能核验当前登录账号",
    "account_mismatch": "Google 当前登录账号与台账不匹配，已停止核验",
    "security_challenge": "Google 状态提示需要人工验证，已暂停核验",
    "consent_required": "Google 页面正在等待手动确认隐私选项，已暂停核验",
    "internal_error": "采集端返回运行错误，请查看 Windows 采集端日志",
    "browser_unavailable": "采集端未能打开绑定的浏览器环境",
    "browser_sign_in_unsupported": "Google 暂不允许在此浏览器登录，请改用受支持的浏览器后重试",
    "data_missing": "部分核验数据或证据缺失",
    "network_error": "采集端访问指定 Google 页面失败",
    "proxy_unavailable": "采集端未通过代理网络探测",
    "proxy_binding_mismatch": "本机和台账的代理绑定不一致，已暂停打开 Google",
    "browser_network_unverified": "未能验证浏览器实际出口",
    "proxy_credentials_missing": "Windows 凭据库未提供绑定代理的认证资料",
    "collector_timeout": "采集端租约过期，等待人工确认后重新发起",
    "cancelled": "管理员取消排队中的核验",
    "collector_error": "采集端返回核验错误",
}


def queue_runs(session: Session, accounts: list[Account], trigger: str = "manual", scope: str = "all") -> dict:
    """为有效账号追加任务。重复点击或调度不重复入队；scope 决定是否只重测单项。"""
    queued, skipped = [], []
    for account in accounts:
        if not account.browser_profile_id:
            raise HTTPException(409, "账号尚未绑定桌面浏览器环境")
        environment = get_environment(session, account.browser_profile_id)
        if environment.kind not in DESKTOP_KINDS:
            raise HTTPException(409, "手机环境只支持人工观察")
        existing = session.scalar(
            select(CheckRun.id).where(CheckRun.account_id == account.id, CheckRun.status.in_(ACTIVE_STATUSES)).limit(1)
        )
        if existing:
            skipped.append(account.id)
            continue
        run = CheckRun(
            account_id=account.id, environment_id=environment.id, email_digest=account.email_digest,
            environment_revision=environment.platform_revision, proxy_id=environment.proxy_id,
            status="queued", trigger=trigger, scope=scope,
        )
        session.add(run)
        session.flush()
        suffix = f"_{scope}" if scope != "all" else ""
        audit(session, "admin" if trigger == "manual" else "scheduler", f"check_queue_{trigger}{suffix}", "run", run.id)
        queued.append({"id": run.id, "account_id": run.account_id, "status": run.status})
    return {"queued": queued, "skipped": skipped}


def expire_leases(session: Session) -> None:
    """把失联任务标为失败。重复搜索由用户决定，过期任务不会自动重跑。"""
    now = now_utc()
    expire_bindings(session, now)
    from .models import EnvironmentNetworkCheck
    for net_check in session.scalars(select(EnvironmentNetworkCheck).where(
        EnvironmentNetworkCheck.status == "running",
        EnvironmentNetworkCheck.lease_expires_at <= now,
    )):
        net_check.status = "failed"
        net_check.completed_at = now
        net_check.reason = "服务器出口检测租约超时。"
    expired = session.scalars(
        select(CheckRun).where(CheckRun.status == "running", CheckRun.lease_expires_at <= now)
    )
    for run in expired:
        run.status = "failed"
        run.reason_code = "collector_timeout"
        run.reason = REASONS["collector_timeout"]
        run.completed_at = now
        account = session.get(Account, run.account_id)
        account.last_checked_at = now
        run.products = account_products(session, account.account_type, None)
        run.indicators = build_indicators(None, None, None, run.products, run.reason)
        notice(
            session, dedupe_key=f"run:{run.id}:timeout", account_id=run.account_id, run_id=run.id,
            level="orange", kind="data_missing", message=run.reason,
        )
        audit(session, "scheduler", "check_lease_expired", "run", run.id)


def schedule_weekly(session: Session) -> None:
    """将已开启周检且距最近入队满七天的账号加入队列。"""
    expire_leases(session)
    deadline = now_utc() - WEEKLY_INTERVAL
    accounts = session.scalars(
        select(Account).join(BrowserProfile, BrowserProfile.id == Account.browser_profile_id)
        .where(
            Account.deleted_at.is_(None), Account.weekly_enabled.is_(True),
            BrowserProfile.deleted_at.is_(None), BrowserProfile.kind.in_(DESKTOP_KINDS),
        )
    )
    due = []
    for account in accounts:
        last = session.scalar(
            select(func.max(CheckRun.created_at)).where(
                CheckRun.account_id == account.id, CheckRun.email_digest == account.email_digest
            )
        )
        baseline = last or account.created_at
        if baseline <= deadline:
            due.append(account)
    queue_runs(session, due, "weekly")


def collector_proxy(proxy: ProxyProfile | None) -> dict | None:
    """仅给采集端发送验证现有代理绑定需要的元数据。"""
    if not proxy:
        return None
    return {
        "id": proxy.id, "name": proxy.name, "host": proxy.host, "port": proxy.port,
        "protocol": proxy.protocol, "expected_country": proxy.expected_country,
    }


def environment_preflight(session: Session, kind: str, profile_id: str) -> dict | None:
    """查询某个桌面环境的云端绑定，不返回账号、出口结果或凭据。"""
    if kind not in DESKTOP_KINDS or not profile_id or len(profile_id) > 160:
        return None
    browser = session.scalar(
        select(BrowserProfile).where(
            BrowserProfile.deleted_at.is_(None), BrowserProfile.kind == kind, BrowserProfile.external_id == profile_id,
        ).limit(1)
    )
    if not browser:
        return None
    return {
        "id": browser.id, "kind": browser.kind, "external_id": browser.external_id, "options": browser.options,
        "expected_country": browser.expected_country,
        "proxy": collector_proxy(session.get(ProxyProfile, browser.proxy_id)) if browser.proxy_id else None,
    }


def claim_run(session: Session, worker_id: str, *, environment_ids: set[int] | None = None) -> dict | None:
    """认领最早排队的任务，向采集端发送一次性租约与最小必要信息。"""
    expire_leases(session)
    # 已在执行保活的环境须等待；尚未领取的保活会让路给核验，避免双向等待。
    busy = select(WarmupSession.id).where(
        WarmupSession.status == "running",
        WarmupSession.lease_expires_at.is_(None) | (WarmupSession.lease_expires_at > now_utc()),
        (WarmupSession.environment_id == CheckRun.environment_id) | (WarmupSession.account_id == CheckRun.account_id),
    ).exists()
    query = select(CheckRun).where(CheckRun.status == "queued", ~busy)
    if environment_ids is not None:
        if not environment_ids:
            return None
        query = query.where(CheckRun.environment_id.in_(environment_ids))
    run = session.scalar(query.order_by(CheckRun.id).limit(1))
    if not run:
        return None
    account = get_account(session, run.account_id) if run.account_id is not None else None
    binding = session.get(PendingAccountBinding, run.environment_id) if account is None else None
    browser = get_environment(session, run.environment_id or account.browser_profile_id)
    run.environment_id = browser.id
    run.environment_revision = browser.platform_revision
    proxy = session.get(ProxyProfile, run.proxy_id) if run.proxy_id else None
    lease_token = token_urlsafe(32)
    run.status = "running"
    run.worker_id = worker_id
    run.started_at = now_utc()
    run.lease_expires_at = run.started_at + LEASE_DURATION
    if binding:
        run.lease_expires_at = min(run.lease_expires_at, binding.expires_at)
    run.lease_digest = digest(lease_token)
    audit(session, f"collector:{worker_id}", "check_claim", "run", run.id)
    return {
        "id": run.id,
        "account_id": run.account_id,
        "account_type": account.account_type if account else "unknown",
        "environment_id": browser.id,
        "environment_revision": run.environment_revision,
        "expected_country": browser.expected_country,
        "email_digest": run.email_digest,
        "browser": {"kind": browser.kind, "profile_id": browser.external_id, "options": browser.options},
        "proxy": collector_proxy(proxy),
        "scope": run.scope,
        "lease_token": lease_token,
        "lease_expires_at": run.lease_expires_at,
    }


def authorize_lease(session: Session, run_id: int, lease_token: str, *, replay: bool = False) -> CheckRun:
    """校验令牌与任务绑定关系。只有相同的已提交请求允许幂等重试。"""
    run = session.get(CheckRun, run_id)
    if not run or not run.lease_digest or not compare_digest(run.lease_digest, digest(lease_token)):
        raise HTTPException(404, "没有找到对应的采集租约")
    if replay and run.completed_at and run.reason_code != "collector_timeout":
        return run
    if run.status != "running" or run.lease_expires_at <= now_utc():
        raise HTTPException(409, "采集租约已经过期或结束")
    return run


def heartbeat(session: Session, run_id: int, lease_token: str) -> dict:
    """延长当前合法租约，返回新的有效期。"""
    run = authorize_lease(session, run_id, lease_token)
    run.lease_expires_at = now_utc() + LEASE_DURATION
    if run.account_id is None:
        binding = session.get(PendingAccountBinding, run.environment_id)
        run.lease_expires_at = min(run.lease_expires_at, binding.expires_at)
    return {"id": run.id, "lease_expires_at": run.lease_expires_at}


def cancel_run(session: Session, run_id: int) -> dict:
    """取消还未认领的任务，避免影响正在执行的只读浏览器浏览。"""
    run = session.get(CheckRun, run_id)
    if not run:
        raise HTTPException(404, "检测任务不存在")
    if run.account_id is None and run.status in ACTIVE_STATUSES:
        binding = session.get(PendingAccountBinding, run.environment_id)
        cancel_binding(session, binding)
        return {"id": run.id, "status": run.status}
    if run.status != "queued":
        raise HTTPException(409, "只可取消排队中的检测")
    run.status = "cancelled"
    run.reason_code = "cancelled"
    run.reason = REASONS["cancelled"]
    # 取消前从未采集，故不写 completed_at，也不替换最近一次真实结果。
    audit(session, "admin", "check_cancel", "run", run.id)
    return {"id": run.id, "status": run.status}


def store_signals(
    session: Session, run: CheckRun, payload: CompleteRequest, evidence: EvidenceStore, pending_files: list[Path],
) -> tuple[SearchResult | None, TermsResult | None, dict | None]:
    """保留检测原文，用服务器统一解析地区。缺失或未验证时保守返回空。"""
    search = terms = proxy = None
    incoming_terms = payload.terms
    stopped_before_google = payload.reason_code in {
        "account_mismatch", "proxy_binding_mismatch", "proxy_credentials_missing",
    } or (payload.reason_code == "browser_network_unverified" and (run.proxy_id or payload.status == "blocked"))
    if stopped_before_google and (
        payload.search or (
            incoming_terms and (
                incoming_terms.signed_in_verified or incoming_terms.screenshot_base64
                or incoming_terms.terms_country_original or incoming_terms.terms_country_code
                or incoming_terms.terms_effective_date
            )
        )
    ):
        raise HTTPException(422, "账号身份或浏览器网络未获核验时不得提交 Google 页面结果")
    if payload.reason_code == "security_challenge" and (
        payload.search or (incoming_terms and not incoming_terms.signed_in_verified and incoming_terms.screenshot_base64)
    ):
        raise HTTPException(422, "安全验证页面不能作为地区证据")

    if payload.search:
        incoming = payload.search
        location = safe_text(incoming.estimated_location, 240)
        country, region = search_location_region(location)
        original = safe_text(incoming.source_label_original, 240)
        translation = SOURCE_LABELS.get(original.casefold(), "未知定位依据") if original else None
        image_id = evidence.save(session, run.id, "search", incoming.screenshot_base64, pending_files)
        search = SearchResult(
            run_id=run.id, estimated_location=location, estimated_country=country, estimated_region=region,
            source_label_original=original, source_label_chinese=translation, checked_at=incoming.checked_at,
            evidence_url=incoming.evidence_url, evidence_id=image_id,
        )
        session.add(search)

    if payload.terms:
        incoming = payload.terms
        original = safe_text(incoming.terms_country_original, 160)
        code = country_code(original) if incoming.signed_in_verified else None
        image_id = evidence.save(session, run.id, "terms", incoming.screenshot_base64, pending_files)
        terms = TermsResult(
            run_id=run.id, terms_country_original=original, terms_country_code=code,
            terms_country_chinese=country_name_zh(code), terms_effective_date=incoming.terms_effective_date,
            signed_in_verified=incoming.signed_in_verified, terms_url=incoming.terms_url,
            checked_at=incoming.checked_at, evidence_id=image_id,
        )
        session.add(terms)

    if payload.proxy:
        if not run.proxy_id:
            raise HTTPException(422, "该次检测未绑定代理")
        profile = session.get(ProxyProfile, run.proxy_id)
        proxy = payload.proxy.model_dump(mode="json")
        proxy["reason"] = safe_text(proxy["reason"], 500)
        proxy["exit_country"] = country_code(proxy["exit_country"])
        proxy["expected_country"] = profile.expected_country
        proxy["source_url"] = "https://www.cloudflare.com/cdn-cgi/trace"
        profile.last_result = proxy

    return search, terms, proxy


def browser_network_result(
    session: Session, run: CheckRun, received: BrowserNetworkInput | None, proxy_result: dict | None,
) -> dict | None:
    """保留实际浏览器出口。独立代理 IP 比对须明确两边都有测量值。"""
    if not received:
        return None
    environment = session.get(BrowserProfile, run.environment_id) if run.environment_id else None
    result = received.model_dump(mode="json")
    result["reason"] = safe_text(result["reason"], 500)
    result["exit_country"] = country_code(received.exit_country) if received.http_ok else None
    result["exit_ip"] = received.exit_ip if received.http_ok else None
    result["source_url"] = "https://www.cloudflare.com/cdn-cgi/trace"
    result["expected_country"] = environment.expected_country if environment else None
    proxy_ip = proxy_result.get("exit_ip") if proxy_result else None
    result["exit_matches_proxy"] = result["exit_ip"] == proxy_ip if result["exit_ip"] and proxy_ip else None
    return result


def emit_run_notices(
    session: Session, run: CheckRun, previous: CheckRun | None, search: SearchResult | None,
    terms: TermsResult | None, proxy: dict | None,
) -> None:
    """对新发生的关键变化追加通知，页面和 Windows 采集端共用输出。"""
    old_search = session.get(SearchResult, previous.id) if previous else None
    old_terms = session.get(TermsResult, previous.id) if previous else None

    def emit(kind: str, level: str, message: str, source: str | None = None, suffix: str = "") -> None:
        """构造与本任务相关的通知，并使同一回执可幂等重放。"""
        notice(
            session, dedupe_key=f"run:{run.id}:{kind}:{suffix}", account_id=run.account_id, run_id=run.id,
            kind=kind, level=level, message=message, source_url=source,
        )

    if search and search.estimated_country == "CN" and (not old_search or old_search.estimated_country != "CN"):
        emit("search_mainland_china", "red", "Google 搜索显示中国大陆估算位置", search.evidence_url)
    if terms and terms.terms_country_code and old_terms and old_terms.terms_country_code:
        if terms.terms_country_code != old_terms.terms_country_code:
            emit(
                "terms_changed", "yellow",
                f"Google 服务条款地区由 {old_terms.terms_country_chinese} 变为 {terms.terms_country_chinese}",
                terms.terms_url,
            )
    previous_products = {item["product_id"]: item["status"] for item in previous.products or []} if previous else {}
    for product in run.products:
        if product["status"] == "unsupported" and previous_products.get(product["product_id"]) != "unsupported":
            emit(
                "product_unsupported", "red", f'{product["name"]} · {product["reason"]}',
                product["source_url"], product["product_id"],
            )
    if proxy and (
        any(proxy[key] is False for key in ("tcp_ok", "http_ok", "dns_ok")) or proxy.get("http_ok") is not True
    ):
        emit("proxy_unavailable", "orange", proxy.get("reason") or "代理网络尚未通过检查", proxy["source_url"])
    elif proxy and not proxy.get("exit_country"):
        emit("data_missing", "orange", "代理出口国家/地区无法核验", proxy["source_url"], "proxy")
    if run.browser_network:
        network = run.browser_network
        if not network.get("http_ok") or not network.get("exit_ip"):
            emit("browser_network_unverified", "orange", "浏览器实际出口未能验证", network["source_url"])
        if network.get("exit_matches_proxy") is False:
            emit("browser_network_proxy_difference", "yellow", "浏览器与独立代理探测测得不同 IP", network["source_url"])
    if run.reason_code:
        if run.reason_code in {
            "invalid_login", "login_unverified", "account_mismatch", "security_challenge", "consent_required",
            "proxy_binding_mismatch", "browser_network_unverified", "proxy_credentials_missing", "browser_sign_in_unsupported",
        }:
            emit(run.reason_code, "orange", run.reason)
        elif run.reason_code != "proxy_unavailable" or not proxy:
            emit("data_missing", "orange", run.reason)
    if terms and not terms.signed_in_verified and run.reason_code not in {
        "invalid_login", "login_unverified", "account_mismatch", "security_challenge", "consent_required",
    }:
        emit("login_unverified", "orange", REASONS["login_unverified"], terms.terms_url)


def account_for_binding_result(session: Session, run: CheckRun, payload: CompleteRequest) -> Account | None:
    """只接受此次采集租约中确认登录的 Google 身份；失败时清理暂存资料。"""
    binding = session.get(PendingAccountBinding, run.environment_id)
    terms = payload.terms
    failure = payload.reason_code
    viable_status = failure in {None, "data_missing"} or (failure == "browser_network_unverified" and run.proxy_id is None)
    if (
        payload.status in {"completed", "partial"} and viable_status
        and terms and terms.signed_in_verified and terms.checked_at >= run.started_at - timedelta(minutes=5)
    ):
        try:
            return promote_binding(session, binding, run)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            failure = "binding_conflict"
    if not failure or failure == "data_missing":
        failure = "login_unverified"
    reason = BINDING_REASONS.get(failure) or REASONS.get(failure)
    if not reason:
        failure = "collector_error"
        reason = REASONS[failure]
    discard_binding(
        session, binding, run, failure, reason, status="blocked" if payload.status == "blocked" else "failed",
        actor=f"collector:{run.worker_id}", keep_receipt=True,
    )
    return None


def finish_run(
    database: Database, evidence: EvidenceStore, run_id: int, payload: CompleteRequest
) -> dict:
    """原子保存同次检测、证据和通知。回执丢失时允许重复提交同租约。"""
    pending_files: list[Path] = []
    with database.write() as session:
        try:
            run = authorize_lease(session, run_id, payload.lease_token, replay=True)
            if run.completed_at is None:
                now = now_utc()
                for result in (payload.search, payload.terms, payload.proxy, payload.browser_network):
                    if result and not now - timedelta(days=1) <= result.checked_at <= now + timedelta(minutes=5):
                        raise HTTPException(422, "检测时间与服务器差距过大，请检查 Windows 时钟")
                account = (
                    get_account(session, run.account_id) if run.account_id is not None
                    else account_for_binding_result(session, run, payload)
                )
            else:
                account = None
            if account:
                environment = session.get(BrowserProfile, run.environment_id)
                # 旧版采集端在单项任务中也可能附带其他项；只保存所选范围。
                if run.scope == "all":
                    record_job_locale(environment, account, run, payload.browser_locale)
                else:
                    if run.scope == "locale":
                        if payload.search or payload.terms or payload.proxy or payload.browser_network:
                            raise HTTPException(422, "语言单项检测不得提交位置、条款或出口结果")
                        record_job_locale(environment, account, run, payload.browser_locale)
                    else:
                        ignored = "terms" if run.scope == "location" else "search"
                        payload = payload.model_copy(update={ignored: None, "browser_locale": None})
                if run.scope != "all":
                    payload = payload.model_copy(update={"proxy": None, "browser_network": None})
                previous = latest_completed(session, account, before_id=run.id, environment=environment)
                previous_search = newest_section(session, account, environment, SearchResult, before_id=run.id)
                previous_terms = newest_section(session, account, environment, TermsResult, before_id=run.id)
                previous_all = newest_network_run(session, account, environment, before_id=run.id)
                search, terms, proxy = store_signals(session, run, payload, evidence, pending_files)
                run.status = payload.status
                run.reason_code = payload.reason_code if payload.reason_code in REASONS else None
                missing = [] if run.scope == "locale" else missing_scope_fields(run.scope, search, terms)
                # 兼容旧采集端把截图、定位依据和生效日期判断为必填的回执。
                if run.status == "partial" and run.reason_code == "data_missing" and not missing:
                    run.status = "completed"
                    run.reason_code = None
                if run.status == "completed" and missing:
                    run.status = "partial"
                    run.reason_code = run.reason_code or "data_missing"
                if run.status == "completed" and run.scope == "all" and run.proxy_id and (
                    not proxy or proxy.get("http_ok") is not True or not proxy.get("exit_country")
                ):
                    run.status = "partial"
                    run.reason_code = "proxy_unavailable"
                # 由后端产生安全的用户提示。采集端日志中的页面文本不上传到云端。
                if run.status != "completed" and not run.reason_code:
                    run.reason_code = "data_missing" if run.status == "partial" else "collector_error"
                run.reason = missing_google_reason(missing) if run.reason_code == "data_missing" else REASONS.get(run.reason_code)
                if run.reason_code == "browser_network_unverified" and run.status == "blocked":
                    run.reason = "浏览器实际出口未能验证，已暂停打开 Google"
                run.completed_at = now
                account.last_checked_at = now
                if terms and terms.signed_in_verified:
                    account.last_signed_in_at = terms.checked_at
                run.proxy_result = proxy
                run.browser_network = browser_network_result(session, run, payload.browser_network, proxy)
                # 单项复检未重测的部分沿用最近一次对应分段，避免条款、位置、产品和出口被清空。
                effective_search = search if run.scope in {"all", "location"} else previous_search
                effective_terms = terms if run.scope in {"all", "terms"} else previous_terms
                effective_proxy = proxy if run.scope == "all" else (
                    previous_all.proxy_result if previous_all and previous_all.proxy_id == run.proxy_id else None
                )
                effective_browser_network = run.browser_network if run.scope == "all" else (
                    previous_all.browser_network if previous_all and previous_all.proxy_id == run.proxy_id else None
                )
                run.products = account_products(session, account.account_type, effective_terms)
                run.indicators = build_indicators(
                    effective_search, effective_terms, effective_proxy, run.products, run.reason,
                    browser_network=effective_browser_network,
                )
                emit_run_notices(session, run, previous, search, terms, proxy)
                audit(session, f"collector:{run.worker_id}", f"check_finish_{run.status}", "run", run.id)
            notifications = session.scalars(select(Notification).where(Notification.run_id == run.id).order_by(Notification.id))
            response = {"id": run.id, "status": run.status, "notifications": [notification_view(item) for item in notifications]}
        except Exception:
            # 写入阶段失败时可确认事务尚未提交，清理临时证据。提交回执失败时保留文件供恢复。
            for path in pending_files:
                path.unlink(missing_ok=True)
            raise
    return response
