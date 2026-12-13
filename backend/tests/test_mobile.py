"""手机专用链接仅能提交一个环境的一次手工观察。"""

from concurrent.futures import ThreadPoolExecutor  # Python 标准库。验证同时提交时的消费约束。
from datetime import timedelta  # Python 标准库。模拟链接过期。
from pathlib import Path  # Python 标准库。将测试数据保留在项目 D 盘。
from tempfile import TemporaryDirectory  # Python 标准库。隔离每次测试的数据库。
from unittest import TestCase  # Python 标准库。通过同一 API 入口执行断言。
from unittest.mock import patch  # Python 标准库。控制过期测试的时钟。

from fastapi.testclient import TestClient  # FastAPI。调用实际 API 中间件与路由。

from server.config import Settings  # 项目模块。使测试使用单独的角色令牌。
from server.database import Base, now_utc  # 项目模块。创建测试独立数据库并提供 UTC 时间。
from server.auth import COOKIE
from server.passwords import hash_password
from server.main import create_app  # 项目模块。使用部署同款应用入口。

ADMIN = {"X-GM-Request": "1"}
TEST_PASSWORD = "mobile-test-password-78165"
ADMIN_HASH = hash_password(TEST_PASSWORD)
COLLECTOR = {"Authorization": "Bearer mobile_collector_test_35888945"}


class MobileLinkTests(TestCase):
    """采用虚构设备和保留域名邮箱进行离线手机 API 测试。"""

    def setUp(self):
        """每个用例创建自己的一台 Android 设备及绑定账号。"""
        cache = Path(__file__).resolve().parents[2] / ".local" / "tmp"
        cache.mkdir(parents=True, exist_ok=True)
        directory = Path(self.enterContext(TemporaryDirectory(prefix="mobile-", dir=cache)))
        app = create_app(Settings(
            database_url=f"sqlite:///{(directory / 'test.sqlite').as_posix()}",
            evidence_dir=directory / "evidence",
            admin_username="admin", admin_password_hash=ADMIN_HASH,
            collector_token=COLLECTOR["Authorization"].split()[1],
            run_scheduler=False,
        ))
        self.client = self.enterContext(TestClient(app, base_url="https://testserver"))
        Base.metadata.create_all(app.state.database.engine)
        ADMIN["Cookie"] = COOKIE + "=" + app.state.admin_sessions.issue()
        environment = self.client.post("/api/environments", headers=ADMIN, json={
            "name": "Android 核验设备", "kind": "android", "external_id": "qa-android-01",
        })
        self.assertEqual(environment.status_code, 201, environment.text)
        self.identifier = environment.json()["id"]
        account = self.client.post("/api/accounts", headers=ADMIN, json={
            "name": "测试账号", "code": "mobile-01", "email": "mobile-fixture@example.test",
            "account_type": "personal", "browser_kind": "android", "browser_profile_id": "qa-android-01",
        })
        self.assertIn(account.status_code, (200, 201), account.text)
        self.ticket_endpoint = f"/api/environments/{self.identifier}/mobile-ticket"
        self.sample = {
            "observed_at": now_utc().isoformat(),
            "exit_country": "JP",
            "search_location": "Shanghai, China",
            "search_source_original": "Based on your past activity",
            "terms_country_original": "Japan",
        }

    def issue(self):
        """为测试环境签发票据，并作为专用请求头返回。"""
        response = self.client.post(self.ticket_endpoint, headers=ADMIN)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        token = response.json()["token"]
        self.assertEqual(len(token), 43)
        return {"Authorization": "Bearer " + token}

    def test_ticket_scope_and_observation_consumption(self):
        """链接只可读取脱敏信息并写观察，且不赋予管理员或采集权限。"""
        self.assertEqual(self.client.post(self.ticket_endpoint, headers=COLLECTOR).status_code, 401)
        self.assertEqual(self.client.get("/api/mobile/session", headers=ADMIN).status_code, 401)
        phone = self.issue()
        session = self.client.get("/api/mobile/session", headers=phone)
        self.assertEqual(session.status_code, 200, session.text)
        self.assertEqual(session.json()["platform"], "android")
        self.assertNotIn("mobile-fixture@example.test", session.text)
        self.assertEqual(self.client.get("/api/environments", headers=phone).status_code, 401)
        self.assertEqual(self.client.post("/api/collector/claim", headers=phone, json={"worker_id": "mobile"}).status_code, 401)
        result = self.client.post("/api/mobile/observation", headers=phone, json=self.sample)
        self.assertEqual(result.status_code, 201, result.text)
        detail = self.client.get(f"/api/environments/{self.identifier}", headers=ADMIN)
        observed = detail.json()["environment"]["latest_observation"]
        self.assertEqual(observed["source"], "device_manual")
        self.assertEqual(observed["search_country"], "CN")
        self.assertEqual(observed["exit_country"], "JP")
        self.assertFalse(observed["terms_signed_in_verified"])
        self.assertEqual(self.client.get("/api/mobile/session", headers=phone).status_code, 401)

    def test_rotation_binding_change_and_expiration(self):
        """重新签发、编辑环境或过期后旧链接都不再生效。"""
        old = self.issue()
        current = self.issue()
        self.assertEqual(self.client.get("/api/mobile/session", headers=old).status_code, 401)
        update = self.client.patch(f"/api/environments/{self.identifier}", headers=ADMIN, json={"name": "新环境名称"})
        self.assertEqual(update.status_code, 200, update.text)
        self.assertEqual(self.client.get("/api/mobile/session", headers=current).status_code, 409)
        current = self.issue()
        with patch("server.mobile.now_utc", return_value=now_utc() + timedelta(minutes=21)):
            self.assertEqual(self.client.get("/api/mobile/session", headers=current).status_code, 401)

    def test_invalid_content_and_parallel_submission(self):
        """无效请求不消费手机链接，并发写入只保存一份观察。"""
        phone = self.issue()
        invalid = self.client.post("/api/mobile/observation", headers=phone, json={"observed_at": "not a date"})
        self.assertEqual(invalid.status_code, 422)
        oversized = self.client.post("/api/mobile/observation", headers=phone, content=b"x" * (17 * 1024))
        self.assertEqual(oversized.status_code, 413)
        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [
                pool.submit(self.client.post, "/api/mobile/observation", headers=phone, json=self.sample)
                for _ in range(2)
            ]
        statuses = [item.result().status_code for item in submissions]
        self.assertEqual(statuses.count(201), 1, statuses)
        self.assertIn(next(code for code in statuses if code != 201), (401, 409), statuses)

    def test_collector_environment_projection(self):
        """桌面准备接口要求采集令牌，且不会返回手机环境或账号数据。"""
        desktop = self.client.post("/api/environments", headers=ADMIN, json={
            "name": "Chrome 测试", "kind": "chrome", "external_id": "chrome-qa-01",
        })
        self.assertEqual(desktop.status_code, 201, desktop.text)
        self.assertEqual(self.client.get("/api/collector/environments", headers=ADMIN).status_code, 401)
        result = self.client.get("/api/collector/environments", headers=COLLECTOR)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual([row["external_id"] for row in result.json()["environments"]], ["chrome-qa-01"])
        self.assertNotIn("email", result.text)

    def test_network_without_google_account(self):
        """未绑定账号也能保存当前配置的浏览器出口，编辑后旧证据失效。"""
        desktop = self.client.post("/api/environments", headers=ADMIN, json={
            "name": "独立出口测试", "kind": "edge", "external_id": "standalone-qa",
        }).json()
        path = f"/api/collector/environments/{desktop['id']}/network"
        record = self.client.get("/api/collector/environments", headers=COLLECTOR).json()["environments"][0]
        data = {"configuration_at": record["configuration_at"], "exit_ip": "8.8.4.4", "exit_country": "JP"}
        self.assertEqual(self.client.post(path, headers=ADMIN, json=data).status_code, 401)
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json={**data, "exit_country": "ZZ"}).status_code, 422)
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json=data).status_code, 200)
        detail = f"/api/environments/{desktop['id']}"
        self.assertEqual(self.client.get(detail, headers=ADMIN).json()["environment"]["network"]["exit_country"], "JP")
        self.assertEqual(self.client.patch(detail, headers=ADMIN, json={"name": "不同配置"}).status_code, 200)
        self.assertEqual(self.client.post(path, headers=COLLECTOR, json=data).status_code, 409)
        self.assertIsNone(self.client.get(detail, headers=ADMIN).json()["environment"]["network"])

    def test_unbound_phone_can_submit_only_network(self):
        """没有 Google 账号的手机可以提交出口，不能以该票据提交账号地区。"""
        mobile = self.client.post("/api/environments", headers=ADMIN, json={
            "name": "iPhone 独立出口", "kind": "ios", "external_id": "ios-network-qa",
        }).json()
        issued = self.client.post(f"/api/environments/{mobile['id']}/mobile-ticket", headers=ADMIN)
        self.assertEqual(issued.status_code, 201, issued.text)
        phone = {"Authorization": "Bearer " + issued.json()["token"]}
        self.assertIsNone(self.client.get("/api/mobile/session", headers=phone).json()["account_masked"])
        self.assertEqual(self.client.post("/api/mobile/observation", headers=phone, json=self.sample).status_code, 422)
        result = self.client.post("/api/mobile/observation", headers=phone, json={
            "observed_at": now_utc().isoformat(), "exit_ip": "8.8.4.4", "exit_country": "DE",
        })
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["exit_country"], "DE")
