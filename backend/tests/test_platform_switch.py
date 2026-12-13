"""验证平台切换不会复用旧 Google 会话、测量结果或手机票据。"""

from unittest import TestCase  # Python 标准库：共用独立 API 测试数据库。

from server.database import now_utc  # 项目模块：记录本次模型测量的 UTC 时间。
from server.models import Account  # 项目模块：模拟旧版只有邮箱摘要的已迁移台账。
import test_api  # 同目录测试模块：复用管理员与采集端隔离请求。
import test_environments  # 同目录测试模块：复用正常登记及核验步骤。

ADMIN = test_api.ADMIN
WORKER = test_api.COLLECTOR


class PlatformSwitchTests(TestCase):
    """用实际 API 模拟设备切换和访问信任边界。"""

    setUp = test_api.ServiceTests.setUp
    claim = test_api.ServiceTests.claim
    finish = test_api.ServiceTests.finish
    detail = test_api.ServiceTests.detail
    create = test_environments.EnvironmentTests.create
    bind = test_environments.EnvironmentTests.bind
    env_detail = test_environments.EnvironmentTests.env_detail
    observation = test_environments.EnvironmentTests.observation
    start_binding = test_environments.EnvironmentTests.start_binding
    queue_binding = test_environments.EnvironmentTests.queue_binding

    def edit(self, environment, **changes):
        """提交环境编辑，由用例检查成功或冲突。"""
        return self.client.patch(f'/api/environments/{environment["id"]}', headers=ADMIN, json=changes)

    def test_switch_requires_detach_and_keeps_old_account_history(self):
        """旧 Chrome 核验可回查。改为 Edge 及切回后都需要独立新配置。"""
        original = self.create(external_id="OldChrome", expected_country="JP")
        account = self.bind(original["id"])
        self.queue_binding(original)
        self.assertEqual(self.edit(original, kind="edge", detach_account=True).status_code, 409)
        first = self.claim()
        self.finish(first)
        self.assertEqual(self.edit(original, kind="edge").status_code, 409)
        changed = self.edit(original, kind="edge", detach_account=True)
        self.assertEqual(changed.status_code, 200, changed.text)
        edge = changed.json()
        self.assertEqual(edge["id"], original["id"])
        self.assertEqual(edge["name"], original["name"])
        self.assertEqual(edge["expected_country"], "JP")
        self.assertEqual(edge["platform_revision"], 2)
        self.assertNotEqual(edge["external_id"], original["external_id"])
        self.assertIsNone(edge["account"])
        self.assertIsNone(edge["latest"])
        detached = self.detail(account["id"])
        self.assertIsNone(detached["account"]["last_signed_in_at"])
        self.assertEqual(detached["history"][0]["platform_kind"], "chrome")
        self.assertEqual(detached["history"][0]["id"], first["id"])

        denied = self.edit(edge, kind="chrome", external_id="oldchrome")
        self.assertEqual(denied.status_code, 409)
        switched_back = self.edit(edge, kind="chrome").json()
        self.assertEqual(switched_back["platform_revision"], 3)
        self.assertNotEqual(switched_back["external_id"], original["external_id"])

        # 旧账号再绑定相同台账时，当前平台只能使用第三代的新核验结果。
        self.start_binding(switched_back, account["email"])
        self.assertIsNone(self.env_detail(original["id"])["environment"]["latest"])
        self.queue_binding(switched_back)
        renewed = self.claim()
        self.assertEqual(renewed["environment_revision"], 3)
        self.assertEqual(renewed["browser"]["profile_id"], switched_back["external_id"])
        self.finish(renewed, country="Germany")
        summary = self.detail(account["id"])
        self.assertEqual(summary["account"]["latest"]["terms"]["terms_country_code"], "DE")
        self.assertEqual([row["environment_revision"] for row in summary["history"]], [3, 1])
        current = self.env_detail(original["id"])
        self.assertEqual([row["id"] for row in current["history"]], [renewed["id"]])
        older = self.client.get(f'/api/environments/{original["id"]}?platform_revision=1', headers=ADMIN).json()
        self.assertEqual([row["id"] for row in older["history"]], [first["id"]])

    def test_switch_refuses_pending_login_and_legacy_cannot_reclaim_selector(self):
        """等待登录确认时拒绝换平台。取消后旧标识仍不能由兼容导入重建。"""
        original = self.create(external_id="old-browser")
        self.start_binding(original)
        self.assertEqual(self.edit(original, kind="edge", detach_account=True).status_code, 409)
        cancelled = self.client.delete(f'/api/environments/{original["id"]}/pending-account', headers=ADMIN)
        self.assertEqual(cancelled.status_code, 204)
        self.assertEqual(self.edit(original, kind="edge").status_code, 200)
        legacy = self.client.post("/api/accounts/import", headers=ADMIN, json={"accounts": [
            test_api.account_input(51, browser_kind="chrome", browser_profile_id="OLD-BROWSER"),
        ]})
        self.assertEqual(legacy.status_code, 409)
        other = self.create("chrome", "unrelated")
        account = self.bind(other["id"])
        legacy_patch = self.client.patch(
            f'/api/accounts/{account["id"]}', headers=ADMIN, json={"browser_profile_id": "old-browser"},
        )
        self.assertEqual(legacy_patch.status_code, 409)

    def test_mobile_round_trip_keeps_old_ticket_and_observation_out_of_current_platform(self):
        """切回 Android 不会激活旧手机链接或显示上一个平台版本的观察。"""
        original = self.create("android", "first-phone")
        endpoint = f'/api/environments/{original["id"]}/mobile-ticket'
        ticket = self.client.post(endpoint, headers=ADMIN).json()["token"]
        old_phone = {"Authorization": f"Bearer {ticket}"}
        self.observation(original["id"], notes="第一代手机环境", exit_country="JP")
        switch = self.edit(original, kind="ios")
        self.assertEqual(switch.status_code, 200, switch.text)
        self.assertIsNone(switch.json()["latest_observation"])
        switched_back = self.edit(switch.json(), kind="android")
        self.assertEqual(switched_back.status_code, 200, switched_back.text)
        self.assertEqual(switched_back.json()["platform_revision"], 3)
        self.assertEqual(self.client.get("/api/mobile/session", headers=old_phone).status_code, 409)
        self.assertEqual(self.env_detail(original["id"])["observations"], [])
        archived = self.client.get(f'/api/environments/{original["id"]}?platform_revision=1', headers=ADMIN).json()
        self.assertEqual(archived["observations"][0]["notes"], "第一代手机环境")

    def test_current_route_has_no_old_network_and_history_retains_previous_measurement(self):
        """新平台状态清空旧出口。已测过的连接可在旧版本历史中回查。"""
        env = self.create(connection_probe={"checked_at": now_utc().isoformat(), "exit_ip": "1.1.1.1", "exit_country": "AU"})
        self.assertEqual(env["network"]["exit_country"], "AU")
        res = self.edit(env, kind="edge")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIsNone(res.json()["network"])
        history = self.env_detail(env["id"])
        self.assertEqual(history["platforms"][1]["archived_network"]["exit_country"], "AU")

    def test_admin_email_backfill_keeps_worker_and_mobile_scopes_masked(self):
        """只有管理员可读完整邮箱。旧摘要台账可用相同邮箱原文补全。"""
        env = self.create()
        email = "pending-private@example.test"
        pending = self.start_binding(env, email)
        self.assertNotIn(email, str(pending))
        self.queue_binding(env)
        job = self.claim()
        self.assertNotIn(email, str(job))
        self.finish(job)
        admin_row = self.env_detail(env["id"])["environment"]["account"]
        self.assertEqual(admin_row["email"], email)
        self.assertNotEqual(admin_row["email_masked"], email)
        self.assertEqual(self.client.get("/api/environments", headers=WORKER).status_code, 401)

        with self.database.write() as session:
            session.get(Account, admin_row["id"]).email = None
        old = self.detail(admin_row["id"])
        self.assertIsNone(old["account"]["email"])
        wrong = self.client.patch(
            f'/api/accounts/{admin_row["id"]}', headers=ADMIN, json={"email": "different@example.test"},
        )
        self.assertEqual(wrong.status_code, 409)
        self.assertIsNone(self.detail(admin_row["id"])["account"]["email"])
        response = self.client.patch(f'/api/accounts/{admin_row["id"]}', headers=ADMIN, json={"email": email.upper()})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["email"], email.upper())
        self.assertEqual(response.json()["last_signed_in_at"], old["account"]["last_signed_in_at"])
