"""将关系表中的搜索、条款、代理和产品结果组合成网页可读的数据。"""

from sqlalchemy import select  # SQLAlchemy：按账号和历史顺序选择任务。
from sqlalchemy.orm import Session  # SQLAlchemy：让报告与读取操作共用连接。

from .catalog_store import account_products  # 项目模块：计算每个独立官方名单的状态。
from .models import Account, BrowserProfile, CheckRun, EnvironmentPlatform, SearchResult, TermsResult  # 项目模块：账号及各项核验记录。
from .regions import search_location_region  # 项目模块：按最新规则回补搜索地点国家/州省。

ACTIVE_STATUSES = ("queued", "running")
SOURCE_LABELS = {
    "based on your past activity": "根据过去的 Google 活动",
    "from your past activity": "根据过去的 Google 活动",
    "from your internet address": "根据互联网 IP 地址",
    "from your ip address": "根据互联网 IP 地址",
    "based on your ip address": "根据互联网 IP 地址",
    "based on your internet address": "根据互联网 IP 地址",
    "from your general area": "根据大致区域",
    "based on your general area": "根据大致区域",
    "根据您的 ip 地址": "根据互联网 IP 地址",
    "ip アドレスに基づく情報": "根据互联网 IP 地址",
    "ipアドレスに基づく情報": "根据互联网 IP 地址",
    "あなたの ip アドレス": "根据互联网 IP 地址",
    "あなたの ipアドレス": "根据互联网 IP 地址",
    "インターネット アドレスから": "根据互联网 IP 地址",
    "インターネットアドレスから": "根据互联网 IP 地址",
    "ip アドレスから": "根据互联网 IP 地址",
    "ipアドレスから": "根据互联网 IP 地址",
    "デバイスの位置情報": "根据设备位置",
    "過去のアクティビティに基づく情報": "根据过去的 Google 活动",
    "過去のアクティビティから": "根据过去的 Google 活动",
    "保存した場所（自宅）に基づく情報": "根据已保存的家庭地址",
    "保存した場所（職場）に基づく情報": "根据已保存的工作地址",
    "自宅に基づく情報": "根据已保存的家庭地址",
    "職場に基づく情報": "根据已保存的工作地址",
    "from your device": "根据设备位置",
    "based on your device": "根据设备位置",
    "based on your places (home)": "根据已保存的家庭地址",
    "based on your places (work)": "根据已保存的工作地址",
    "from your places (home)": "根据已保存的家庭地址",
    "from your places (work)": "根据已保存的工作地址",
    "根据您过去的活动": "根据过去的 Google 活动",
    "根据您的过去活动": "根据过去的 Google 活动",
    "根据您的互联网地址": "根据互联网 IP 地址",
    "来自您的互联网地址": "根据互联网 IP 地址",
    "来自您的设备": "根据设备位置",
    "根据您的地点（家）": "根据已保存的家庭地址",
    "根据您的地点（单位）": "根据已保存的工作地址",
}


def run_query(account: Account):
    """限定账号 ID 和邮箱摘要，防止修改台账邮箱后混用不同 Google 账号的数据。"""
    return select(CheckRun).where(CheckRun.account_id == account.id, CheckRun.email_digest == account.email_digest)


def _environment_filter(query, account: Account, environment: BrowserProfile | None, *, include_legacy: bool = False):
    """按当前环境及平台版本过滤核验记录；旧版未记录环境编号的数据只在首版兼容。"""
    if environment is not None:
        matched = (CheckRun.environment_id == environment.id) & (
            CheckRun.environment_revision == environment.platform_revision
        )
        if include_legacy and environment.platform_revision == 1 and account.last_checked_at is not None:
            matched |= CheckRun.environment_id.is_(None)
        query = query.where(matched)
    return query


def latest_completed(
    session: Session, account: Account, before_id: int | None = None, *,
    environment: BrowserProfile | None = None, include_legacy: bool = False,
) -> CheckRun | None:
    """返回最近已结束的任务。当前平台只继承属于相同版本的检测。"""
    query = _environment_filter(
        run_query(account).where(CheckRun.completed_at.is_not(None)),
        account, environment, include_legacy=include_legacy,
    )
    if before_id is not None:
        query = query.where(CheckRun.id < before_id)
    return session.scalar(query.order_by(CheckRun.id.desc()).limit(1))


def newest_section(
    session: Session, account: Account, environment: BrowserProfile | None, model,
    *, before_id: int | None = None, include_legacy: bool = False,
):
    """只沿用该项最近一次尝试，不跳过失败而复活更早的成功结果。"""
    scope = "location" if model is SearchResult else "terms"
    query = _environment_filter(
        run_query(account).with_only_columns(CheckRun.id).where(
            CheckRun.completed_at.is_not(None), CheckRun.scope.in_(("all", scope)),
        ),
        account, environment, include_legacy=include_legacy,
    )
    if before_id is not None:
        query = query.where(CheckRun.id < before_id)
    run_id = session.scalar(query.order_by(CheckRun.id.desc()).limit(1))
    return session.get(model, run_id) if run_id else None


def newest_network_run(
    session: Session, account: Account, environment: BrowserProfile | None,
    *, before_id: int | None = None, include_legacy: bool = False,
) -> CheckRun | None:
    """单项复检未重测出口时，沿用当前同代理配置下最近一次全检的代理与浏览器出口。"""
    query = _environment_filter(
        run_query(account).where(CheckRun.completed_at.is_not(None), CheckRun.scope == "all"),
        account, environment, include_legacy=include_legacy,
    )
    if before_id is not None:
        query = query.where(CheckRun.id < before_id)
    return session.scalar(query.order_by(CheckRun.id.desc()).limit(1))


def effective_run_signals(
    session: Session, account: Account | None, environment: BrowserProfile | None, run: CheckRun | None,
    *, include_legacy: bool = False,
) -> tuple[SearchResult | None, TermsResult | None, dict | None, dict | None]:
    """合并最新任务与单项复检之外的各分段最新有效信号，使环境总览与账号台账完全一致。"""
    if not run:
        return None, None, None, None
    search = session.get(SearchResult, run.id)
    terms = session.get(TermsResult, run.id)
    proxy = run.proxy_result
    browser_network = run.browser_network
    if not account or run.scope == "all":
        return search, terms, proxy, browser_network
    if run.scope != "location":
        search = newest_section(
            session, account, environment, SearchResult, before_id=run.id, include_legacy=include_legacy,
        )
    if run.scope != "terms":
        terms = newest_section(
            session, account, environment, TermsResult, before_id=run.id, include_legacy=include_legacy,
        )
    if proxy is None or browser_network is None:
        previous_all = newest_network_run(
            session, account, environment, before_id=run.id, include_legacy=include_legacy,
        )
        if previous_all and previous_all.proxy_id == run.proxy_id:
            if proxy is None:
                proxy = previous_all.proxy_result
            if browser_network is None:
                browser_network = previous_all.browser_network
    return search, terms, proxy, browser_network


def merged_run_view(
    session: Session, account: Account | None, environment: BrowserProfile | None, run: CheckRun | None,
    *, include_legacy: bool = False,
) -> dict | None:
    """环境总览和账号台账共用的最新核验视图，单项复检自动保留另一项和出口记录。"""
    view = run_view(session, run)
    if not view or not account or run is None or run.scope == "all":
        return view
    search, terms, proxy, browser_network = effective_run_signals(
        session, account, environment, run, include_legacy=include_legacy,
    )
    view["search"] = search_view(search)
    view["terms"] = terms_view(terms)
    view["proxy"] = proxy
    view["browser_network"] = browser_network
    return view


def evidence_url(identifier: str | None) -> str | None:
    """返回受保护的图片接口路径。"""
    return f"/api/evidence/{identifier}" if identifier else None


def search_view(item: SearchResult | None) -> dict | None:
    """保留估算原文、直接来源和独立检测时间。"""
    if not item:
        return None
    estimated_country = item.estimated_country
    estimated_region = item.estimated_region
    if estimated_country is None and item.estimated_location:
        fallback_country, fallback_region = search_location_region(item.estimated_location)
        if fallback_country is not None:
            estimated_country = fallback_country
            estimated_region = estimated_region or fallback_region
    return {
        "estimated_location": item.estimated_location,
        "estimated_country": estimated_country,
        "estimated_region": estimated_region,
        "source_label_original": item.source_label_original,
        "source_label_chinese": item.source_label_chinese,
        "evidence_url": item.evidence_url,
        "checked_at": item.checked_at,
        "screenshot_path": evidence_url(item.evidence_id),
    }


def terms_view(item: TermsResult | None) -> dict | None:
    """提供条款页面的国家、日期以及此次是否验证登录账号。"""
    if not item:
        return None
    return {
        "terms_country_original": item.terms_country_original,
        "terms_country_chinese": item.terms_country_chinese,
        "terms_country_code": item.terms_country_code,
        "terms_effective_date": item.terms_effective_date,
        "terms_url": item.terms_url,
        "checked_at": item.checked_at,
        "signed_in_verified": item.signed_in_verified,
        "screenshot_path": evidence_url(item.evidence_id),
    }


def missing_google_fields(search: SearchResult | None, terms: TermsResult | None) -> list[str]:
    """列出这次读取缺少的 Google 主信号，截图、来源和日期单独呈现。"""
    fields = []
    if not search or not search.estimated_location:
        fields.append("Google 我的位置")
    if not terms or not terms.signed_in_verified:
        fields.append("Google 登录状态")
    elif not terms.terms_country_code:
        fields.append("Google 条款关联地区")
    return fields


def missing_google_reason(fields: list[str]) -> str:
    """根据服务器实际收到的字段生成明确提示。"""
    return "本次未获得 " + "、".join(fields) if fields else "本次核验缺少辅助资料"


def missing_scope_fields(scope: str, search: SearchResult | None, terms: TermsResult | None) -> list[str]:
    """按复检范围只要求本次要重测的那一项，其余字段沿用历史结果。"""
    if scope == "location":
        return [] if search and search.estimated_location else ["Google 我的位置"]
    if scope == "terms":
        if not terms or not terms.signed_in_verified:
            return ["Google 登录状态"]
        return [] if terms.terms_country_code else ["Google 条款关联地区"]
    return missing_google_fields(search, terms)


def run_view(session: Session, run: CheckRun | None) -> dict | None:
    """返回原始历史结果。名单后来变化时仍可复查当时判定。"""
    if not run:
        return None
    search = session.get(SearchResult, run.id)
    terms = session.get(TermsResult, run.id)
    missing = missing_scope_fields(run.scope, search, terms) if run.completed_at else []
    platform = session.get(EnvironmentPlatform, (run.environment_id, run.environment_revision)) if (
        run.environment_id is not None and run.environment_revision is not None
    ) else None
    return {
        "id": run.id,
        "account_id": run.account_id,
        "environment_id": run.environment_id,
        "environment_revision": run.environment_revision,
        "platform_kind": platform.kind if platform else None,
        "status": run.status,
        "trigger": run.trigger,
        "scope": run.scope,
        "reason_code": run.reason_code,
        "reason": missing_google_reason(missing) if run.reason_code == "data_missing" else run.reason,
        "missing_fields": missing,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "search": search_view(search),
        "terms": terms_view(terms),
        "proxy": run.proxy_result,
        "browser_network": run.browser_network,
        "products": run.products or [],
        "indicators": run.indicators or [],
    }


def build_indicators(
    search: SearchResult | None, terms: TermsResult | None, proxy: dict | None, products: list[dict],
    reason: str | None = None, *, browser_network: dict | None = None,
) -> list[dict]:
    """为单项检查保留原因与来源，使仪表盘能够解释颜色。"""
    indicators = []

    def add(level: str, label: str, source_url: str | None = None) -> None:
        """将颜色、原因和对应出处加入当前报告。"""
        indicators.append({"level": level, "label": label, "source_url": source_url})

    if reason:
        add("orange", reason)
    resolved_search_country = (
        search.estimated_country or (search_location_region(search.estimated_location)[0] if search.estimated_location else None)
    ) if search else None
    if search:
        if resolved_search_country == "CN":
            add("red", "中国大陆估算位置", search.evidence_url)
        if not search.estimated_location:
            add("gray", "未读到 Google 我的位置", search.evidence_url)
        elif not resolved_search_country:
            add("gray", "已保留搜索位置原文，无法判断对应国家/地区", search.evidence_url)
        if not search.source_label_original:
            add("gray", "Google 搜索定位依据未显示或未读取", search.evidence_url)
        elif search.source_label_chinese == "未知定位依据":
            add("gray", "无法识别 Google 列出的定位依据", search.evidence_url)
        if search.estimated_location and not search.evidence_id:
            add("gray", "未保存 Google 搜索位置截图", search.evidence_url)
    else:
        add("gray", "尚无 Google 我的位置结果", "https://www.google.com/search?q=我的位置")

    if not terms or not terms.signed_in_verified:
        add("orange", "未验证账号关联地区", terms.terms_url if terms else "https://policies.google.com/terms?hl=zh-CN")
    elif terms.terms_country_code == "CN":
        add("red", "Google 服务条款显示中国大陆版本", terms.terms_url)
    elif not terms.terms_country_code:
        add("gray", "无法读取服务条款国家/地区版本", terms.terms_url)
    if terms and terms.signed_in_verified:
        if not terms.terms_effective_date:
            add("gray", "未读到 Google 服务条款生效日期", terms.terms_url)
        if not terms.evidence_id:
            add("gray", "未保存 Google 服务条款截图", terms.terms_url)

    search_country = resolved_search_country
    terms_country = terms.terms_country_code if terms and terms.signed_in_verified else None
    if search_country and terms_country and search_country != terms_country:
        add("yellow", "Google 搜索估算地区与服务条款地区不一致", terms.terms_url)
    if proxy:
        exit_country = proxy.get("exit_country")
        if any(proxy.get(key) is False for key in ("tcp_ok", "http_ok", "dns_ok")):
            add("orange", "代理探测失败", proxy.get("source_url"))
        elif not exit_country or proxy.get("http_ok") is not True:
            add("orange", "代理出口尚未核验", proxy.get("source_url"))
        if exit_country and ((search_country and exit_country != search_country)
                             or (terms_country and exit_country != terms_country)):
            add("yellow", "代理出口与 Google 的地区信号不一致")
    if browser_network:
        source = browser_network["source_url"]
        actual = browser_network.get("exit_country")
        if not browser_network.get("http_ok") or not browser_network.get("exit_ip"):
            add("orange", "浏览器实际出口未核验", source)
        if browser_network.get("exit_matches_proxy") is False:
            add("yellow", "浏览器和独立代理探测报告不同出口 IP", source)
        if actual and ((search_country and actual != search_country) or (terms_country and actual != terms_country)):
            add("yellow", "浏览器实际出口与 Google 地区信号不一致", source)
    for product in products:
        level = {"unsupported": "red", "conditional": "orange", "unknown": "gray", "supported": "green"}[
            product["status"]
        ]
        add(level, f'{product["name"]} · {product["reason"]}', product["source_url"])
    return indicators


def live_products_and_indicators(
    session: Session, account: Account, run: CheckRun | None,
    *, environment: BrowserProfile | None = None, include_legacy: bool = False,
) -> tuple[list, list]:
    """用最近的已核验地区和最新官方名单计算仪表盘状态，单项复检自动继承另一项信号。"""
    search, terms, proxy, browser_network = effective_run_signals(
        session, account, environment, run, include_legacy=include_legacy,
    )
    products = account_products(session, account.account_type, terms)
    if not run:
        return products, []
    reason = (
        missing_google_reason(missing_scope_fields(run.scope, search, terms))
        if run.reason_code == "data_missing" else run.reason
    )
    indicators = build_indicators(
        search, terms, proxy, products, reason, browser_network=browser_network,
    )
    return products, indicators
