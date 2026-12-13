"""账号密码登录与可撤销的管理员会话。"""

from collections import deque  # Python 标准库。记录短时间内的登录尝试次数。
from hashlib import sha256  # Python 标准库。服务器内存只保留会话标识的摘要。
from hmac import compare_digest  # Python 标准库。避免通过比较时间泄漏账号。
from re import fullmatch  # Python 标准库。只处理合法格式的随机会话标识。
from secrets import token_urlsafe  # Python 标准库。生成会话的随机标识。
from threading import BoundedSemaphore, Lock  # Python 标准库。限制密码计算并发与保护会话。
from time import monotonic  # Python 标准库。相对时间不受系统时钟调整影响。

from fastapi import APIRouter, HTTPException, Request, Response  # FastAPI。提供同源会话入口。
from pydantic import BaseModel, ConfigDict, Field  # Pydantic。限制登录请求体。

from .passwords import verify_password  # 项目模块。校验 scrypt 摘要。

COOKIE = "gm_session"
TTL = 8 * 60 * 60
router = APIRouter(prefix="/api/auth")


class Login(BaseModel):
    """只接受用户名与密码，保留密码的首尾字符。"""
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class AdminSessions:
    """单服务进程中保存有界的、可注销的会话和登录尝试窗口。"""

    def __init__(self):
        self.lock = Lock()
        self.attempts = deque()
        self.slots = BoundedSemaphore(2)
        self.sessions: dict[str, float] = {}

    def authenticate(self, payload: Login, settings) -> bool:
        """限制一分钟内的密码计算次数，并对错误账号同样计算密码摘要。"""
        with self.lock:
            now = monotonic()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 12 or not self.slots.acquire(blocking=False):
                raise HTTPException(429, "尝试次数过多，请稍后再试")
            self.attempts.append(now)
        try:
            password_ok = verify_password(payload.password, settings.admin_password_hash)
            user_ok = compare_digest(payload.username.encode("utf-8"), settings.admin_username.encode("utf-8"))
            return password_ok and user_ok
        finally:
            self.slots.release()

    def issue(self, previous: str = "") -> str:
        """分配新会话并让当前浏览器的旧会话失效。"""
        token = token_urlsafe(32)
        with self.lock:
            now = monotonic()
            self.sessions = {key: value for key, value in self.sessions.items() if value > now}
            self.sessions.pop(self.digest(previous), None)
            if len(self.sessions) >= 256:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[self.digest(token)] = now + TTL
        return token

    @staticmethod
    def digest(token: str) -> str:
        """拒绝任意 Cookie 文本，只对本服务生成的格式计算摘要。"""
        return sha256(token.encode("ascii")).hexdigest() if fullmatch(r"[A-Za-z0-9_-]{43}", token) else ""

    def valid(self, token: str) -> bool:
        """检查持有者是否拥有尚未过期的会话。"""
        with self.lock:
            return self.sessions.get(self.digest(token), -1) > monotonic()

    def revoke(self, token: str) -> None:
        """立即使会话失效，包括对旧 Cookie 的重放。"""
        with self.lock:
            self.sessions.pop(self.digest(token), None)


@router.post("/login")
def login(data: Login, request: Request, response: Response):
    """完成密码验证后写入仅由浏览器发送的会话 Cookie。"""
    sessions = request.app.state.admin_sessions
    settings = request.app.state.settings
    if not sessions.authenticate(data, settings):
        raise HTTPException(401, "账号或密码错误")
    value = sessions.issue(request.cookies.get(COOKIE, ""))
    response.set_cookie(COOKIE, value, max_age=TTL, secure=request.url.scheme == "https", httponly=True, samesite="strict", path="/api")
    return {"username": settings.admin_username}


@router.get("/session")
def current_session(request: Request):
    """前端刷新后核对当前登录会话。认证由统一中间件处理。"""
    return {"username": request.app.state.settings.admin_username}


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    """撤销会话并让浏览器删除 Cookie。"""
    request.app.state.admin_sessions.revoke(request.cookies.get(COOKIE, ""))
    response.delete_cookie(COOKIE, path="/api", secure=request.url.scheme == "https", httponly=True, samesite="strict")
