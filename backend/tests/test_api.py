"""覆盖台账、采集队列、截图、通知与地区名单的端到端 API 流程。"""

from base64 import b64encode  # Python 标准库：构造采集端传输的模拟证据。
from concurrent.futures import ThreadPoolExecutor  # Python 标准库：验证竞争认领下的原子性。
from datetime import timedelta  # Python 标准库：模拟过期租约与到期周检。
from hashlib import sha256  # Python 标准库：按采集端约定校验邮箱摘要。
from io import BytesIO  # Python 标准库：将模拟图片保存在内存中。
from pathlib import Path  # Python 标准库：隔离数据库、截图和临时缓存。
from tempfile import TemporaryDirectory  # Python 标准库：为每条用例提供独立目录。
from unittest import TestCase  # Python 标准库：编写可从 CLI 直接运行的自动化测试。
from unittest.mock import patch  # Python 标准库：在测试中替换网络名单请求。

from fastapi.testclient import TestClient  # FastAPI：通过同一 ASGI 入口模拟网页和采集端请求。
from PIL import Image, PngImagePlugin  # Pillow：构造和核对模拟 PNG 内容。

from server.catalog import CatalogError, PRODUCTS  # 项目模块：官方名单产品 ID 及异常类型。
from server.config import Settings  # 项目模块：注入每个用例的隔离配置。
from server.database import Base, now_utc  # 项目模块：写入测试数据库表和时间。
from server.auth import COOKIE
from server.passwords import hash_password
from server.main import create_app  # 项目模块：启动真实 API 路由和安全中间件。
from server.models import Account, CheckRun  # 项目模块：构造租约和周检到期场景。
from server.models import Notification  # 项目模块：构造跨页通知及点击后新到的消息。
from server.runs import schedule_weekly  # 项目模块：调用与生产相同的周检逻辑。


ADMIN = {"X-GM-Request": "1"}
TEST_PASSWORD = "backend-test-password-4871"
ADMIN_HASH = hash_password(TEST_PASSWORD)
COLLECTOR = {"Authorization": "Bearer tests_worker_6128970472138456"}
SEARCH_URL = "https://www.google.com/search?q=my+location&hl=en&num=10"
TERMS_URL = "https://policies.google.com/terms?hl=zh-CN"


def account_input(number: int, **overrides) -> dict:
    """生成保留域名中的模拟台账记录，不进行 Google 登录。"""
    return {
        "code": f"A-{number:02d}", "name": f"样本 {number:02d}", "email": f"fixture{number}@example.test",
        "account_type": "personal", "group_name": "核验组", "browser_kind": "chrome",
        "browser_profile_id": f"Profile {number}", **overrides,
    }


def sample_png_base64() -> str:
    """生成附带模拟私密元数据的图片，供验证重新编码去除元数据。"""
    buffer = BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("metadata", "secret-placeholder@example.test")
    Image.new("RGB", (48, 24), "#bae3d7").save(buffer, format="PNG", pnginfo=info)
    return b64encode(buffer.getvalue()).decode("ascii")


def catalog_fixture(product_id: str, *, version: str = "v1", supported_japan: bool = True) -> dict:
    """构造特定版本的完整名单并包含中国大陆条件支持样本。"""
    entries = {"CN": {"original": "Mainland China (Workspace only)", "condition": "workspace_only"}}
    if supported_japan:
        entries["JP"] = {"original": "Japan", "condition": None}
    return {
        "product_id": product_id, "source_url": PRODUCTS[product_id]["source_url"],
        "fetched_at": now_utc().isoformat(), "version_hash": version, "complete": True, "entries": entries,
        "platforms": {platform: entries for platform in ("android", "android_assistant", "ios")}
        if product_id == "gemini_mobile" else {},
        "account_requirement": "personal_only" if product_id == "google_ai_pro" else None,
    }


class ServiceTests(TestCase):
    """通过真实 ASGI 入口验证控制面与 Windows 采集端之间的 API 契约。"""

    def setUp(self):
        """每条用例都创建全新的数据库、令牌和缓存目录。"""
        test_cache = Path(__file__).resolve().parents[2] / ".local" / "tmp"
        test_cache.mkdir(parents=True, exist_ok=True)
        files = self.enterContext(TemporaryDirectory(prefix="api-", dir=test_cache))
        root = Path(files)
        settings = Settings(
            database_url=f"sqlite:///{(root / 'test.sqlite').as_posix()}", evidence_dir=root / "evidence",
            admin_username="admin", admin_password_hash=ADMIN_HASH, collector_token=COLLECTOR["Authorization"].split()[1],
            run_scheduler=False,
        )
        self.app = create_app(settings)
        self.client = self.enterContext(TestClient(self.app, base_url="https://testserver"))
        self.database = self.app.state.database
        Base.metadata.create_all(self.database.engine)
        ADMIN["Cookie"] = COOKIE + "=" + self.app.state.admin_sessions.issue()

    def add(self, number: int, **overrides) -> dict:
        """通过正常创建账号接口生成测试记录。"""
        response = self.client.post("/api/accounts", headers=ADMIN, json=account_input(number, **overrides))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def enqueue(self, *account_ids: int) -> dict:
        """通过后台 API 将选中账号加入队列。"""
        response = self.client.post("/api/checks", headers=ADMIN, json={"account_ids": account_ids})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def claim(self, worker: str = "windows-test") -> dict | None:
        """以采集端身份认领一条任务。"""
        response = self.client.post("/api/collector/claim", headers=COLLECTOR, json={"worker_id": worker})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["job"]

    def finish(self, job, *, place="Tillamook, Oregon", country="日本", verified=True, proxy=None, **overrides):
        """提交包含两种独立信号的模拟检测结果并返回请求及回执。"""
        when = now_utc().isoformat()
        body = {
            "lease_token": job["lease_token"], "status": "completed",
            "search": {
                "estimated_location": place, "source_label_original": "Based on your past activity",
                "checked_at": when, "evidence_url": SEARCH_URL, "screenshot_base64": sample_png_base64(),
            },
            "terms": {
                "terms_country_original": country, "terms_effective_date": "2024-05-22",
                "signed_in_verified": verified, "checked_at": when, "terms_url": TERMS_URL,
                "screenshot_base64": sample_png_base64(),
            },
            "proxy": proxy, **overrides,
        }
        response = self.client.post(f'/api/collector/jobs/{job["id"]}/complete', headers=COLLECTOR, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return body, response.json()

    def detail(self, account_id: int):
        """读取当前账号和历史页。"""
        response = self.client.get(f"/api/accounts/{account_id}", headers=ADMIN)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_locale_language_only_preserves_original_timezone_and_time(self):
        from server.models import BrowserProfile

        identifier = self.add(1)["environment_id"]
        path = f"/api/collector/environments/{identifier}/locale"
        def current():
            return self.client.get("/api/environments", headers=ADMIN).json()["environments"][0]
        config = current()["updated_at"]
        def post(sample, **flags):
            return self.client.post(path, headers=COLLECTOR, json={
                "configuration_at": config, "browser_locale": sample, **flags,
            }).status_code

        sample = {"checked_at": now_utc().isoformat(), "interface_language": "tr", "page_languages": ["tr-TR"]}
        self.assertEqual(post(sample, language_only=True), 200)
        self.assertIsNone(current()["browser_locale"]["timezone"])
        self.assertIsNone(current()["browser_locale"]["timezone_checked_at"])
        # 模拟升级前只有 checked_at 的旧记录。
        old_time = (now_utc() - timedelta(days=1)).isoformat()
        with self.database.write() as session:
            session.get(BrowserProfile, identifier).browser_locale = {
                "timezone": "Asia/Tokyo", "checked_at": old_time, "interface_language": "ja",
            }
        for tag in ("tr", "zh"):
            sample.update(checked_at=now_utc().isoformat(), interface_language=tag, page_languages=[tag])
            self.assertEqual(post(sample, language_only=True), 200)
            saved = current()["browser_locale"]
            self.assertEqual(saved["timezone"], "Asia/Tokyo")
            self.assertEqual(saved["timezone_checked_at"], old_time)
            self.assertNotEqual(saved["checked_at"], old_time)
            self.assertEqual(saved["interface_language"], tag)
            self.assertEqual(saved["page_languages"], [tag])
        self.assertEqual(post(sample, language_only=True), 409)
        self.assertEqual(post({"timezone": "UTC", "checked_at": now_utc().isoformat()}, language_only=True), 422)
        sample.update(checked_at=now_utc().isoformat(), timezone="Europe/Istanbul")
        self.assertEqual(post(sample), 200)
        saved = current()["browser_locale"]
        self.assertEqual(saved["timezone"], "Europe/Istanbul")
        self.assertEqual(saved["timezone_checked_at"], saved["checked_at"])

    def test_locale_is_measured_per_environment_and_expires_with_binding(self):
        first, second = self.add(1), self.add(2)
        def environments():
            return {r["id"]: r for r in self.client.get("/api/environments", headers=ADMIN).json()["environments"]}
        a, b = first["environment_id"], second["environment_id"]
        self.enqueue(first["id"])
        sample = {"checked_at": now_utc().isoformat(), "timezone": "Asia/Tokyo",
                  "interface_language": "ja", "page_languages": ["tr-TR", "en"]}
        self.finish(self.claim(), browser_locale=sample)
        rows = environments()
        self.assertEqual(rows[a]["browser_locale"]["page_languages"], ["tr-TR", "en"])
        self.assertEqual(rows[a]["browser_locale"]["interface_language"], "ja")
        self.assertIsNone(rows[b]["browser_locale"])
        path = f"/api/collector/environments/{a}/locale"
        body = {"browser_locale": sample, "configuration_at": rows[a]["updated_at"]}
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json=body).status_code, 409)
        sample.update(checked_at=now_utc().isoformat(), timezone="exit-ip")
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json=body).status_code, 422)
        sample.update(timezone="Europe/Istanbul")
        response = self.client.post(path, headers=COLLECTOR, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(environments()[a]["browser_locale"]["timezone"], "Europe/Istanbul")
        self.client.patch(f"/api/environments/{a}", headers=ADMIN, json={"options": {"timezone": "exit-ip"}})
        self.assertIsNone(environments()[a]["browser_locale"])
        sample.update(checked_at=now_utc().isoformat())
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json=body).status_code, 409)
        body["configuration_at"] = environments()[a]["updated_at"]
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json=body).status_code, 200)
        self.client.patch(f"/api/accounts/{first['id']}", headers=ADMIN, json={"environment_id": None})
        self.assertIsNone(environments()[a]["browser_locale"])

    def refresh(self, *, side_effect=catalog_fixture):
        """触发名单更新，网络层使用模拟官方名单。"""
        with patch("server.catalog_store.fetch_catalog", side_effect=side_effect):
            response = self.client.post("/api/catalog/refresh", headers=ADMIN)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_bearer_separation_and_https(self):
        """管理、采集与截图均要求正确的独立角色令牌。"""
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})
        for headers in ({}, COLLECTOR):
            self.assertEqual(self.client.get("/api/accounts", headers=headers).status_code, 401)
        collector = self.client.post("/api/collector/claim", headers=ADMIN, json={"worker_id": "denied"})
        self.assertEqual(collector.status_code, 401)
        blocked = self.client.get("http://testserver/api/accounts", headers=ADMIN)
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.headers["cache-control"], "no-store")

    def test_manages_thirty_accounts_and_import_is_transactional(self):
        """30 个独立环境可批量导入，重复编号使整批事务回滚。"""
        response = self.client.post(
            "/api/accounts/import", headers=ADMIN, json={"accounts": [account_input(i) for i in range(1, 31)]}
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["count"], 30)
        collision = self.client.post(
            "/api/accounts/import", headers=ADMIN, json={"accounts": [account_input(31), account_input(1)]}
        )
        self.assertEqual(collision.status_code, 409)
        rows = self.client.get("/api/accounts", headers=ADMIN).json()["accounts"]
        self.assertEqual(len(rows), 30)
        self.assertEqual(len({row["browser_profile_id"] for row in rows}), 30)
        self.assertTrue(all(row["email"].endswith("@example.test") and "***" in row["email_masked"] for row in rows))
        csv = self.client.get("/api/accounts/export", headers=ADMIN).text
        self.assertIn("email_masked", csv)
        self.assertNotIn("fixture1@example.test", csv)

    def test_mark_all_notifications_preserves_new_and_already_read(self):
        """只更新点击前可见的未读记录，覆盖分页、重复提交和采集端权限。"""
        account = self.add(1)
        path = "/api/notifications"
        with self.database.write() as session:
            for index in range(102):
                session.add(Notification(account_id=account["id"], kind="sample", level="gray",
                                         message="测试通知", dedupe_key=f"sample-{index}"))
        data = self.client.get(path, headers=ADMIN).json()
        self.assertEqual(len(data["notifications"]), 100)
        self.assertEqual(data["unread_count"], 102)
        newest, boundary, prior = data["notifications"][:3]
        single = f"{path}/{prior['id']}/read"
        read_at = self.client.post(single, headers=ADMIN).json()["read_at"]
        batch = f"{path}/read-all?through_id={boundary['id']}"
        self.assertEqual(self.client.post(batch, headers=COLLECTOR).status_code, 401)
        self.assertEqual(self.client.post(batch, headers=ADMIN).json()["updated"], 100)
        self.assertEqual(self.client.post(batch, headers=ADMIN).json()["updated"], 0)
        self.assertEqual(self.client.post(single, headers=ADMIN).json()["read_at"], read_at)
        remaining = self.client.get(path + "?unread=true", headers=ADMIN).json()
        self.assertEqual(remaining["notifications"], [newest])
        self.assertEqual(remaining["unread_count"], 1)

    def test_jobs_are_exclusive_and_lease_cannot_cross_runs(self):
        """并发认领只能分配一次。同批两个账号之间的任务令牌不能混用。"""
        first, second = self.add(1), self.add(2)
        self.enqueue(first["id"])
        self.assertEqual(self.enqueue(first["id"])["skipped"], [first["id"]])
        with ThreadPoolExecutor(max_workers=2) as threads:
            jobs = list(threads.map(self.claim, ("concurrency-1", "concurrency-2")))
        claimed = [job for job in jobs if job]
        self.assertEqual(len(claimed), 1)
        first_job = claimed[0]
        self.assertEqual(first_job["email_digest"], sha256(b"fixture1@example.test").hexdigest())
        self.enqueue(second["id"])
        second_job = self.claim()
        denied = self.client.post(
            f'/api/collector/jobs/{second_job["id"]}/heartbeat', headers=COLLECTOR,
            json={"lease_token": first_job["lease_token"]},
        )
        self.assertEqual(denied.status_code, 404)
        self.finish(first_job)
        self.assertEqual(len(self.detail(first["id"])["history"]), 1)
        self.assertEqual(self.detail(second["id"])["history"], [])

    def test_two_signals_history_screenshots_and_idempotent_submit(self):
        """保存两类证据、保护 PNG 并支持重复提交同一租约。"""
        account = self.add(1)
        self.refresh()
        self.enqueue(account["id"])
        job = self.claim()
        body, result = self.finish(job)
        self.assertEqual(result["status"], "completed")
        same = self.client.post(f'/api/collector/jobs/{job["id"]}/complete', headers=COLLECTOR, json=body)
        self.assertEqual(same.json(), result)
        details = self.detail(account["id"])
        self.assertEqual(len(details["history"]), 1)
        run = details["history"][0]
        self.assertEqual(run["search"]["estimated_location"], "Tillamook, Oregon")
        self.assertEqual(run["search"]["estimated_country"], "US")
        self.assertEqual(run["search"]["source_label_chinese"], "根据过去的 Google 活动")
        self.assertEqual(run["terms"]["terms_country_code"], "JP")
        self.assertEqual(run["terms"]["terms_effective_date"], "2024-05-22")
        self.assertTrue(all(product["status"] == "supported" for product in run["products"]))
        self.assertIn("yellow", {status["level"] for status in run["indicators"]})
        for path in (run["search"]["screenshot_path"], run["terms"]["screenshot_path"]):
            self.assertEqual(self.client.get(path, headers=COLLECTOR).status_code, 401)
            received = self.client.get(path, headers=ADMIN)
            self.assertEqual(received.status_code, 200)
            self.assertEqual(received.headers["content-type"], "image/png")
            with Image.open(BytesIO(received.content)) as png:
                self.assertNotIn("metadata", png.info)

        self.enqueue(account["id"])
        self.finish(self.claim(), place="中国大陆", country="香港")
        history = self.detail(account["id"])["history"]
        self.assertEqual([run["search"]["estimated_country"] for run in history], ["CN", "US"])
        self.assertEqual(history[0]["terms"]["terms_country_code"], "HK")
        self.assertTrue(any(item["level"] == "red" and item["source_url"] for item in history[0]["indicators"]))
        notices = self.client.get("/api/notifications", headers=ADMIN).json()["notifications"]
        self.assertTrue({"search_mainland_china", "terms_changed", "product_unsupported"}.issubset(
            {notice["kind"] for notice in notices}
        ))

    def test_single_item_recheck_keeps_the_other_signal(self):
        """单项复检只重读条款地区，列表仍展示首次核验读到的位置。"""
        account = self.add(1)
        self.enqueue(account["id"])
        first = self.claim()
        self.assertEqual(first["scope"], "all")
        self.finish(first)
        environment_id = first["environment_id"]

        response = self.client.post(
            f"/api/environments/{environment_id}/check", headers=ADMIN, json={"scope": "terms"},
        )
        self.assertEqual(response.status_code, 202, response.text)
        def current():
            return self.client.get("/api/environments", headers=ADMIN).json()["environments"][0]

        self.assertEqual(current()["active_run"]["scope"], "terms")
        job = self.claim()
        self.assertEqual(current()["active_run"]["scope"], "terms")
        self.assertEqual(job["scope"], "terms")
        when = now_utc().isoformat()
        body = {
            "lease_token": job["lease_token"], "status": "completed",
            "terms": {
                "terms_country_original": "香港", "terms_effective_date": "2024-05-22",
                "signed_in_verified": True, "checked_at": when, "terms_url": TERMS_URL,
                "screenshot_base64": sample_png_base64(),
            },
            "proxy": None,
        }
        completed = self.client.post(f'/api/collector/jobs/{job["id"]}/complete', headers=COLLECTOR, json=body)
        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertEqual(completed.json()["status"], "completed")

        environment = self.client.get("/api/environments", headers=ADMIN).json()["environments"][0]
        latest = environment["latest"]
        self.assertEqual(latest["scope"], "terms")
        self.assertEqual(latest["status"], "completed")
        self.assertEqual(latest["terms"]["terms_country_code"], "HK")
        # 位置沿用上一次完整核验的结果，列表不会因为单项复检而变成待核验。
        self.assertEqual(latest["search"]["estimated_location"], "Tillamook, Oregon")
        self.assertEqual(latest["missing_fields"], [])

        # 旧版会随任务附带语言；单项复测不能覆盖语言或另一项。
        def retest(scope, **kwargs):
            result = self.client.post(f"/api/environments/{environment_id}/check", headers=ADMIN, json={"scope": scope})
            self.assertEqual(result.status_code, 202)
            self.finish(self.claim(), **kwargs)
            return current()

        updated = retest("location", place="東京都新宿区", browser_locale={"checked_at": now_utc().isoformat(), "interface_language": "ja"})
        self.assertIsNone(updated["browser_locale"])
        self.assertEqual(updated["latest"]["terms"], latest["terms"])
        self.assertEqual(updated["latest"]["search"]["estimated_country"], "JP")
        failed = retest("terms", status="failed", terms=None)
        self.assertIsNone(failed["latest"]["terms"])
        self.assertEqual(failed["latest"]["search"], updated["latest"]["search"])
        self.assertIsNone(retest("location")["latest"]["terms"])

    def test_google_location_and_terms_remain_valid_without_optional_evidence(self):
        """兼容旧采集端缺截图、日期和来源时上报 partial，保留原始地点和经验证的地区。"""
        account = self.add(1)
        self.enqueue(account["id"])
        time = now_utc().isoformat()
        _, result = self.finish(
            self.claim(), status="partial", reason_code="data_missing",
            search={"estimated_location": "Tillamook, Oregon", "checked_at": time, "evidence_url": SEARCH_URL},
            terms={"terms_country_original": "Japan", "signed_in_verified": True,
                   "checked_at": time, "terms_url": TERMS_URL},
        )
        self.assertEqual(result["status"], "completed")
        run = self.detail(account["id"])["history"][0]
        self.assertEqual(run["missing_fields"], [])
        self.assertEqual(run["search"]["estimated_country"], "US")
        self.assertEqual(run["terms"]["terms_country_code"], "JP")
        self.assertIsNone(run["reason"])
        labels = [item["label"] for item in run["indicators"]]
        self.assertIn("未保存 Google 搜索位置截图", labels)
        self.assertIn("Google 搜索定位依据未显示或未读取", labels)
        self.assertIn("未读到 Google 服务条款生效日期", labels)

    def test_japanese_location_and_ip_source_are_independent_of_terms(self):
        """核对中文查询、日文地点和来源，服务端按原文翻译并保留独立的条款地区。"""
        account = self.add(1)
        self.enqueue(account["id"])
        _, result = self.finish(
            self.claim(), country="中国大陆",
            search={
                "estimated_location": "東京都新宿区", "source_label_original": "IP アドレスに基づく情報",
                "source_label_chinese": "未知", "checked_at": now_utc().isoformat(),
                "evidence_url": "https://www.google.com/search?q=%E6%88%91%E7%9A%84%E4%BD%8D%E7%BD%AE",
            },
        )
        self.assertEqual(result["status"], "completed")
        run = self.detail(account["id"])["history"][0]
        self.assertEqual(run["search"]["estimated_location"], "東京都新宿区")
        self.assertEqual(run["search"]["estimated_country"], "JP")
        self.assertEqual(run["search"]["estimated_region"], "東京都")
        self.assertEqual(run["search"]["source_label_original"], "IP アドレスに基づく情報")
        self.assertEqual(run["search"]["source_label_chinese"], "根据互联网 IP 地址")
        self.assertEqual(run["terms"]["terms_country_code"], "CN")

    def test_search_source_only_describes_the_missing_estimate(self):
        """复现 Google 只返回 Home 来源的情况，条款和出口均不能替代搜索估算。"""
        account = self.add(1)
        self.enqueue(account["id"])
        time = now_utc().isoformat()
        _, result = self.finish(
            self.claim(), search={"source_label_original": "Based on your places (Home)",
                                  "checked_at": time, "evidence_url": SEARCH_URL, "screenshot_base64": sample_png_base64()},
            browser_network={"http_ok": True, "exit_country": "US", "exit_ip": "8.8.8.8", "checked_at": time},
        )
        self.assertEqual(result["status"], "partial")
        run = self.detail(account["id"])["history"][0]
        self.assertEqual(run["missing_fields"], ["Google 我的位置"])
        self.assertEqual(run["reason"], "本次未获得 Google 我的位置")
        self.assertEqual(run["search"]["source_label_chinese"], "根据已保存的家庭地址")
        self.assertIsNone(run["search"]["estimated_location"])
        self.assertIsNone(run["search"]["estimated_country"])
        self.assertEqual(run["terms"]["terms_country_code"], "JP")
        self.assertEqual(run["browser_network"]["exit_country"], "US")

    def test_unverified_region_stays_unknown_even_if_official_list_is_valid(self):
        """未验证 Google 身份时，产品状态不使用条款页面显示值，也不使用搜索地区。"""
        account = self.add(1)
        self.refresh()
        self.enqueue(account["id"])
        self.finish(self.claim(), place="Taiwan", country="中国大陆", verified=False)
        run = self.detail(account["id"])["history"][0]
        self.assertEqual(run["search"]["estimated_country"], "TW")
        self.assertEqual(run["terms"]["terms_country_original"], "中国大陆")
        self.assertIsNone(run["terms"]["terms_country_code"])
        self.assertTrue(all(product["status"] == "unknown" for product in run["products"]))
        self.assertFalse(any(indicator["level"] == "red" for indicator in run["indicators"]))

    def test_catalog_changes_and_fetch_failure_preserve_history(self):
        """发布名单变化后通知。抓取失败只影响当前判定，旧快照与历史保留。"""
        account = self.add(1)
        self.refresh()
        self.enqueue(account["id"])
        self.finish(self.claim())
        self.refresh(side_effect=lambda product_id: catalog_fixture(product_id, version="v2", supported_japan=False))
        detail = self.detail(account["id"])
        self.assertTrue(all(product["status"] == "unsupported" for product in detail["account"]["products"]))
        self.assertTrue(all(product["status"] == "supported" for product in detail["history"][0]["products"]))
        snapshots = self.client.get("/api/catalog/gemini_web/history", headers=ADMIN).json()["snapshots"]
        self.assertEqual([item["version_hash"] for item in snapshots], ["v2", "v1"])
        self.assertEqual(snapshots[0]["removed"], ["JP"])
        self.assertFalse(any(row["available"] for row in self.refresh(side_effect=CatalogError("Source offline"))["catalog"]))
        self.assertTrue(all(
            product["status"] == "unknown" for product in self.detail(account["id"])["account"]["products"]
        ))
        still_saved = self.client.get("/api/catalog/gemini_web/history", headers=ADMIN).json()["snapshots"]
        self.assertEqual(still_saved, snapshots)

    def test_proxy_failure_notifies_and_does_not_override_google_results(self):
        """测试代理 TCP 失败与 Google 条款地区独立保存。"""
        proxy = self.client.post(
            "/api/proxies", headers=ADMIN,
            json={"name": "测试代理", "expected_country": "JP", "host": "proxy.example.test", "port": 8080, "protocol": "http"},
        ).json()
        account = self.add(1, proxy_id=proxy["id"])
        self.enqueue(account["id"])
        job = self.claim()
        self.assertEqual(job["proxy"]["expected_country"], "JP")
        _, result = self.finish(
            job, proxy={"tcp_ok": False, "http_ok": None, "dns_ok": True, "checked_at": now_utc().isoformat()},
        )
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any(item["kind"] == "proxy_unavailable" for item in result["notifications"]))
        detail = self.detail(account["id"])["account"]
        self.assertEqual(detail["latest"]["terms"]["terms_country_code"], "JP")
        self.assertFalse(detail["proxy"]["last_result"]["tcp_ok"])

    def test_weekly_queue_and_expired_lease_are_not_repeated(self):
        """只调度已开启周检的账号。采集端离线断开后不会自动再触发搜索。"""
        enabled, disabled = self.add(1, weekly_enabled=True), self.add(2)
        with self.database.write() as session:
            past = now_utc() - timedelta(days=8)
            session.get(Account, enabled["id"]).created_at = past
            session.get(Account, disabled["id"]).created_at = past
            schedule_weekly(session)
            schedule_weekly(session)
        job = self.claim()
        self.assertEqual(job["account_id"], enabled["id"])
        with self.database.write() as session:
            session.get(CheckRun, job["id"]).lease_expires_at = now_utc() - timedelta(minutes=1)
        self.assertIsNone(self.claim())
        self.assertEqual(self.detail(enabled["id"])["history"][0]["reason_code"], "collector_timeout")
        self.assertEqual(self.detail(disabled["id"])["history"], [])

    def test_delete_and_email_change_hide_previous_account_evidence(self):
        """修改 Gmail 身份或归档台账后，旧核验结果不会混入现用记录。"""
        account = self.add(1)
        self.enqueue(account["id"])
        self.finish(self.claim())
        evidence = self.detail(account["id"])["history"][0]["search"]["screenshot_path"]
        update = self.client.patch(
            f'/api/accounts/{account["id"]}', headers=ADMIN, json={"email": "another@example.test"},
        )
        self.assertEqual(update.status_code, 200, update.text)
        self.assertEqual(self.detail(account["id"])["history"], [])
        self.assertEqual(self.client.get(evidence, headers=ADMIN).status_code, 404)
        deleted = self.client.delete(f'/api/accounts/{account["id"]}', headers=ADMIN)
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.client.get(f'/api/accounts/{account["id"]}', headers=ADMIN).status_code, 404)
        self.assertTrue(self.add(1))
        logs = self.client.get("/api/audit", headers=ADMIN).json()["logs"]
        self.assertTrue(any(log["action"] == "account_delete" for log in logs))

    def test_bad_evidence_and_payloads_are_rejected_safely(self):
        """拒绝外部证据链接、凭据字段和非 PNG 证据。错误不会回显请求正文。"""
        account = self.add(1)
        rejected = self.client.post(
            "/api/accounts", headers=ADMIN, json=account_input(2, google_password="test-secret-abc")
        )
        self.assertEqual(rejected.status_code, 422)
        self.assertNotIn("test-secret-abc", rejected.text)
        self.enqueue(account["id"])
        job = self.claim()
        body = {
            "lease_token": job["lease_token"], "status": "partial",
            "search": {
                "estimated_location": "China", "checked_at": now_utc().isoformat(), "evidence_url": SEARCH_URL,
                "screenshot_base64": b64encode(b"<svg/>").decode("ascii"),
            },
        }
        path = f'/api/collector/jobs/{job["id"]}/complete'
        invalid_image = self.client.post(path, headers=COLLECTOR, json=body)
        self.assertEqual(invalid_image.status_code, 422)
        body["search"]["evidence_url"] = "https://www.google.com/search?q=my+location&authuser=0"
        invalid_url = self.client.post(path, headers=COLLECTOR, json=body)
        self.assertEqual(invalid_url.status_code, 422)
        self.assertEqual(self.detail(account["id"])["history"], [])
        self.assertEqual(list(self.app.state.evidence.root.glob("*.png")), [])

    def test_account_mismatch_saves_no_browser_evidence(self):
        """浏览器报告错绑时只写任务状态，不保存对方的页面。"""
        account = self.add(1)
        self.enqueue(account["id"])
        job = self.claim()
        _, result = self.finish(
            job, status="blocked", reason_code="account_mismatch", search=None,
            terms={"terms_url": TERMS_URL, "checked_at": now_utc().isoformat(), "signed_in_verified": False},
        )
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(any(item["kind"] == "account_mismatch" for item in result["notifications"]))
        run = self.detail(account["id"])["history"][0]
        self.assertIsNone(run["terms"]["screenshot_path"])
        self.assertEqual(run["terms"]["terms_country_code"], None)

    def test_account_ledger_stays_synced_across_single_item_rechecks_and_turkish_place(self):
        """单项复检后，账号台账与环境总览保持同步：不丢位置、条款、产品状态和代理出口，且识别土耳其斜杠省名。"""
        proxy = self.client.post(
            "/api/proxies", headers=ADMIN,
            json={"name": "静态土耳其", "expected_country": "TR", "host": "193.38.46.43", "port": 49155, "protocol": "socks5"},
        ).json()
        account = self.add(1, proxy_id=proxy["id"])
        self.refresh()
        self.enqueue(account["id"])
        first = self.claim()
        now = now_utc().isoformat()
        self.finish(
            first,
            place="34400, Gürsel, Kağıthane/İstanbul",
            country="中国大陆",
            proxy={"dns_ok": True, "tcp_ok": True, "http_ok": True, "exit_ip": "193.38.46.43", "exit_country": "TR", "checked_at": now},
        )
        env_id = first["environment_id"]

        # 确认土耳其斜杠地址识别为 TR。
        acc_after_all = self.client.get("/api/accounts", headers=ADMIN).json()["accounts"][0]
        self.assertEqual(acc_after_all["latest"]["search"]["estimated_country"], "TR")

        # 单项复检条款后，账号台账必须继续保留位置、定位依据和出口。
        self.assertEqual(
            self.client.post(f"/api/environments/{env_id}/check", headers=ADMIN, json={"scope": "terms"}).status_code, 202,
        )
        terms_job = self.claim()
        self.finish(terms_job, search=None, country="中国大陆", proxy=None)
        acc_after_terms = self.client.get("/api/accounts", headers=ADMIN).json()["accounts"][0]
        self.assertEqual(acc_after_terms["latest"]["search"]["estimated_location"], "34400, Gürsel, Kağıthane/İstanbul")
        self.assertEqual(acc_after_terms["latest"]["search"]["estimated_country"], "TR")
        self.assertEqual(acc_after_terms["latest"]["search"]["source_label_chinese"], "根据过去的 Google 活动")
        self.assertEqual(acc_after_terms["latest"]["proxy"]["exit_ip"], "193.38.46.43")
        self.assertFalse(any("尚无 Google 我的位置结果" in item["label"] for item in acc_after_terms["indicators"]))

        # 接着单项复检位置后，账号台账必须继续保留已验证条款和三个产品判定（不得变 unknown）。
        self.assertEqual(
            self.client.post(f"/api/environments/{env_id}/check", headers=ADMIN, json={"scope": "location"}).status_code, 202,
        )
        loc_job = self.claim()
        self.finish(loc_job, place="東京都新宿区", terms=None, proxy=None)
        acc_after_loc = self.client.get("/api/accounts", headers=ADMIN).json()["accounts"][0]
        self.assertEqual(acc_after_loc["latest"]["search"]["estimated_country"], "JP")
        self.assertEqual(acc_after_loc["latest"]["terms"]["terms_country_code"], "CN")
        self.assertTrue(acc_after_loc["latest"]["terms"]["signed_in_verified"])
        self.assertEqual(acc_after_loc["latest"]["proxy"]["exit_ip"], "193.38.46.43")
        self.assertTrue(all(product["status"] != "unknown" for product in acc_after_loc["products"]))
        self.assertFalse(any("未验证账号关联地区" in item["label"] for item in acc_after_loc["indicators"]))

    def test_delete_single_and_all_notifications_and_audit_logs(self):
        """支持管理员单条删除和批量清空通知中心与审计日志，同时拒绝采集端越权。"""
        account = self.add(1)
        with self.database.write() as session:
            for index in range(4):
                session.add(Notification(account_id=account["id"], kind="sample", level="orange",
                                         message=f"测试通知 {index}", dedupe_key=f"del-sample-{index}"))
        listed = self.client.get("/api/notifications", headers=ADMIN).json()
        self.assertEqual(len(listed["notifications"]), 4)
        newest, second, third, oldest = listed["notifications"]

        self.assertEqual(self.client.delete(f"/api/notifications/{oldest['id']}", headers=COLLECTOR).status_code, 401)
        self.assertEqual(self.client.delete("/api/notifications", headers=COLLECTOR).status_code, 401)
        self.assertEqual(self.client.delete(f"/api/notifications/{oldest['id']}", headers=ADMIN).status_code, 204)
        self.assertEqual(self.client.delete(f"/api/notifications/{oldest['id']}", headers=ADMIN).status_code, 404)

        cleared = self.client.delete(f"/api/notifications?through_id={second['id']}", headers=ADMIN)
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json()["deleted"], 2)
        remaining = self.client.get("/api/notifications", headers=ADMIN).json()
        self.assertEqual([item["id"] for item in remaining["notifications"]], [newest["id"]])

        logs = self.client.get("/api/audit", headers=ADMIN).json()["logs"]
        self.assertGreaterEqual(len(logs), 3)
        first_log = logs[0]
        self.assertEqual(self.client.delete(f"/api/audit/{first_log['id']}", headers=COLLECTOR).status_code, 401)
        self.assertEqual(self.client.delete(f"/api/audit/{first_log['id']}", headers=ADMIN).status_code, 204)
        self.assertEqual(self.client.delete(f"/api/audit/{first_log['id']}", headers=ADMIN).status_code, 404)
        wiped = self.client.delete("/api/audit", headers=ADMIN)
        self.assertEqual(wiped.status_code, 200)
        self.assertGreater(wiped.json()["deleted"], 0)
        self.assertEqual(self.client.get("/api/audit", headers=ADMIN).json()["logs"], [])

    def test_open_browser_blocks_checks_locale_and_warmup_run(self):
        """环境独立浏览器正在打开时，禁止发起检测、语言检测或立即养号。"""
        account = self.add(1)
        env_id = account["environment_id"]
        with patch("server.remote_browser.is_environment_browser_open", return_value=True):
            batch_check = self.client.post("/api/checks", json={"account_ids": [account["id"]]}, headers=ADMIN)
            self.assertEqual(batch_check.status_code, 409)
            env_check = self.client.post(f"/api/environments/{env_id}/check", headers=ADMIN)
            self.assertEqual(env_check.status_code, 409)
            locale_check = self.client.post(f"/api/environments/{env_id}/locale-check", headers=ADMIN)
            self.assertEqual(locale_check.status_code, 409)
            warmup_run = self.client.post(f"/api/accounts/{account['id']}/warmup/run", headers=ADMIN)
            self.assertEqual(warmup_run.status_code, 409)
