"""检测时间来自实际采样，不能用长任务的结束时间代替。"""

from datetime import datetime, timedelta

from .database import now_utc
from .models import Account, BrowserProfile, CheckRun, WarmupSession
from .schemas import BrowserLocale


def store_locale(environment: BrowserProfile, sample: BrowserLocale, *, language_only: bool = False) -> bool:
    now = now_utc()
    if not now - timedelta(hours=4) <= sample.checked_at <= now + timedelta(minutes=5):
        return False
    previous = environment.browser_locale
    if previous and datetime.fromisoformat(previous["checked_at"]) >= sample.checked_at:
        return False
    result = sample.model_dump(mode="json")
    if language_only:
        # 仅信任已保存的时区；旧记录未拆分时间时，原 checked_at 即时区实测时间。
        previous = previous or {}
        result["timezone"] = previous.get("timezone")
        result["timezone_checked_at"] = (
            previous.get("timezone_checked_at") or previous["checked_at"]
        ) if result["timezone"] else None
    else:
        result["timezone_checked_at"] = result["checked_at"] if sample.timezone else None
    environment.browser_locale = result
    return True


def record_job_locale(environment: BrowserProfile | None, account: Account, job: CheckRun | WarmupSession,
                      sample: BrowserLocale | None) -> None:
    if not sample or not environment or environment.deleted_at or account.deleted_at:
        return
    if (account.browser_profile_id == job.environment_id == environment.id
            and environment.platform_revision == job.environment_revision
            and environment.proxy_id == job.proxy_id and job.started_at
            and environment.updated_at <= job.started_at <= sample.checked_at + timedelta(minutes=5)):
        store_locale(environment, sample)
