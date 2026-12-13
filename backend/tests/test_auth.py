"""验证管理员账号密码、会话撤销和跨站写保护。"""

from pathlib import Path  # Python 标准库。将测试目录留在项目中。
from tempfile import TemporaryDirectory  # Python 标准库。使用独立测试数据。
from unittest import TestCase  # Python 标准库。执行登录和注销回归测试。

from fastapi.testclient import TestClient  # FastAPI。使用真实 HTTP 路由和中间件。

from server.auth import COOKIE  # 项目模块。检查管理员 Cookie。
from server.config import Settings  # 项目模块。建立测试环境。
from server.main import create_app  # 项目模块。启动应用。
from server.models import Base  # 项目模块。初始化本地免登用例所需表结构。
from server.passwords import hash_password  # 项目模块。生成测试密码摘要。

PASSWORD = "admin-auth-test-password-4975"
HEADERS = {"X-GM-Request": "1"}


class AuthenticationTests(TestCase):
    """使用独立管理员和采集凭据模拟角色认证。"""

    def test_login_and_logout(self):
        """旧式 Bearer 登录失败，正确密码产生安全 Cookie，注销后禁止重放。"""
        cache = Path(__file__).resolve().parents[2] / ".local" / "tmp"
        cache.mkdir(parents=True, exist_ok=True)
        path = Path(self.enterContext(TemporaryDirectory(prefix="auth-", dir=cache)))
        app = create_app(Settings(
            database_url="sqlite://", evidence_dir=path, admin_username="operator@example.test",
            admin_password_hash=hash_password(PASSWORD), collector_token="collector-auth-test-2451943094",
            run_scheduler=False,
        ))
        client = self.enterContext(TestClient(app, base_url="https://testserver"))
        self.assertEqual(client.get("/api/auth/session", headers={"Authorization": "Bearer " + PASSWORD}).status_code, 401)
        self.assertEqual(client.post("/api/auth/login", json={"username": "operator@example.test", "password": PASSWORD}).status_code, 403)
        denied = client.post("/api/auth/login", headers=HEADERS, json={"username": "operator@example.test", "password": "wrong"})
        self.assertEqual(denied.status_code, 401)
        response = client.post("/api/auth/login", headers=HEADERS, json={"username": "operator@example.test", "password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        cookie = response.headers["set-cookie"]
        for attribute in ("httponly", "secure", "samesite=strict"):
            self.assertIn(attribute, cookie.lower())
        self.assertEqual(client.get("/api/auth/session").status_code, 200)
        self.assertEqual(client.post("/api/auth/logout").status_code, 403)
        value = response.cookies.get(COOKIE)
        self.assertEqual(client.post("/api/auth/logout", headers=HEADERS).status_code, 204)
        self.assertEqual(client.get("/api/auth/session", headers={"Cookie": COOKIE + "=" + value}).status_code, 401)

    def test_local_no_auth_only_allows_loopback_in_local_mode(self):
        """仅本地模式允许启用免登录，且仅限本机回环 Host 生效。"""
        cache = Path(__file__).resolve().parents[2] / ".local" / "tmp"
        cache.mkdir(parents=True, exist_ok=True)
        path = Path(self.enterContext(TemporaryDirectory(prefix="noauth-", dir=cache)))
        with self.assertRaises(ValueError):
            Settings(
                database_url="sqlite://", evidence_dir=path, admin_username="operator@example.test",
                admin_password_hash=hash_password(PASSWORD), collector_token="collector-auth-test-2451943094",
                run_scheduler=False, deploy_mode="server", no_auth=True,
            )

        app = create_app(Settings(
            database_url=f"sqlite:///{(path / 'test.sqlite').as_posix()}", evidence_dir=path / "evidence",
            admin_username="operator@example.test",
            admin_password_hash=hash_password(PASSWORD), collector_token="collector-auth-test-2451943094",
            run_scheduler=False, deploy_mode="local", no_auth=True, require_https=False,
        ))
        client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 50000)))
        Base.metadata.create_all(app.state.database.engine)
        self.assertEqual(client.get("/api/auth/session").status_code, 200)
        mode = client.get("/api/system/mode")
        self.assertEqual(mode.status_code, 200)
        self.assertFalse(mode.json()["auth_required"])
        self.assertEqual(client.get("/api/accounts").status_code, 200)
        # 非本机回环 Host 即使在本地免登配置下也拒绝放行。
        self.assertEqual(client.get("/api/accounts", headers={"Host": "example.com"}).status_code, 401)
