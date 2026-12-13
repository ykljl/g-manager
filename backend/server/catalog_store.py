"""刷新和持久化 Google 官方名单，并根据服务条款地区核对产品状态。"""

from logging import getLogger  # Python 标准库：安全记录名单处理异常类别。
from datetime import datetime, timedelta  # Python 标准库：比较抓取时效和版本时间。
from threading import Lock  # Python 标准库：避免同一服务进程并行请求官方名单。

from sqlalchemy import select  # SQLAlchemy：按来源和时间查找名单与最新核验结果。
from sqlalchemy.orm import Session  # SQLAlchemy：在现有数据库事务中读写名单。

from .catalog import CatalogError, PRODUCTS, REGION_PRODUCTS, evaluate_support, fetch_catalog  # 项目模块：官方名单解析与判定。
from .database import Database, now_utc  # 项目模块：数据库事务和统一时区。
from .models import Account, BrowserProfile, CatalogSnapshot, CatalogState, CheckRun, TermsResult  # 项目模块：名单、账号和核验结果表。
from .records import audit, notice, safe_text  # 项目模块：审计、变更通知与安全文本处理。

CATALOG_MAX_AGE = timedelta(hours=48)
LOGGER = getLogger("g-manager.catalog")


def catalog_summary(session: Session) -> list[dict]:
    """返回各来源的更新时间、当前版本和状态，网址始终对应 Google 官方。"""
    rows = []
    for product_id, product in PRODUCTS.items():
        state = session.get(CatalogState, product_id)
        snapshot = session.get(CatalogSnapshot, state.current_snapshot_id) if state and state.current_snapshot_id else None
        payload = snapshot.snapshot if snapshot else {}
        rows.append(
            {
                "product_id": product_id,
                "name": product["name"],
                "source_url": payload.get("source_url", product["source_url"]),
                "last_attempt_at": state.last_attempt_at if state else None,
                "last_success_at": state.last_success_at if state else None,
                "available": is_available(state),
                "complete": bool(payload.get("complete")),
                "version_hash": snapshot.version_hash if snapshot else None,
                "entry_count": len(payload.get("entries", {})),
                "error": state.error if state else None,
                "explanation": payload.get("explanation", []),
            }
        )
    return rows


def is_available(state: CatalogState | None) -> bool:
    """只使用最新刷新成功且未超龄的名单来判定支持状态。"""
    return bool(
        state and state.available and state.last_success_at and now_utc() - state.last_success_at < CATALOG_MAX_AGE
    )


def account_products(session: Session, account_type: str, terms: TermsResult | None) -> list[dict]:
    """根据已核验的条款地区核对独立产品名单。"""
    code = terms.terms_country_code if terms and terms.signed_in_verified else None
    products = []
    for product_id in REGION_PRODUCTS:
        state = session.get(CatalogState, product_id)
        snapshot = session.get(CatalogSnapshot, state.current_snapshot_id) if state and state.current_snapshot_id else None
        payload = dict(snapshot.snapshot, fetched_at=state.last_success_at.isoformat()) if snapshot else None
        products.append(evaluate_support(product_id, code, account_type, payload, source_available=is_available(state)))
    return products


def catalog_history(session: Session, product_id: str) -> list[dict]:
    """列出指定产品的名单版本及增加、删除、条件变化的地区代码。"""
    versions = session.scalars(
        select(CatalogSnapshot).where(CatalogSnapshot.product_id == product_id).order_by(CatalogSnapshot.id.desc())
    )
    return [
        {
            "version_hash": row.version_hash,
            "fetched_at": row.fetched_at,
            "entry_count": len(row.snapshot.get("entries", {})),
            **row.changes,
        }
        for row in versions
    ]


def catalog_diff(before: dict, after: dict) -> dict:
    """比较普通名单和分平台名单。改动以区域代码和分平台明细表示。"""
    def changes(old: dict, new: dict) -> dict:
        """比较两组地区成员和相同地区的支持条件。"""
        return {
            "added": sorted(new.keys() - old.keys()),
            "removed": sorted(old.keys() - new.keys()),
            "changed": sorted(code for code in old.keys() & new.keys() if old[code] != new[code]),
        }

    main = changes(before.get("entries", {}), after.get("entries", {}))
    old_platforms = before.get("platforms", {})
    new_platforms = after.get("platforms", {})
    main["platforms"] = {
        platform: changes(
            old_platforms.get(platform, {}),
            new_platforms.get(platform, {}),
        )
        for platform in sorted(old_platforms.keys() | new_platforms.keys())
    }
    main["account_requirement_changed"] = before.get("account_requirement") != after.get("account_requirement")
    return main


def notify_catalog_changes(
    session: Session, product_id: str, current: CatalogSnapshot, previous: CatalogSnapshot | None
) -> None:
    """发现支持变为不支持时立即通知，无需重新搜索 Google。"""
    if not previous or product_id not in REGION_PRODUCTS:
        return
    accounts = session.scalars(select(Account).where(
        Account.deleted_at.is_(None), Account.browser_profile_id.is_not(None),
    ))
    for account in accounts:
        last_run = session.scalar(
            select(CheckRun.id).join(BrowserProfile, BrowserProfile.id == CheckRun.environment_id)
            .where(
                CheckRun.environment_revision == BrowserProfile.platform_revision,
                CheckRun.account_id == account.id, CheckRun.email_digest == account.email_digest,
                CheckRun.completed_at.is_not(None), CheckRun.environment_id == account.browser_profile_id,
            )
            .order_by(CheckRun.id.desc())
            .limit(1)
        )
        terms = session.get(TermsResult, last_run) if last_run else None
        if not terms or not terms.signed_in_verified or not terms.terms_country_code:
            continue
        before = evaluate_support(product_id, terms.terms_country_code, account.account_type, previous.snapshot)
        after = evaluate_support(product_id, terms.terms_country_code, account.account_type, current.snapshot)
        if after["status"] == "unsupported" and before["status"] != "unsupported":
            notice(
                session, dedupe_key=f"catalog:{current.id}:{account.id}", account_id=account.id, run_id=last_run,
                kind="product_unsupported", level="red", message=after["reason"], source_url=after["source_url"],
            )


class CatalogUpdater:
    """控制官方名单更新频率并让解析失败后继续保留旧快照。"""

    def __init__(self, database: Database, refresh_hours: int):
        """保存数据库和定时间隔。锁只覆盖单进程内的刷新。"""
        self.database = database
        self.refresh_interval = timedelta(hours=refresh_hours)
        self.lock = Lock()

    def refresh(self, *, force: bool, actor: str) -> bool:
        """刷新到期的名单，返回本进程是否取得更新锁。"""
        if not self.lock.acquire(blocking=False):
            return False
        try:
            for product_id in PRODUCTS:
                started_at = now_utc()
                with self.database.read() as session:
                    state = session.get(CatalogState, product_id)
                    if not force and state and started_at - state.last_attempt_at < self.refresh_interval:
                        continue
                # 网络下载和文档解析在事务外执行，以免阻塞采集认领或网页更新。
                try:
                    payload = fetch_catalog(product_id)
                    if (
                        payload.get("complete") is not True or payload.get("product_id") != product_id
                        or not payload.get("version_hash") or datetime.fromisoformat(payload["fetched_at"]).tzinfo is None
                    ):
                        raise CatalogError("来源未能提供完整名单或说明")
                    error = None
                except CatalogError as failure:
                    payload = None
                    error = safe_text(str(failure), 500) or "官方来源暂不可用"
                except Exception as failure:
                    payload = None
                    error = "读取或解析 Google 官方资料失败"
                    LOGGER.warning("官方来源 %s 更新失败 (%s)", product_id, type(failure).__name__)
                self._save(product_id, started_at, payload, error, actor)
            return True
        finally:
            self.lock.release()

    def _save(
        self, product_id: str, started_at: datetime, payload: dict | None, error: str | None, actor: str
    ) -> None:
        """写入单个来源的结果。只有成功的完整解析才能更新当前版本。"""
        with self.database.write() as session:
            state = session.get(CatalogState, product_id)
            if state and state.last_attempt_at > started_at:
                return
            if not state:
                state = CatalogState(product_id=product_id)
                session.add(state)
            state.last_attempt_at = started_at
            state.available = payload is not None
            state.error = error
            if payload:
                old = session.get(CatalogSnapshot, state.current_snapshot_id) if state.current_snapshot_id else None
                fetched_at = datetime.fromisoformat(payload["fetched_at"])
                state.last_success_at = fetched_at
                if not old or payload["version_hash"] != old.version_hash:
                    snapshot = CatalogSnapshot(
                        product_id=product_id, version_hash=payload["version_hash"], fetched_at=fetched_at,
                        snapshot=payload, changes=catalog_diff(old.snapshot if old else {}, payload),
                    )
                    session.add(snapshot)
                    session.flush()
                    state.current_snapshot_id = snapshot.id
                    notify_catalog_changes(session, product_id, snapshot, old)
            audit(session, actor, "catalog_refresh" if payload else "catalog_refresh_failed", "product", product_id)
