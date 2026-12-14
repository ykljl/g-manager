"""验证环境先建档、账号重新绑定、人工观察、实际浏览器出口和旧数据升级。"""

from datetime import timedelta  # Python 标准库：制造可区分的旧版核验审计时间。
from os import environ  # Python 标准库：为迁移临时指定测试数据库地址。
from pathlib import Path  # Python 标准库：将独立测试资产放在项目 D 盘。
from tempfile import TemporaryDirectory  # Python 标准库：清理每次运行的测试数据库。
from unittest import TestCase  # Python 标准库：以单元测试验证 API 路径。
from unittest.mock import patch  # Python 标准库：隔离测试使用的数据库环境变量。

from alembic import command  # Alembic：调用真实数据库迁移入口。
from alembic.config import Config  # Alembic：加载本项目迁移路径。
from sqlalchemy import MetaData, Table, create_engine, select  # SQLAlchemy：按旧版数据库表播种测试数据。

from server.database import now_utc  # 项目模块：构造统一 UTC 时间。
from server.models import CheckRun, PendingAccountBinding  # 项目模块：验证临时数据和租约确实已经清理。
from server.records import digest  # 项目模块：生成符合旧版规则的测试邮箱摘要。
import test_api  # 同目录测试模块：复用已经隔离的 ASGI 客户端和测试回执。

ADMIN = test_api.ADMIN
WORKER = test_api.COLLECTOR


class EnvironmentTests(TestCase):
    """用和管理网页相同的接口验证端点台账。"""

    setUp = test_api.ServiceTests.setUp
    claim = test_api.ServiceTests.claim
    finish = test_api.ServiceTests.finish
    detail = test_api.ServiceTests.detail
    refresh = test_api.ServiceTests.refresh

    def create(self, kind="chrome", external_id="test-profile", **kwargs):
        """登记独立环境，返回实际 API 的新记录。"""
        response = self.client.post(
            "/api/environments", headers=ADMIN,
            json={"name": "核验环境", "kind": kind, "external_id": external_id, **kwargs},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def bind(self, environment_id, number=1, **overrides):
        """使用旧版台账入口准备历史账号，以便验证它们仍可读取。"""
        environment = self.env_detail(environment_id)["environment"]
        result = self.client.post(
            "/api/accounts", headers=ADMIN,
            json={
                "code": f"ENV-{number}", "name": f"测试样本 {number}",
                "email": f"environment{number}@example.test", "account_type": "personal",
                "browser_kind": environment["kind"], "browser_profile_id": environment["external_id"], **overrides,
            },
        )
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def start_binding(self, environment, email="pending@example.test", **data):
        """从当前桌面流程创建暂存资料，返回等待登录的状态。"""
        result = self.client.post(f"/api/environments/{environment['id']}/pending-account", headers=ADMIN,
                                  json={"email": email, **data})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def queue_binding(self, environment):
        """模拟管理员已完成浏览器登录操作，再让采集端比较账号身份。"""
        result = self.client.post(f"/api/environments/{environment['id']}/check", headers=ADMIN)
        self.assertEqual(result.status_code, 202, result.text)
        return result.json()

    def listed_accounts(self):
        """获取账号列表，以便区分已保存的账号与待验证资料。"""
        return self.client.get("/api/accounts", headers=ADMIN).json()["accounts"]

    def observation(self, environment_id, **kwargs):
        """模拟手机手动填写的独立观察数据。"""
        response = self.client.post(
            f"/api/environments/{environment_id}/observation", headers=ADMIN,
            json={"observed_at": now_utc().isoformat(), **kwargs},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def env_detail(self, environment_id):
        """读取环境详情并验证不会误用账号历史。"""
        response = self.client.get(f"/api/environments/{environment_id}", headers=ADMIN)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_bind_without_manual_identifier_and_edit_tags(self):
        """用精简表单登记账号，编号按新增顺序分配，编辑时保留原序号及绑定。"""
        first = self.create(external_id="legacy-code")
        second = self.create(external_id="auto-first")
        third = self.create(external_id="auto-second")

        legacy = self.bind(first["id"], code="GM-AUTO-000002", name="旧台账", email="legacy@example.test")
        self.assertEqual(legacy["tags"], [])
        self.start_binding(second, "simplified@example.test", notes="仅作备注",
                           tags=[" Work ", "work", "自用", "Cafe\u0301", "Café"])
        self.queue_binding(second)
        self.finish(self.claim())
        row = self.env_detail(second["id"])["environment"]["account"]
        self.assertEqual(row["sequence"], legacy["sequence"] + 1)
        self.assertNotEqual(row["code"], legacy["code"])
        self.assertEqual(row["tags"], ["Work", "自用", "Café"])
        self.assertEqual(row["notes"], "仅作备注")
        self.assertEqual(row["account_type"], "unknown")
        self.assertNotEqual(row["email_masked"], "simplified@example.test")
        self.assertEqual(row["environment_name"], second["name"])
        self.start_binding(third, "second@example.test")
        self.queue_binding(third)
        self.finish(self.claim())
        another = self.env_detail(third["id"])["environment"]["account"]
        values = self.listed_accounts()
        self.assertEqual([item["sequence"] for item in values],
                         [legacy["sequence"], row["sequence"], another["sequence"]])

        endpoint = f"/api/accounts/{row['id']}"
        changed = self.client.patch(endpoint, headers=ADMIN, json={"notes": "新备注", "tags": ["临时", "常用"]})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["sequence"], row["sequence"])
        self.assertEqual(changed.json()["environment_id"], second["id"])
        self.assertEqual(self.env_detail(second["id"])["environment"]["account"]["tags"], ["临时", "常用"])
        changed = self.client.patch(endpoint, headers=ADMIN, json={"tags": []})
        self.assertEqual(changed.json()["tags"], [])
        for invalid in (None, ["\n"], ["a" * 33], [str(i) for i in range(13)]):
            result = self.client.patch(endpoint, headers=ADMIN, json={"tags": invalid})
            self.assertEqual(result.status_code, 422)

    def test_pending_binding_visible_only_in_environment_until_verified(self):
        """确认登录前，仅以临时状态显示。确认后，同一次结果成为正式账号的首条记录。"""
        environment = self.create()
        pending = self.start_binding(environment, tags=["工作"])
        self.assertEqual(pending["status"], "awaiting_login")
        self.assertEqual(self.start_binding(environment, tags=["工作"]), pending)
        self.assertIsNone(self.claim())
        self.assertEqual(self.listed_accounts(), [])
        payload = self.env_detail(environment["id"])["environment"]
        self.assertIsNone(payload["account"])
        self.assertEqual(payload["pending_account"], pending)
        self.assertNotIn("pending@example.test", str(payload))
        created = self.queue_binding(environment)
        self.assertEqual(created, self.queue_binding(environment))
        self.assertEqual(created["queued"], [{"id": pending["run_id"], "account_id": None, "status": "queued"}])
        payload = self.env_detail(environment["id"])["environment"]
        self.assertEqual(payload["pending_account"]["status"], "queued")
        self.assertEqual(payload["active_run"]["id"], pending["run_id"])
        job = self.claim()
        self.assertIsNone(job["account_id"])
        self.assertEqual(job["email_digest"], digest("pending@example.test"))
        self.assertIsNone(self.claim())
        payload = self.client.get("/api/environments", headers=ADMIN).json()["environments"][0]
        self.assertIsNone(payload["account"])
        self.assertEqual(payload["pending_account"]["status"], "running")
        self.assertEqual(self.listed_accounts(), [])
        body, receipt = self.finish(job)
        replay = self.client.post(f"/api/collector/jobs/{job['id']}/complete", headers=WORKER, json=body)
        self.assertEqual(replay.json(), receipt)
        detail = self.env_detail(environment["id"])
        self.assertIsNone(detail["environment"]["pending_account"])
        self.assertIsNone(detail["environment"]["binding_failure"])
        self.assertIsNotNone(detail["environment"]["account"]["last_signed_in_at"])
        self.assertEqual(detail["history"][0]["id"], pending["run_id"])
        self.assertEqual(len(self.listed_accounts()), 1)

    def test_binding_discards_mismatch_incomplete_login_and_browser_rejection(self):
        """失败提交仅留原因，重放与重试均不能把失败状态保存为账号。"""
        environment = self.create()
        for reason in ("account_mismatch", "browser_sign_in_unsupported", "login_unverified", "stale"):
            with self.subTest(reason=reason):
                self.start_binding(environment)
                self.queue_binding(environment)
                job = self.claim()
                if reason == "stale":
                    body, receipt = self.finish(job, terms={
                        "checked_at": (now_utc() - timedelta(hours=2)).isoformat(), "signed_in_verified": True,
                        "terms_url": test_api.TERMS_URL,
                    })
                elif reason == "login_unverified":
                    body, receipt = self.finish(job, verified=False)
                else:
                    body, receipt = self.finish(job, status="blocked", reason_code=reason, terms=None, search=None)
                expected = "login_unverified" if reason == "stale" else reason
                self.assertIn(receipt["status"], {"blocked", "failed"})
                detail = self.env_detail(environment["id"])
                self.assertEqual(detail["environment"]["binding_failure"]["reason_code"], expected)
                self.assertIsNone(detail["environment"]["pending_account"])
                self.assertIsNone(detail["environment"]["account"])
                self.assertEqual(detail["history"], [])
                self.assertEqual(self.listed_accounts(), [])
                repeated = self.client.post(f"/api/collector/jobs/{job['id']}/complete", headers=WORKER, json=body)
                self.assertEqual(repeated.json(), receipt)
                with self.database.read() as session:
                    self.assertIsNone(session.get(PendingAccountBinding, environment["id"]))
                    self.assertEqual(session.get(CheckRun, job["id"]).email_digest, "")

    def test_cancel_and_expire_binding_discard_unclaimable_attempts(self):
        """关闭待登录表单、取消已认领任务和超时均使新账号无法被添加。"""
        environment = self.create()
        path = f"/api/environments/{environment['id']}/pending-account"
        for phase in ("awaiting_login", "queued", "running"):
            with self.subTest(phase=phase):
                pending = self.start_binding(environment)
                if phase != "awaiting_login":
                    self.queue_binding(environment)
                job = self.claim() if phase == "running" else None
                self.assertEqual(self.client.delete(path, headers=ADMIN).status_code, 204)
                self.assertIsNone(self.claim())
                self.assertIsNone(self.env_detail(environment["id"])["environment"]["pending_account"])
                if job:
                    late = self.client.post(f"/api/collector/jobs/{job['id']}/complete", headers=WORKER,
                                            json={"lease_token": job["lease_token"], "status": "completed"})
                    self.assertEqual(late.status_code, 404, late.text)
                with self.database.read() as session:
                    self.assertEqual(session.get(CheckRun, pending["run_id"]).status, "cancelled")
        for phase in ("awaiting_login", "queued", "running"):
            with self.subTest(phase=phase):
                pending = self.start_binding(environment)
                if phase != "awaiting_login":
                    self.queue_binding(environment)
                job = self.claim() if phase == "running" else None
                with self.database.write() as session:
                    expired_at = now_utc() - timedelta(seconds=1)
                    if job:
                        session.get(CheckRun, job["id"]).lease_expires_at = expired_at
                    else:
                        session.get(PendingAccountBinding, environment["id"]).expires_at = expired_at
                row = self.env_detail(environment["id"])["environment"]
                self.assertIsNone(row["pending_account"])
                self.assertEqual(row["binding_failure"]["reason_code"], "collector_timeout" if job else "binding_expired")
                if job:
                    late = self.client.post(f"/api/collector/jobs/{job['id']}/complete", headers=WORKER,
                                            json={"lease_token": job["lease_token"], "status": "completed"})
                    self.assertEqual(late.status_code, 409, late.text)
                self.assertIsNone(self.claim())
                with self.database.read() as session:
                    self.assertIsNone(session.get(PendingAccountBinding, environment["id"]))
                    self.assertEqual(session.get(CheckRun, pending["run_id"]).email_digest, "")
        self.assertEqual(self.listed_accounts(), [])

    def test_old_environment_binding_paths_cannot_create_unverified_accounts(self):
        """旧表单不能跳过验证，手机仍可独立保存人工观察。"""
        for environment in (self.create(), self.create("ios", "manual-only")):
            path = f"/api/environments/{environment['id']}"
            denied = self.client.post(path + "/account", headers=ADMIN, json={"email": "bypass@example.test"})
            self.assertEqual(denied.status_code, 409, denied.text)
        denied = self.client.post(path + "/pending-account", headers=ADMIN, json={"email": "bypass@example.test"})
        self.assertEqual(denied.status_code, 409, denied.text)
        observation = self.observation(environment["id"], terms_country_original="Japan")
        self.assertFalse(observation["terms_signed_in_verified"])
        self.assertEqual(self.listed_accounts(), [])

    def test_verified_binding_reattaches_existing_detached_account(self):
        """先验证新环境再复用旧账号，保留编号、已有标签和历史证据。"""
        old = self.create()
        new = self.create("edge", "relocated-profile")
        self.start_binding(old, notes="原有备注", tags=["原有标签"])
        self.queue_binding(old)
        self.finish(self.claim())
        account = self.listed_accounts()[0]
        new_path = f"/api/environments/{new['id']}"
        denied = self.client.post(new_path + "/account", headers=ADMIN, json={"account_id": account["id"]})
        self.assertEqual(denied.status_code, 409, denied.text)
        duplicate = self.client.post(new_path + "/pending-account", headers=ADMIN, json={"email": "pending@example.test"})
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        self.assertEqual(self.client.delete(f"/api/environments/{old['id']}/account", headers=ADMIN).status_code, 204)
        self.start_binding(new)
        self.assertIsNone(self.env_detail(new["id"])["environment"]["account"])
        self.queue_binding(new)
        self.finish(self.claim())
        current = self.listed_accounts()[0]
        self.assertEqual(current["id"], account["id"])
        self.assertEqual(current["tags"], ["原有标签"])
        self.assertEqual(current["notes"], "原有备注")
        self.assertEqual(current["environment_id"], new["id"])
        self.assertEqual({run["environment_id"] for run in self.detail(current["id"])["history"]}, {old["id"], new["id"]})

    def test_exit_ip_settings_and_legacy_system_default(self):
        """自动、手动和旧版系统默认设置均可通过真实 API 持久化。"""
        options = {"timezone": "exit-ip", "interface_language": "", "page_languages": "exit-ip"}
        row = self.create(options=options)
        self.assertEqual(row["options"], options)
        projection = self.client.get("/api/collector/environments", headers=WORKER).json()["environments"]
        self.assertEqual(projection[0]["options"], options)
        mixed = self.client.patch(f"/api/environments/{row['id']}", headers=ADMIN,
                                  json={"options": {"page_languages": "exit-ip,ja-JP"}})
        self.assertEqual(mixed.status_code, 422)

    def test_connection_probe_follows_only_the_saved_desktop_route(self):
        """新建保存成功的代理出口，修改台账端点后旧结果失效。"""
        endpoint = {"host": "proxy.example.test", "port": 1080, "protocol": "socks5"}
        proxy = self.client.post("/api/proxies", headers=ADMIN, json={"name": "线路测试", **endpoint}).json()
        probe = {"checked_at": now_utc().isoformat(), "exit_ip": "8.8.4.4", "exit_country": "TR", "endpoint": endpoint}
        row = self.create(proxy_id=proxy["id"], connection_probe=probe)
        self.assertEqual(row["network"]["source"], "proxy_test")
        self.assertEqual(row["network"]["exit_country"], "TR")
        path = f"/api/environments/{row['id']}"
        rename = self.client.patch(path, headers=ADMIN, json={"name": "只改名称"})
        self.assertEqual(rename.json()["network"]["source"], "proxy_test")
        changed = self.client.patch(f"/api/proxies/{proxy['id']}", headers=ADMIN,
                                    json={"name": "线路测试", **endpoint, "port": 1081})
        self.assertEqual(changed.status_code, 200)
        stale = self.client.patch(path, headers=ADMIN, json={"name": "不应提交", "connection_probe": probe})
        self.assertEqual(stale.status_code, 409)
        current = self.env_detail(row["id"])["environment"]
        self.assertEqual(current["name"], "只改名称")
        self.assertIsNone(current["network"])
        direct = self.client.patch(path, headers=ADMIN, json={"proxy_id": None, "connection_probe": {**probe, "endpoint": None}})
        self.assertEqual(direct.json()["network"]["source"], "direct_test")

    def test_row_probe_updates_only_the_selected_exit(self):
        """以已登录环境测试代理，复查另一个共享端点、配置时间和既有核验结果。"""
        endpoint = {"host": "proxy.example.test", "port": 1080, "protocol": "socks5"}
        proxy = self.client.post("/api/proxies", headers=ADMIN, json={"name": "共享线路", **endpoint}).json()
        first = self.create(proxy_id=proxy["id"])
        other = self.create("edge", "other-profile", proxy_id=proxy["id"])
        self.bind(first["id"])
        self.queue_binding(first)
        self.finish(self.claim())
        before = self.env_detail(first["id"])["environment"]
        path = f"/api/environments/{first['id']}/connection-probe"
        probe = {
            "configuration_at": before["updated_at"], "proxy_id": proxy["id"], "endpoint": endpoint,
            "checked_at": now_utc().isoformat(), "exit_ip": "8.8.4.4", "exit_country": "JP",
        }
        self.assertEqual(self.client.post(path, headers=WORKER, json=probe).status_code, 401)
        for changed in ({"proxy_id": None}, {"endpoint": None}, {"endpoint": {**endpoint, "port": 1081}}):
            with self.subTest(changed=changed):
                self.assertEqual(self.client.post(path, headers=ADMIN, json={**probe, **changed}).status_code, 409)
        result = self.client.post(path, headers=ADMIN, json=probe)
        self.assertEqual(result.status_code, 200, result.text)
        row = result.json()
        self.assertEqual(row["network"]["source"], "proxy_test")
        self.assertEqual(row["network"]["exit_country"], "JP")
        for field in ("updated_at", "status", "latest"):
            self.assertEqual(row[field], before[field])
        self.assertEqual(
            {k: v for k, v in row["account"].items() if k != "proxy"},
            {k: v for k, v in before["account"].items() if k != "proxy"},
        )
        self.assertEqual(row["account"]["proxy"]["last_result"]["exit_ip"], "8.8.4.4")
        self.assertEqual(row["account"]["proxy"]["last_result"]["exit_country"], "JP")
        self.assertEqual(row["account"]["proxy"]["status"], "available")
        self.assertEqual(self.env_detail(first["id"])["environment"]["network"], row["network"])
        self.assertIsNone(self.env_detail(other["id"])["environment"]["network"])

    def test_row_probe_discards_stale_results_and_rejects_mobile(self):
        """模拟旧请求晚到、客户端时钟异常、用户中途编辑及手机误用桌面试连。"""
        row = self.create("edge")
        base = f"/api/environments/{row['id']}"
        path = base + "/connection-probe"
        now = now_utc()
        probe = {
            "configuration_at": row["updated_at"], "proxy_id": None, "endpoint": None,
            "checked_at": now.isoformat(), "exit_ip": "8.8.4.4", "exit_country": "JP",
        }
        self.assertEqual(self.client.post(path, headers=ADMIN, json=probe).json()["network"]["source"], "direct_test")
        for minutes, expected in ((-6, 422), (6, 422), (-1, 409), (0, 409)):
            with self.subTest(minutes=minutes):
                changed = {**probe, "checked_at": (now + timedelta(minutes=minutes)).isoformat(), "exit_country": "TR"}
                self.assertEqual(self.client.post(path, headers=ADMIN, json=changed).status_code, expected)
        self.client.patch(base, headers=ADMIN, json={"name": "配置已修改"})
        late = {**probe, "checked_at": now_utc().isoformat(), "exit_country": "TR"}
        self.assertEqual(self.client.post(path, headers=ADMIN, json=late).status_code, 409)
        self.assertEqual(self.env_detail(row["id"])["environment"]["network"]["exit_country"], "JP")
        mobile = self.create("android", "mobile-profile")
        result = self.client.post(
            f"/api/environments/{mobile['id']}/connection-probe", headers=ADMIN,
            json={**probe, "configuration_at": mobile["updated_at"]},
        )
        self.assertEqual(result.status_code, 422)
        self.assertIsNone(self.env_detail(mobile["id"])["environment"]["network"])

    def test_windows_connection_probe_does_not_count_as_mobile_observation(self):
        """手机环境仅能提供由设备取得的出口证据。"""
        response = self.client.post("/api/environments", headers=ADMIN, json={
            "name": "手机", "kind": "ios", "external_id": "device-probe-qa",
            "connection_probe": {"checked_at": now_utc().isoformat(), "exit_ip": "8.8.4.4", "exit_country": "JP"},
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/environments", headers=ADMIN).json()["environments"], [])

    def test_registers_an_environment_before_account_and_requires_binding_for_checks(self):
        """Chrome、安卓和 iPhone 都能先登记，重复环境标识与无账号核验被拒绝。"""
        chrome = self.create()
        android = self.create("android", "device-1")
        ios = self.create("ios", "device-2")
        self.assertIsNone(chrome["account"])
        self.assertEqual(chrome["status"], "unchecked")
        result = self.client.get("/api/environments", headers=ADMIN).json()["environments"]
        self.assertEqual({row["id"] for row in result}, {chrome["id"], android["id"], ios["id"]})
        duplicate = self.client.post(
            "/api/environments", headers=ADMIN,
            json={"name": "重复", "kind": "chrome", "external_id": "test-profile"},
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(self.client.post(f'/api/environments/{chrome["id"]}/check', headers=ADMIN).status_code, 409)
        mobile_account = self.bind(ios["id"])
        queued = self.client.post(
            "/api/checks", headers=ADMIN, json={"account_ids": [mobile_account["id"]]},
        )
        self.assertEqual(queued.status_code, 409)
        self.assertIsNone(self.claim())

    def test_rebind_preserves_account_history_without_mixing_environment_health(self):
        """重新绑定后旧 Chrome 检测仍在账号历史，新环境显示尚未检测。"""
        old = self.create()
        new = self.create("edge", "another-profile")
        account = self.bind(old["id"])
        run = self.client.post(f'/api/environments/{old["id"]}/check', headers=ADMIN)
        self.assertEqual(run.status_code, 202, run.text)
        denied = self.client.delete(f'/api/environments/{old["id"]}/account', headers=ADMIN)
        self.assertEqual(denied.status_code, 409)
        job = self.claim()
        self.assertEqual(job["environment_id"], old["id"])
        self.finish(job)
        self.assertEqual(self.env_detail(old["id"])["history"][0]["environment_id"], old["id"])
        rebind = self.client.patch(
            f'/api/accounts/{account["id"]}', headers=ADMIN, json={"environment_id": new["id"]},
        )
        self.assertEqual(rebind.status_code, 200, rebind.text)
        self.assertIsNone(self.env_detail(old["id"])["environment"]["account"])
        self.assertEqual(self.env_detail(new["id"])["history"], [])
        self.assertIsNone(rebind.json()["latest"])
        self.assertEqual(self.detail(account["id"])["history"][0]["environment_id"], old["id"])
        detached = self.client.delete(f'/api/environments/{new["id"]}/account', headers=ADMIN)
        self.assertEqual(detached.status_code, 204)
        self.assertIsNone(self.detail(account["id"])["account"]["environment_id"])

    def test_mobile_observation_is_manual_and_scoped_to_account_identity(self):
        """未绑定、旧账号、新账号以及更换邮箱后的人工记录各自隔离。"""
        mobile = self.create("android", "phone-isolated", expected_country="JP")
        self.observation(mobile["id"], notes="未登录时完成设备设置")
        first = self.bind(mobile["id"])
        info = self.env_detail(mobile["id"])
        self.assertEqual(info["observations"], [])
        observation = self.observation(
            mobile["id"], search_location="Tillamook, Oregon",
            search_source_original="Based on your past activity", terms_country_original="日本",
            terms_effective_date="2024-05-22",
        )
        self.assertEqual(observation["source"], "device_manual")
        self.assertEqual(observation["search_country"], "US")
        self.assertIsNone(observation["exit_country"])
        self.assertFalse(observation["terms_signed_in_verified"])
        self.assertEqual(self.detail(first["id"])["history"], [])
        self.assertTrue(all(item["status"] == "unknown" for item in self.detail(first["id"])["account"]["products"]))
        no_longer_bound = self.client.delete(f'/api/environments/{mobile["id"]}/account', headers=ADMIN)
        self.assertEqual(no_longer_bound.status_code, 204)
        self.assertEqual(self.env_detail(mobile["id"])["observations"][0]["notes"], "未登录时完成设备设置")
        other = self.bind(mobile["id"], number=2)
        self.assertEqual(self.env_detail(mobile["id"])["observations"], [])
        self.observation(mobile["id"], exit_country="SG")
        changed = self.client.patch(
            f'/api/accounts/{other["id"]}', headers=ADMIN, json={"email": "new-address@example.test"},
        )
        self.assertEqual(changed.status_code, 200)
        self.assertIsNone(self.env_detail(mobile["id"])["environment"]["latest_observation"])

    def test_browser_egress_proxy_and_google_signals_stay_independent(self):
        """同一台账中的代理探测和浏览器测量相异时也保留各自原始地区。"""
        self.refresh()
        response = self.client.post(
            "/api/proxies", headers=ADMIN,
            json={"name": "设置代理", "expected_country": "DE", "host": "proxy.example.test", "port": 8080, "protocol": "http"},
        )
        self.assertEqual(response.status_code, 201)
        proxy_id = response.json()["id"]
        environment = self.create(proxy_id=proxy_id, expected_country="JP")
        target = "/api/collector/environments/chrome/test-profile"
        self.assertEqual(self.client.get(target, headers=ADMIN).status_code, 401)
        preflight = self.client.get(target, headers=WORKER).json()["environment"]
        self.assertEqual(preflight["proxy"]["id"], proxy_id)
        self.assertNotIn("account", preflight)
        account = self.bind(environment["id"])
        self.assertEqual(account["proxy_id"], proxy_id)
        queued = self.client.post(f'/api/environments/{environment["id"]}/check', headers=ADMIN)
        self.assertEqual(queued.status_code, 202)
        when = now_utc().isoformat()
        self.finish(
            self.claim(),
            proxy={"http_ok": True, "tcp_ok": True, "dns_ok": True, "exit_ip": "1.1.1.1",
                   "exit_country": "DE", "checked_at": when},
            browser_network={"http_ok": True, "exit_ip": "8.8.8.8", "exit_country": "GB", "checked_at": when},
        )
        run = self.env_detail(environment["id"])["history"][0]
        self.assertEqual(run["proxy"]["exit_country"], "DE")
        self.assertEqual(run["browser_network"]["exit_country"], "GB")
        self.assertFalse(run["browser_network"]["exit_matches_proxy"])
        self.assertEqual(run["search"]["estimated_country"], "US")
        self.assertEqual(run["terms"]["terms_country_code"], "JP")
        self.assertTrue(all(item["level"] == "yellow" and item["source_url"] for item in run["indicators"]
                            if "浏览器" in item["label"]))
        self.assertTrue(all(item["status"] == "supported" for item in run["products"]))

    def test_environments_browsers_route_precedes_environment_detail(self):
        """静态路径 /api/environments/browsers 优先于 /{environment_id} 匹配，不会返回 422。"""
        response = self.client.get("/api/environments/browsers", headers=ADMIN)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("runtimes", response.json())


    def test_unproxied_browser_can_keep_google_results_when_egress_lookup_fails(self):
        """Google 已验证结果可以与直接联网时的诊断失败独立落库。"""
        environment = self.create()
        self.bind(environment["id"])
        self.assertEqual(self.client.post(f'/api/environments/{environment["id"]}/check', headers=ADMIN).status_code, 202)
        _, result = self.finish(
            self.claim(), status="partial", reason_code="browser_network_unverified",
            browser_network={"http_ok": False, "checked_at": now_utc().isoformat()},
        )
        self.assertEqual(result["status"], "partial")
        run = self.env_detail(environment["id"])["history"][0]
        self.assertEqual(run["terms"]["terms_country_code"], "JP")
        self.assertIsNone(run["browser_network"]["exit_country"])

    def test_environment_proxy_cannot_be_deleted_while_env_is_unbound(self):
        """代理跟随环境，归档代理前应先移除没有账号的环境绑定。"""
        proxy = self.client.post(
            "/api/proxies", headers=ADMIN,
            json={"name": "绑定到环境", "expected_country": "JP", "host": "proxy.example.test", "port": 80, "protocol": "http"},
        ).json()
        env = self.create(proxy_id=proxy["id"])
        self.assertEqual(self.client.delete(f'/api/proxies/{proxy["id"]}', headers=ADMIN).status_code, 409)
        changed = self.client.patch(f'/api/environments/{env["id"]}', headers=ADMIN, json={"proxy_id": None})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertIsNone(changed.json()["proxy"])
        self.assertEqual(self.client.delete(f'/api/proxies/{proxy["id"]}', headers=ADMIN).status_code, 204)


def migrate_seeded_database(url: str) -> None:
    """把空测试数据库升级到 0001，按旧字段插入绑定、审计和历史，再验证真实升级。"""
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    metadata = MetaData()
    engine = create_engine(url, hide_parameters=True)
    checked_at = now_utc() - timedelta(hours=1)
    email = digest("legacy@example.test")
    try:
        with patch.dict(environ, {"GM_DATABASE_URL": url}):
            command.upgrade(config, "0001")
            with engine.begin() as cx:
                profiles = Table("browser_profiles", metadata, autoload_with=cx)
                proxies = Table("proxy_profiles", metadata, autoload_with=cx)
                accounts = Table("accounts", metadata, autoload_with=cx)
                runs = Table("region_check_runs", metadata, autoload_with=cx)
                logs = Table("audit_logs", metadata, autoload_with=cx)
                profile_id = cx.execute(profiles.insert().values(
                    kind="chrome", external_id="Legacy Windows profile", options={},
                )).inserted_primary_key[0]
                proxy_id = cx.execute(proxies.insert().values(
                    name="旧代理", expected_country="JP", host="proxy.example.test", port=8080,
                    protocol="http", provider="测试供应商",
                )).inserted_primary_key[0]
                account_id = cx.execute(accounts.insert().values(
                    code="LEGACY", name="迁移样本", email_digest=email, email_masked="l***@example.test",
                    account_type="personal", group_name="", notes="", browser_profile_id=profile_id,
                    proxy_id=proxy_id, weekly_enabled=False, created_at=checked_at - timedelta(days=1),
                    last_checked_at=checked_at + timedelta(minutes=20),
                )).inserted_primary_key[0]
                run_params = {"account_id": account_id, "proxy_id": proxy_id, "status": "completed",
                              "email_digest": email, "trigger": "manual"}
                old_check_at = checked_at - timedelta(minutes=10)
                cx.execute(runs.insert().values(**run_params, created_at=old_check_at, completed_at=old_check_at))
                cx.execute(logs.insert().values(
                    actor="admin", action="account_update", entity="account", entity_id=str(account_id),
                    created_at=checked_at,
                ))
                cx.execute(runs.insert().values(
                    **run_params, created_at=checked_at + timedelta(minutes=10),
                    completed_at=checked_at + timedelta(minutes=20),
                ))
            command.upgrade(config, "head")
            command.check(config)
        with engine.connect() as cx:
            latest_meta = MetaData()
            latest_profiles = Table("browser_profiles", latest_meta, autoload_with=cx)
            latest_runs = Table("region_check_runs", latest_meta, autoload_with=cx)
            latest_accounts = Table("accounts", latest_meta, autoload_with=cx)
            platforms = Table("environment_platforms", latest_meta, autoload_with=cx)
            platform = cx.execute(select(platforms).where(platforms.c.environment_id == profile_id)).mappings().one()
            assert platform["revision"] == 1 and platform["external_id"] == "Legacy Windows profile"
            assert cx.execute(select(latest_runs.c.environment_revision).order_by(latest_runs.c.id)).scalars().all() == [None, 1]
            assert cx.execute(select(latest_accounts.c.email).where(latest_accounts.c.id == account_id)).scalar_one() is None
            profile = cx.execute(select(latest_profiles).where(latest_profiles.c.id == profile_id)).mappings().one()
            assert profile["name"] == "Legacy Windows profile"
            assert profile["proxy_id"] == proxy_id
            assert profile["expected_country"] == "JP"
            assert cx.execute(select(latest_runs.c.environment_id).order_by(latest_runs.c.id)).scalars().all() == [None, profile_id]
            assert cx.execute(select(latest_accounts.c.browser_profile_id).where(latest_accounts.c.id == account_id)).scalar_one() == profile_id
            assert cx.execute(select(latest_accounts.c.tags).where(latest_accounts.c.id == account_id)).scalar_one() == []
    finally:
        engine.dispose()


class EnvironmentMigrationTests(TestCase):
    """回归桌面现用数据库 0001 -> 0002 的原位升级路径。"""

    def test_existing_profile_proxy_and_history_are_preserved(self):
        """回填已知环境，无法证明归属的旧历史仍存在。"""
        cache = Path(__file__).resolve().parents[2] / ".local" / "tmp"
        cache.mkdir(parents=True, exist_ok=True)
        directory = self.enterContext(TemporaryDirectory(dir=cache, prefix="environment-migration-"))
        db = (Path(directory) / "legacy.sqlite").as_posix()
        migrate_seeded_database(f"sqlite:///{db}")
