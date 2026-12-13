"""只用模拟任务验证采集端并发，不启动浏览器或连接服务。"""
from threading import Barrier, Event, get_ident
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from gm_collector.worker import WorkerError, run_worker


class WorkerParallelTests(TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(worker_id="test", poll_seconds=0.02)
        self.cloud = Mock()
        self.stop = Event()

    def test_overlapping_sessions_on_separate_threads(self):
        pending = iter([{"id": 1, "environment_id": 11}, {"id": 2, "environment_id": 22}])
        self.cloud.post.side_effect = lambda route, data: {
            "job": next(pending, None) if route.endswith("/warmup/claim") else None,
        }
        ready = Barrier(2, timeout=3)
        active = {}
        overlapped = Event()

        def process(cloud, settings, job, stopped):
            active[job["environment_id"]] = get_ident()
            try:
                ready.wait()
                overlapped.set()
            finally:
                stopped.set()

        with patch("gm_collector.worker.process_warmup", process):
            run_worker(self.cloud, self.settings, stopped=self.stop)
        self.assertTrue(overlapped.is_set())
        self.assertNotEqual(active[11], active[22])

    def test_no_fifth_lease_while_all_slots_busy(self):
        self.cloud.post.side_effect = lambda route, data: {"job": {"id": self.cloud.post.call_count}}
        started = Barrier(4, action=self.stop.set, timeout=3)

        def process(cloud, settings, job, stopped):
            try:
                started.wait()
            finally:
                stopped.set()

        with patch("gm_collector.worker.process_job", process):
            run_worker(self.cloud, self.settings, stopped=self.stop)
        self.assertEqual(self.cloud.post.call_count, 4)
        self.assertFalse(started.broken)

    def test_stop_after_empty_check_skips_second_claim(self):
        def claim(route, data):
            self.stop.set()
            return {"job": None}

        self.cloud.post.side_effect = claim
        run_worker(self.cloud, self.settings, stopped=self.stop)
        self.assertEqual(self.cloud.post.call_count, 1)

    def test_auth_error_signals_running_task_and_waits_for_cleanup(self):
        self.cloud.post.side_effect = [{"job": {"id": 1}}, WorkerError(403, "forbidden")]
        cleaned = Event()

        def process(cloud, settings, job, stopped):
            if stopped.wait(3):
                cleaned.set()

        with patch("gm_collector.worker.process_job", process), self.assertRaises(WorkerError) as error:
            run_worker(self.cloud, self.settings, stopped=self.stop)
        self.assertEqual(error.exception.status, 403)
        self.assertTrue(cleaned.is_set())

    def test_once_runs_only_one_check_and_propagates_errors(self):
        self.cloud.post.return_value = {"job": {"id": 1}}
        with patch("gm_collector.worker.process_job", side_effect=WorkerError(409, "conflict")), \
                self.assertRaises(WorkerError):
            run_worker(self.cloud, self.settings, once=True)
        self.assertEqual(self.cloud.post.call_count, 1)

    def test_runner_mode_claims_unified_queue_and_hot_reloads_settings(self):
        reloaded = SimpleNamespace(worker_id="server-runner-v2", poll_seconds=0.02)
        seen_workers = []

        def claim(route, data):
            self.assertEqual(route, "/api/runner/claim")
            seen_workers.append(data["worker_id"])
            return {"kind": "network", "job": {"id": 9, "lease_token": "tok"}}

        self.cloud.post.side_effect = claim
        handled = []
        with patch("gm_collector.worker.process_network_check", side_effect=lambda c, s, j, st: handled.append((s.worker_id, j["id"]))):
            run_worker(self.cloud, self.settings, once=True, runner_mode=True, settings_loader=lambda _cur: reloaded)
        self.assertEqual(seen_workers, ["server-runner-v2"])
        self.assertEqual(handled, [("server-runner-v2", 9)])
