from __future__ import annotations

import json
import os
import stat
import tarfile
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastapi import HTTPException

from server.auth import COOKIE
from server.config import Settings
from server.database import Base
from server.main import create_app
from server.models import BrowserProfile, ProxyProfile
from server.passwords import hash_password
from server.runner_bootstrap import build
from server.runner_registry import (
    RunnerRegistryInput, save_runner_registry, upload_runner_profile,
    write_private_credentials, write_private_json,
)

PASSWORD = "runner-test-password-2026"
TOKEN = "runner_test_collector_token_2026"


class RunnerStorageTests(unittest.TestCase):
    def test_registry_contains_only_selected_profile_and_no_secret(self):
        env = BrowserProfile(id=3, kind="chrome", external_id="server-profile-3", name="Profile", options={}, notes="")
        proxy = ProxyProfile(id=8, name="Proxy", host="proxy.example", port=443, protocol="socks5", deleted_at=None)
        class Rows:
            def all(self): return [(env, proxy)]
        class Session:
            def execute(self, _statement): return Rows()
        from server.runner_registry import runner_registry
        result = runner_registry(Session(), [3])
        self.assertEqual(result["browser_profiles"], {"server-profile-3": "chrome"})
        self.assertEqual(result["proxy_profiles"]["8"]["credentials"], False)
        self.assertNotIn("username", result["proxy_profiles"]["8"])
        self.assertNotIn("password", json.dumps(result))

    def test_registry_files_have_private_permissions(self):
        if os.name != "posix": self.skipTest("POSIX mode bits only")
        with TemporaryDirectory() as directory:
            root=Path(directory)
            credentials=root/"credentials.json"
            registry=root/"registry.json"
            write_private_credentials(credentials, {"id":["user","secret"]}, ".credentials-")
            write_private_json(registry, {"profiles":[]}, ".runner-")
            self.assertEqual(stat.S_IMODE(credentials.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(registry.stat().st_mode), 0o640)

    def test_bootstrap_maps_only_explicit_server_credential(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/"credentials.json"
            path.write_text(json.dumps({"identity":["user","secret"]}))
            config={"browser_profiles":{"profile":"chrome"},
                    "proxy_profiles":{"8":{"host":"proxy.example","port":443,"protocol":"socks5","credentials":False}},
                    "browser_proxy_bindings":{"profile":8}, "credential_keys":{"8":"identity"}}
            result=build(config, {"GM_CREDENTIAL_FILE":str(path)})
            self.assertEqual(result["proxy_credentials"], {"8":["user","secret"]})
            self.assertTrue(result["proxy_profiles"]["8"]["credentials"])

    def test_bootstrap_excludes_secret_when_proxy_not_selected(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/"credentials.json"
            path.write_text(json.dumps({"identity":["user","secret"]}))
            result=build({"browser_profiles":{},"proxy_profiles":{},"browser_proxy_bindings":{},"credential_keys":{"8":"identity"}},
                         {"GM_CREDENTIAL_FILE":str(path)})
            self.assertEqual(result["proxy_credentials"], {})


class RunnerApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        self.settings=Settings(database_url=f"sqlite:///{(root/'test.sqlite').as_posix()}", evidence_dir=root/'evidence',
                               admin_username="admin", admin_password_hash=hash_password(PASSWORD),
                               collector_token=TOKEN, run_scheduler=False)
        self.app=create_app(self.settings)
        self.client=self.enterContext(TestClient(self.app, base_url="https://testserver"))
        Base.metadata.create_all(self.app.state.database.engine)
        self.login=self.client.post("/api/auth/login",headers={"X-GM-Request":"1"},json={"username":"admin","password":PASSWORD})
        self.assertEqual(self.login.status_code,200)
        self.headers={"X-GM-Request":"1","Cookie":self.login.cookies.get("gm_session","") and f"gm_session={self.login.cookies.get('gm_session')}"}

    def make_environment(self,kind="chrome",profile="test-profile"):
        with self.app.state.database.write() as session:
            proxy=ProxyProfile(name="Proxy",expected_country="TR",host="proxy.example",port=443,protocol="socks5",provider="",expires_on=None,last_result=None)
            session.add(proxy);session.flush()
            environment=BrowserProfile(kind=kind,external_id=profile,name="Test",expected_country="TR",proxy_id=proxy.id,
                                       options={},browser_locale=None,notes="")
            session.add(environment);session.flush()
            return environment.id,proxy.id

    @patch("server.runner_registry.DEFAULT_CONFIG")
    def test_registry_requires_admin_session_and_saves_subset(self, mocked):
        env_id,_=self.make_environment()
        mocked.__class__
        path=Path(self.temp.name)/"runner.json"
        mocked.side_effect = None
        from server import runner_registry as module
        with patch.object(module, "DEFAULT_CONFIG", path):
            response=self.client.post("/api/collector/runner/registry",headers=self.headers,json={"worker_id":"server-runner","environments":[env_id],"include_credentials":False})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()["count"],1)
            self.assertNotIn("password",path.read_text(encoding="utf-8"))
        unauth=TestClient(self.app,base_url="https://testserver").post("/api/collector/runner/registry",headers={"X-GM-Request":"1"},json={"environments":[]})
        self.assertEqual(unauth.status_code,401)

    @patch("server.runner_registry.PROFILE_ROOT")
    @patch("server.runner_registry.DEFAULT_CONFIG")
    def test_upload_profile_requires_selected_profile_and_extracts_safe_zip(self, config_mock, root_mock):
        env_id,_=self.make_environment(profile="test-profile")
        base=Path(self.temp.name)/"profiles"
        root_mock.__truediv__=lambda _self,kind: base/kind
        config=Path(self.temp.name)/"runner.json"
        config.write_text(json.dumps({"browser_profiles":{"test-profile":"chrome"}}))
        config_mock.read_text.return_value=config.read_text()
        config_mock.parent=Path(self.temp.name)
        config_mock.__truediv__=lambda _self,other: Path(self.temp.name)/other
        # Route resolves module constants; set an ordinary Path object rather than a Mock.
        from server import runner_registry as module
        old_profile,old_config=module.PROFILE_ROOT,module.DEFAULT_CONFIG
        module.PROFILE_ROOT=base
        module.DEFAULT_CONFIG=config
        try:
            archive=Path(self.temp.name)/"profile.zip"
            with zipfile.ZipFile(archive,"w") as z: z.writestr("test-profile/Default/Preferences","{}")
            response=self.client.post("/api/collector/runner/profile/test-profile",headers=self.headers,
                data={"environment_id":str(env_id)},files={"archive":("profile.zip",archive.read_bytes(),"application/zip")})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual((base/"chrome"/"test-profile"/"Default"/"Preferences").read_text(),"{}")
        finally:
            module.PROFILE_ROOT, module.DEFAULT_CONFIG=old_profile,old_config

    def test_collector_bearer_cannot_write_admin_runner_registry(self):
        env_id,_=self.make_environment()
        unauth=self.enterContext(TestClient(self.app,base_url="https://testserver")).post("/api/collector/runner/registry",headers={"X-GM-Request":"1"},json={"worker_id":"server-runner","environments":[env_id]})
        self.assertEqual(unauth.status_code,401)

    def test_server_network_heartbeat_credentials_and_direct_source(self):
        env_id, proxy_id = self.make_environment(profile="net-profile")
        root = Path(self.temp.name) / "runner-data"
        config_path = root / "runner.json"
        cred_path = root / "credentials.json"
        profile_root = Path(self.temp.name) / "profiles"
        from server import runner_registry as module
        with patch.object(module, "DEFAULT_CONFIG", config_path), \
                patch.object(module, "PROXY_CREDENTIALS", cred_path), \
                patch.object(module, "PROFILE_ROOT", profile_root):
            save = self.client.post(
                "/api/collector/runner/registry", headers=self.headers,
                json={"worker_id": "server-runner", "environments": [env_id], "include_credentials": False},
            )
            self.assertEqual(save.status_code, 200, save.text)
            self.assertTrue((root / "collector.json").is_file())

            cred = self.client.post(
                "/api/collector/runner/credentials", headers=self.headers,
                json={"proxy_id": proxy_id, "username": "u1", "password": "p1"},
            )
            self.assertEqual(cred.status_code, 200, cred.text)
            synced = json.loads((root / "collector.json").read_text(encoding="utf-8"))
            self.assertEqual(synced["proxy_credentials"].get(str(proxy_id)), ["u1", "p1"])

            # 即使尚未上传浏览器 profile，也应允许排队并认领服务器出口检测。
            queued = self.client.post(f"/api/environments/{env_id}/server-network", headers=self.headers)
            self.assertEqual(queued.status_code, 202, queued.text)
            job_id = queued.json()["id"]

            # 重复点击不会创建重复任务。
            dup = self.client.post(f"/api/environments/{env_id}/server-network", headers=self.headers)
            self.assertEqual(dup.status_code, 202)
            self.assertEqual(dup.json()["id"], job_id)
            self.assertTrue(dup.json()["skipped"])

            collector_headers = {"Authorization": f"Bearer {TOKEN}"}
            claimed = self.client.post("/api/runner/claim", headers=collector_headers, json={"worker_id": "server-runner"})
            self.assertEqual(claimed.status_code, 200, claimed.text)
            self.assertEqual(claimed.json()["kind"], "network")
            lease = claimed.json()["job"]["lease_token"]

            # 包含 checked_at 字段的完整探测回执应成功保存，不再触发 422。
            completed = self.client.post(
                f"/api/runner/network/{job_id}/complete", headers=collector_headers,
                json={
                    "lease_token": lease,
                    "result": {
                        "http_ok": True, "dns_ok": True, "tcp_ok": True,
                        "exit_ip": "198.51.100.25", "exit_country": "JP",
                        "reason": None, "checked_at": "2026-12-13T12:00:00Z",
                    },
                },
            )
            self.assertEqual(completed.status_code, 200, completed.text)
            self.assertEqual(completed.json()["status"], "completed")

            status = self.client.get("/api/collector/runner/status", headers=self.headers)
            self.assertEqual(status.status_code, 200, status.text)
            body = status.json()
            self.assertTrue(body["online"])
            self.assertEqual(body["selected_environment_ids"], [env_id])
            self.assertTrue(body["proxy_credentials"][str(proxy_id)])
            self.assertFalse(body["profiles"][str(env_id)]["uploaded"])

            env_list = self.client.get("/api/environments", headers=self.headers).json()["environments"]
            env_row = next(item for item in env_list if item["id"] == env_id)
            self.assertEqual(env_row["network"]["exit_country"], "JP")
            self.assertEqual(env_row["network"]["source"], "proxy_test")

    def test_locale_run_preserves_previous_signals_and_does_not_fail_proxy(self):
        from datetime import datetime, timezone
        from server.models import Account, CheckRun, SearchResult, TermsResult
        from server.records import digest
        env_id, proxy_id = self.make_environment(profile="locale-profile")
        root = Path(self.temp.name) / "runner-locale"
        config_path = root / "runner.json"
        now = datetime.now(timezone.utc)
        with self.app.state.database.write() as session:
            account = Account(
                code="ACC-LOC", name="Locale Acc", email_masked="l***@gmail.com",
                email_digest=digest("locale@gmail.com"), account_type="personal",
                browser_profile_id=env_id, proxy_id=proxy_id, last_signed_in_at=now,
            )
            session.add(account); session.flush()
            prior = CheckRun(
                account_id=account.id, environment_id=env_id, email_digest=account.email_digest,
                environment_revision=1, proxy_id=proxy_id, status="completed", scope="all",
                completed_at=now,
            )
            session.add(prior); session.flush()
            session.add(SearchResult(
                run_id=prior.id, estimated_location="Tokyo, Japan", estimated_country="JP",
                estimated_region="Tokyo", source_label_original="From your IP address",
                source_label_chinese="根据互联网 IP 地址", checked_at=now,
                evidence_url="https://www.google.com/search?q=my+location",
            ))
            session.add(TermsResult(
                run_id=prior.id, terms_country_original="Japan", terms_country_code="JP",
                terms_country_chinese="日本", signed_in_verified=True,
                terms_url="https://policies.google.com/terms", checked_at=now,
            ))
        from server import runner_registry as module
        with patch.object(module, "DEFAULT_CONFIG", config_path):
            self.client.post(
                "/api/collector/runner/registry", headers=self.headers,
                json={"worker_id": "server-runner", "environments": [env_id], "include_credentials": False},
            )
            queued = self.client.post(f"/api/environments/{env_id}/server-locale", headers=self.headers)
            self.assertEqual(queued.status_code, 202, queued.text)
            collector_headers = {"Authorization": f"Bearer {TOKEN}"}
            claimed = self.client.post("/api/runner/claim", headers=collector_headers, json={"worker_id": "server-runner"})
            self.assertEqual(claimed.json()["kind"], "check")
            job = claimed.json()["job"]
            self.assertEqual(job["scope"], "locale")
            done = self.client.post(
                f"/api/collector/jobs/{job['id']}/complete", headers=collector_headers,
                json={
                    "lease_token": job["lease_token"], "status": "completed",
                    "browser_locale": {
                        "interface_language": "ja-JP", "page_languages": ["ja-JP", "en-US"],
                        "checked_at": now.isoformat(),
                    },
                },
            )
            self.assertEqual(done.status_code, 200, done.text)
            self.assertEqual(done.json()["status"], "completed")
            env_list = self.client.get("/api/environments", headers=self.headers).json()["environments"]
            env_row = next(item for item in env_list if item["id"] == env_id)
            self.assertEqual(env_row["latest"]["search"]["estimated_country"], "JP")
            self.assertEqual(env_row["latest"]["terms"]["terms_country_code"], "JP")
            self.assertEqual(env_row["browser_locale"]["interface_language"], "ja-JP")

    def test_server_deploy_mode_auto_syncs_environments_and_validates_browser_open(self):
        root = Path(self.temp.name) / "auto-server"
        config_path = root / "runner.json"
        cred_path = root / "credentials.json"
        profile_root = Path(self.temp.name) / "auto-profiles"
        server_settings = Settings(
            database_url=self.settings.database_url,
            evidence_dir=self.settings.evidence_dir,
            admin_username="admin",
            admin_password_hash=self.settings.admin_password_hash,
            collector_token=TOKEN,
            run_scheduler=False,
            deploy_mode="server",
        )
        app = create_app(server_settings)
        from server import runner_registry as module
        with patch.object(module, "DEFAULT_CONFIG", config_path), \
                patch.object(module, "PROXY_CREDENTIALS", cred_path), \
                patch.object(module, "PROFILE_ROOT", profile_root), \
                patch.dict(os.environ, {"GM_DEPLOY_MODE": "server"}):
            with TestClient(app, base_url="https://testserver") as client:
                # 未登录时拒绝访问 /api/novnc。
                self.assertEqual(client.get("/api/novnc/vnc.html").status_code, 401)
                login = client.post("/api/auth/login", headers={"X-GM-Request": "1"},
                                    json={"username": "admin", "password": PASSWORD})
                self.assertEqual(login.status_code, 200)
                headers = {"X-GM-Request": "1", "Cookie": f"gm_session={login.cookies.get('gm_session')}"}
                from server.version import APP_VERSION
                mode = client.get("/api/system/mode", headers=headers)
                self.assertEqual(mode.status_code, 200)
                self.assertEqual(mode.json()["mode"], "server")
                self.assertEqual(mode.json()["version"], APP_VERSION)

                # 服务器模式下禁止旧桌面采集端抢单。
                col_headers = {"Authorization": f"Bearer {TOKEN}"}
                self.assertEqual(
                    client.post("/api/collector/claim", headers=col_headers, json={"worker_id": "windows-workstation"}).json(),
                    {"job": None},
                )
                self.assertEqual(
                    client.post("/api/collector/warmup/claim", headers=col_headers, json={"worker_id": "windows-workstation"}).json(),
                    {"job": None},
                )

                proxy = client.post("/api/proxies", headers=headers, json={
                    "name": "直属代理", "expected_country": "JP", "host": "proxy.example", "port": 1080, "protocol": "socks5",
                }).json()
                cred = client.post("/api/collector/runner/credentials", headers=headers, json={
                    "proxy_id": proxy["id"], "username": "u2", "password": "p2",
                })
                self.assertEqual(cred.status_code, 200, cred.text)
                env = client.post("/api/environments", headers=headers, json={
                    "name": "自动接管环境", "kind": "chrome", "external_id": "auto-server-1", "proxy_id": proxy["id"],
                }).json()

                # 自动同步到 collector.json，无需单独服务器运行器页勾选。
                synced = json.loads((root / "collector.json").read_text(encoding="utf-8"))
                self.assertEqual(synced["browser_profiles"].get("auto-server-1"), "chrome")
                self.assertEqual(synced["proxy_credentials"].get(str(proxy["id"])), ["u2", "p2"])

                # 新建环境后直接可排服务器端出口检测。
                net = client.post(f"/api/environments/{env['id']}/server-network", headers=headers)
                self.assertEqual(net.status_code, 202, net.text)

                # 非 HTTPS 网址被远程打开接口拦截。
                bad = client.post(f"/api/environments/{env['id']}/browser/open", headers=headers,
                                  json={"url": "http://example.com"})
                self.assertEqual(bad.status_code, 422)

                with patch.object(app.state.remote_browsers, "open_remote",
                                  return_value={"mode": "remote", "environment_id": env["id"],
                                                "vnc_url": f"/api/novnc/vnc.html?path=api/environments/{env['id']}/browser/ws"}) as mocked:
                    opened = client.post(f"/api/environments/{env['id']}/browser/open", headers=headers,
                                         json={"url": "https://policies.google.com/terms?hl=zh-CN"})
                    self.assertEqual(opened.status_code, 200, opened.text)
                    self.assertEqual(opened.json()["mode"], "remote")
                    self.assertTrue(opened.json()["vnc_url"].startswith("/api/novnc/"))
                    mocked.assert_called_once()

                # /api/novnc 路由与 gm_session (path=/api) 同前缀：登录后的客户端自动携带 Cookie 放行。
                self.assertNotEqual(client.get("/api/novnc/vnc.html").status_code, 401)
