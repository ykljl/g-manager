"""自动保活养号：随机时段、排队、租约、完成统计与开关。"""

from datetime import UTC, datetime, time, timedelta  # 标准库：构造固定时刻的时段断言。
from pathlib import Path  # 标准库：为每条用例隔离数据库与缓存目录。
from random import Random  # 标准库：固定随机种子，便于断言时段边界。
from tempfile import TemporaryDirectory  # 标准库：用例结束后自动清理。
from unittest import TestCase  # 标准库：编写可直接运行的自动化测试。
from zoneinfo import ZoneInfo  # 标准库：按环境时区断言中午和晚上时段。

from fastapi.testclient import TestClient  # FastAPI：通过真实 ASGI 入口验证接口契约。

from server.auth import COOKIE  # 项目模块：管理员会话 Cookie 名称。
from server.config import Settings  # 项目模块：注入隔离配置。
from server.database import Base, now_utc  # 项目模块：建立测试表与统一时钟。
from server.main import create_app  # 项目模块：启动真实 API 路由。
from server.models import Account, BrowserProfile, CheckRun, WarmupSession  # 项目模块：构造保活与核验场景。
from server.passwords import hash_password  # 项目模块：生成管理员口令摘要。
from server.records import digest  # 项目模块：采集端比对登录身份所用的摘要。
from server.runs import claim_run, queue_runs  # 项目模块：验证核验队列与养号队列互斥。
from server.warmup import next_slot, plan_timezone, plan_with_defaults, schedule_next, schedule_warmup  # 项目模块：与生产相同的排程逻辑。

ADMIN = {"X-GM-Request": "1"}
COLLECTOR = {"Authorization": "Bearer tests_warmup_worker_6128970472138456"}
TEST_PASSWORD = "backend-test-password-4871"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def account_input(number: int = 1, **overrides) -> dict:
    """生成保留域名的模拟账号，不进行任何 Google 登录。"""
    return {
        "code": f"W-{number:02d}", "name": f"养号样本 {number:02d}", "email": f"warm{number}@example.test",
        "account_type": "personal", "group_name": "养号组", "browser_kind": "chrome",
        "browser_profile_id": f"WarmProfile {number}", **overrides,
    }


class WarmupTests(TestCase):
    """覆盖保活开关、随机时段、排队领取、完成统计与失效处理。"""

    def setUp(self):
        """为每条用例创建独立的数据库、截图目录和管理员会话。"""
        test_cache = Path(__file__).resolve().parents[2] / ".local" / "tmp"
        test_cache.mkdir(parents=True, exist_ok=True)
        files = self.enterContext(TemporaryDirectory(prefix="warmup-", dir=test_cache))
        root = Path(files)
        settings = Settings(
            database_url=f"sqlite:///{(root / 'test.sqlite').as_posix()}", evidence_dir=root / "evidence",
            admin_username="admin", admin_password_hash=hash_password(TEST_PASSWORD),
            collector_token=COLLECTOR["Authorization"].split()[1], run_scheduler=False,
        )
        self.app = create_app(settings)
        self.client = self.enterContext(TestClient(self.app, base_url="https://testserver"))
        self.database = self.app.state.database
        Base.metadata.create_all(self.database.engine)
        ADMIN["Cookie"] = COOKIE + "=" + self.app.state.admin_sessions.issue()

    def add(self, number: int = 1, **overrides) -> dict:
        """通过正常接口创建账号。"""
        response = self.client.post("/api/accounts", headers=ADMIN, json=account_input(number, **overrides))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def sign_in(self, account_id: int) -> None:
        """模拟已经完成一次 Google 登录核验。"""
        with self.database.write() as session:
            session.get(Account, account_id).last_signed_in_at = now_utc()

    def enable(self, account_id: int, **plan) -> dict:
        """开启保活并按需覆盖计划字段。"""
        payload = {"enabled": True}
        if plan:
            payload["plan"] = plan
        response = self.client.patch(f"/api/accounts/{account_id}/warmup", headers=ADMIN, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["account"]

    def due_now(self, account_id: int) -> None:
        """把下一次养号时间调到已经到点。"""
        with self.database.write() as session:
            session.get(Account, account_id).warmup_next_at = now_utc() - timedelta(minutes=1)

    def schedule(self) -> list[int]:
        """调用与调度器相同的排队逻辑。"""
        with self.database.write() as session:
            return schedule_warmup(session)

    def claim(self) -> dict | None:
        """以采集端身份领取一条养号任务。"""
        response = self.client.post("/api/collector/warmup/claim", headers=COLLECTOR, json={"worker_id": "warmup-pc"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["job"]

    def test_enable_requires_verified_login(self):
        """未完成登录核验时不能开启，核验后返回下一次随机时间。"""
        account = self.add()
        blocked = self.client.patch(f"/api/accounts/{account['id']}/warmup", headers=ADMIN, json={"enabled": True})
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.sign_in(account["id"])
        updated = self.enable(account["id"], windows=[{"start": "11:30", "end": "14:00"}])
        self.assertTrue(updated["warmup"]["enabled"])
        self.assertEqual(updated["warmup"]["state"], "idle")
        self.assertIsNotNone(updated["warmup"]["next_at"])
        self.assertEqual(updated["warmup"]["plan"]["windows"][0]["start"], "11:30")

    def test_next_slot_lands_inside_configured_window(self):
        """随机时间落在配置的时段内，跨过今天窗口后顺延到次日。"""
        plan = plan_with_defaults({"timezone": "Asia/Shanghai", "windows": [{"start": "11:30", "end": "14:00"}]})
        # 北京时间 11:00，仍在中午时段之前。
        now = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
        slot = next_slot(now, plan, SHANGHAI, rng=Random(7))
        local = slot.astimezone(SHANGHAI)
        self.assertGreater(slot, now)
        self.assertGreaterEqual(local.time(), time(11, 30))
        self.assertLessEqual(local.time(), time(14, 0))
        # 北京时间 15:00 已过当天时段，下一个时间必须是次日中午。
        later = next_slot(datetime(2026, 12, 12, 7, 0, tzinfo=UTC), plan, SHANGHAI, rng=Random(7))
        self.assertEqual(later.astimezone(SHANGHAI).date(), datetime(2026, 12, 13).date())

    def test_first_slot_uses_measured_zone_without_waiting_for_gap(self):
        """初次排程不增加冷却；仅本账号已有完成记录才按间隔推迟。"""
        identifier = self.add()["id"]
        now = datetime(2026, 12, 12, 3, 30, tzinfo=UTC)
        with self.database.write() as session:
            account = session.get(Account, identifier)
            account.warmup_plan = {"gap_minutes": 60, "windows": [{"start": "11:30", "end": "12:00"}]}
            profile = session.get(BrowserProfile, account.browser_profile_id)
            profile.browser_locale = {"timezone": "Asia/Shanghai"}
            for timezone in ["", "exit-ip"]:
                profile.options = {"timezone": timezone}
                schedule_next(session, account, now, rng=Random(7))
                self.assertTrue(now < account.warmup_next_at < now + timedelta(minutes=30))
            account.warmup_completed_at = now
            schedule_next(session, account, now, rng=Random(7))
            self.assertTrue(now + timedelta(days=1) <= account.warmup_next_at < now + timedelta(days=1, minutes=30))
            profile.options = {"timezone": "Asia/Tokyo"}
            self.assertEqual(plan_timezone({}, profile).key, "Asia/Tokyo")
            self.assertEqual(plan_timezone({"timezone": "Europe/Paris"}, profile).key, "Europe/Paris")
            profile.options = {}
            profile.browser_locale = None
            self.assertEqual(plan_timezone({}, profile).key, "UTC")

    def test_different_accounts_can_hold_overlapping_leases_with_independent_plans(self):
        """同一采集端可以同时持有不同环境的租约，各账号使用自己的计划。"""
        expected = {}
        for index, gap in enumerate((15, 720), 1):
            uid = self.add(index)["id"]
            expected[uid] = gap
            self.sign_in(uid)
            self.enable(uid, gap_minutes=gap)
            self.due_now(uid)
        self.assertEqual(len(self.schedule()), 2)
        jobs = [self.claim(), self.claim()]
        self.assertEqual({job["account_id"]: job["plan"]["gap_minutes"] for job in jobs}, expected)
        self.assertEqual(len({job["environment_id"] for job in jobs}), 2)
        self.assertEqual(self.schedule(), [])
        self.assertIsNone(self.claim())

    def test_claim_skips_busy_environment_in_both_queues(self):
        """核验优先于同环境排队的保活；执行中保活会阻止同环境核验，但不阻塞其他环境。"""
        first, second = [self.add(i)["id"] for i in (1, 2)]
        for uid in (first, second):
            self.sign_in(uid)
            self.enable(uid)
            self.due_now(uid)
            self.schedule()
        with self.database.write() as session:
            queue_runs(session, [session.get(Account, first)])
        job = self.claim()
        self.assertEqual(job["account_id"], second)
        self.assertIsNone(self.claim())
        with self.database.write() as session:
            self.assertEqual(claim_run(session, "test-pc")["account_id"], first)
            session.query(CheckRun).filter_by(account_id=first).one().status = "completed"
            session.flush()
            queue_runs(session, [session.get(Account, uid) for uid in (second, first)])
            self.assertEqual(claim_run(session, "test-pc")["account_id"], first)
            self.assertIsNone(claim_run(session, "test-pc"))
            session.get(WarmupSession, job["id"]).status = "completed"
            session.flush()
            self.assertEqual(claim_run(session, "test-pc")["account_id"], second)

    def test_stale_binding_cancelled_without_blocking_next_environment(self):
        """排队后绑定已失效时，取消旧任务并直接领取下一条。"""
        first, second = [self.add(i)["id"] for i in (1, 2)]
        for uid in (first, second):
            self.sign_in(uid)
            self.enable(uid)
            self.due_now(uid)
            self.schedule()
        with self.database.write() as session:
            session.get(Account, first).browser_profile_id = None
        self.assertEqual(self.claim()["account_id"], second)
        with self.database.read() as session:
            self.assertEqual(session.query(WarmupSession).filter_by(account_id=first).one().status, "cancelled")

    def test_scheduler_queues_claim_and_finish(self):
        """到点排队、采集端领取、提交观看结果后更新统计并重新排程。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        self.due_now(account["id"])
        queued = self.schedule()
        self.assertEqual(len(queued), 1)
        job = self.claim()
        self.assertIsNotNone(job)
        self.assertEqual(job["kind"], "warmup")
        self.assertEqual(job["account_id"], account["id"])
        self.assertEqual(job["email_digest"], digest(account["email"]))
        self.assertIn("lease_token", job)
        self.assertIn("watch_minutes", job["plan"])
        response = self.client.post(
            f"/api/collector/warmup/{job['id']}/complete", headers=COLLECTOR,
            json={
                "lease_token": job["lease_token"], "status": "completed", "watch_seconds": 640, "liked": True,
                "actions": [{"kind": "youtube_watch", "detail": "第 1 个视频", "seconds": 600}],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "completed")
        detail = self.client.get(f"/api/accounts/{account['id']}", headers=ADMIN).json()["account"]
        self.assertEqual(detail["warmup"]["sessions"], 1)
        self.assertEqual(detail["warmup"]["watch_minutes"], 10)
        self.assertEqual(detail["warmup"]["likes"], 1)
        self.assertEqual(detail["warmup"]["state"], "idle")
        self.assertIsNotNone(detail["warmup"]["next_at"])
        self.assertIsNone(self.claim())

    def test_expired_lease_fails_and_reschedules(self):
        """采集端失联时任务作废，账号回到待排程状态。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        self.due_now(account["id"])
        self.schedule()
        job = self.claim()
        with self.database.write() as session:
            session.get(WarmupSession, job["id"]).lease_expires_at = now_utc() - timedelta(minutes=1)
        self.schedule()
        with self.database.read() as session:
            row = session.get(WarmupSession, job["id"])
            self.assertEqual(row.status, "failed")
            self.assertEqual(row.reason_code, "collector_timeout")
            account = session.get(Account, account["id"])
            self.assertEqual(account.warmup_state, "idle")
            self.assertGreaterEqual(account.warmup_next_at, row.completed_at + timedelta(minutes=90))

    def test_disable_cancels_queued_session(self):
        """关闭保活会取消排队中的会话并清空下一次时间。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        self.due_now(account["id"])
        self.schedule()
        response = self.client.patch(f"/api/accounts/{account['id']}/warmup", headers=ADMIN, json={"enabled": False})
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()["account"]
        self.assertFalse(updated["warmup"]["enabled"])
        self.assertIsNone(updated["warmup"]["next_at"])
        with self.database.read() as session:
            statuses = [row.status for row in session.query(WarmupSession).all()]
        self.assertEqual(statuses, ["cancelled"])

    def test_claim_waits_for_running_check(self):
        """同一环境正在做地区核验时不领取养号任务。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        self.due_now(account["id"])
        self.schedule()
        with self.database.write() as session:
            environment = session.get(BrowserProfile, session.get(Account, account["id"]).browser_profile_id)
            session.add(CheckRun(
                account_id=account["id"], environment_id=environment.id, environment_revision=1,
                email_digest=session.get(Account, account["id"]).email_digest, status="running",
            ))
        self.assertIsNone(self.claim())
        with self.database.write() as session:
            for row in session.query(CheckRun).all():
                session.delete(row)
        self.assertIsNotNone(self.claim())

    def test_run_now_and_plan_validation(self):
        """手动立即养号只排队一次，非法计划被拒绝。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        first = self.client.post(f"/api/accounts/{account['id']}/warmup/run", headers=ADMIN)
        self.assertEqual(first.status_code, 202, first.text)
        self.assertFalse(first.json()["session"]["skipped"])
        second = self.client.post(f"/api/accounts/{account['id']}/warmup/run", headers=ADMIN)
        self.assertTrue(second.json()["session"]["skipped"])
        same = self.client.patch(
            f"/api/accounts/{account['id']}/warmup", headers=ADMIN,
            json={"enabled": True, "plan": {"windows": [{"start": "11:30", "end": "11:30"}]}},
        )
        self.assertEqual(same.status_code, 422)
        reversed_range = self.client.patch(
            f"/api/accounts/{account['id']}/warmup", headers=ADMIN,
            json={"enabled": True, "plan": {"watch_minutes": [30, 10]}},
        )
        self.assertEqual(reversed_range.status_code, 422)

    def test_heartbeat_updates_live_actions_and_sessions_endpoint(self):
        """养号心跳实时同步执行步骤，管理员接口可读取实时状态与历史记录。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        self.client.post(f"/api/accounts/{account['id']}/warmup/run", headers=ADMIN)
        job = self.claim()
        hb = self.client.post(
            f"/api/collector/warmup/{job['id']}/heartbeat", headers=COLLECTOR,
            json={
                "lease_token": job["lease_token"],
                "watch_seconds": 45,
                "actions": [{"kind": "youtube_watch", "detail": "正在静默播放第 1 个视频", "seconds": 45}],
            },
        )
        self.assertEqual(hb.status_code, 200, hb.text)
        sessions = self.client.get(f"/api/accounts/{account['id']}/warmup/sessions", headers=ADMIN)
        self.assertEqual(sessions.status_code, 200, sessions.text)
        items = sessions.json()["sessions"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "running")
        self.assertEqual(items[0]["worker_id"], "warmup-pc")
        self.assertEqual(items[0]["watch_seconds"], 45)
        self.assertEqual(items[0]["actions"][0]["detail"], "正在静默播放第 1 个视频")
        self.assertFalse(items[0]["has_preview"])

    def test_mute_audio_setting_and_live_preview_lifecycle(self):
        """养号计划保留静音开关，运行中心跳传回的 JPEG 画面在完成后自动清理。"""
        from base64 import b64encode

        account = self.add()
        self.sign_in(account["id"])
        updated = self.enable(account["id"], mute_audio=False)
        self.assertFalse(updated["warmup"]["plan"]["mute_audio"])
        self.client.post(f"/api/accounts/{account['id']}/warmup/run", headers=ADMIN)
        job = self.claim()
        self.assertFalse(job["plan"]["mute_audio"])

        fake_jpeg = b"\xff\xd8\xff\xe0" + b"warmup-preview-frame"
        hb = self.client.post(
            f"/api/collector/warmup/{job['id']}/heartbeat", headers=COLLECTOR,
            json={
                "lease_token": job["lease_token"],
                "watch_seconds": 12,
                "preview_jpeg_b64": b64encode(fake_jpeg).decode("ascii"),
            },
        )
        self.assertEqual(hb.status_code, 200, hb.text)
        preview = self.client.get(f"/api/warmup/{job['id']}/preview", headers=ADMIN)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers["content-type"], "image/jpeg")
        self.assertEqual(preview.content, fake_jpeg)
        sessions = self.client.get(f"/api/accounts/{account['id']}/warmup/sessions", headers=ADMIN).json()["sessions"]
        self.assertTrue(sessions[0]["has_preview"])
        self.assertFalse(sessions[0]["mute_audio"])

        done = self.client.post(
            f"/api/collector/warmup/{job['id']}/complete", headers=COLLECTOR,
            json={"lease_token": job["lease_token"], "status": "completed", "watch_seconds": 90},
        )
        self.assertEqual(done.status_code, 200, done.text)
        gone = self.client.get(f"/api/warmup/{job['id']}/preview", headers=ADMIN)
        self.assertEqual(gone.status_code, 404)

    def test_cancel_account_warmup_and_cancel_all_active(self):
        """手动停止与软件关闭清理接口可将进行中养号置为已取消并恢复账号状态。"""
        a1 = self.add(1)
        a2 = self.add(2)
        self.sign_in(a1["id"])
        self.sign_in(a2["id"])
        self.enable(a1["id"])
        self.enable(a2["id"])
        self.client.post(f"/api/accounts/{a1['id']}/warmup/run", headers=ADMIN)
        self.client.post(f"/api/accounts/{a2['id']}/warmup/run", headers=ADMIN)
        job1 = self.claim()
        self.assertEqual(job1["account_id"], a1["id"])

        single = self.client.post(f"/api/accounts/{a1['id']}/warmup/cancel", headers=ADMIN)
        self.assertEqual(single.status_code, 200, single.text)
        self.assertEqual(single.json()["cancelled"], 1)

        s1 = self.client.get(f"/api/accounts/{a1['id']}/warmup/sessions", headers=ADMIN).json()["sessions"]
        self.assertEqual(s1[0]["status"], "cancelled")

        bulk = self.client.post("/api/warmup/cancel-active", headers=ADMIN)
        self.assertEqual(bulk.status_code, 200, bulk.text)
        self.assertEqual(bulk.json()["cancelled"], 1)

        s2 = self.client.get(f"/api/accounts/{a2['id']}/warmup/sessions", headers=ADMIN).json()["sessions"]
        self.assertEqual(s2[0]["status"], "cancelled")

    def test_disabling_warmup_also_cancels_running_session(self):
        """关闭自动保活开关时，正在运行中的养号会话也会被一起停止。"""
        account = self.add()
        self.sign_in(account["id"])
        self.enable(account["id"])
        self.client.post(f"/api/accounts/{account['id']}/warmup/run", headers=ADMIN)
        claimed = self.claim()
        self.assertIsNotNone(claimed)

        disabled = self.client.patch(f"/api/accounts/{account['id']}/warmup", headers=ADMIN, json={"enabled": False})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["account"]["warmup"]["state"], "disabled")
        sessions = self.client.get(f"/api/accounts/{account['id']}/warmup/sessions", headers=ADMIN).json()["sessions"]
        self.assertEqual(sessions[0]["status"], "cancelled")
        hb = self.client.post(
            f"/api/collector/warmup/{claimed['id']}/heartbeat", headers=COLLECTOR,
            json={"lease_token": claimed["lease_token"], "watch_seconds": 5},
        )
        self.assertEqual(hb.status_code, 409)
