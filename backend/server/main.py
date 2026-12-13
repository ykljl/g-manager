"""将安全边界、后台调度器、数据库和 API 组装成 FastAPI 应用。"""

import asyncio  # Python 标准库：后台调度与服务启动、关闭使用异步任务。
from contextlib import asynccontextmanager, suppress  # Python 标准库：注册应用生命周期并等待取消完成。
from hmac import compare_digest  # Python 标准库：常数时间检查敏感令牌。
from ipaddress import ip_address  # Python 标准库：只允许回环测试服务走 HTTP。
from os import environ  # Python 标准库：读取可选的网页构建产物路径。
from pathlib import Path  # Python 标准库：静态文件和截图使用独立目录。

from fastapi import FastAPI, Request  # FastAPI：建立 API 应用和解析请求。
from fastapi.exceptions import RequestValidationError  # FastAPI：隐去校验错误中的输入原文。
from fastapi.responses import JSONResponse  # FastAPI：以一致的 JSON 格式报告错误。
from fastapi.staticfiles import StaticFiles  # FastAPI：可选服务同源的已构建网页。
from starlette.datastructures import Headers, MutableHeaders  # Starlette：在 ASGI 层读取请求及写响应头。

from .auth import COOKIE, AdminSessions, router as auth_api  # 项目模块：浏览器管理员会话。
from .catalog_store import CatalogUpdater  # 项目模块：为手动和定时任务共用刷新器。
from .collector_setup import router as collector_setup_api  # 项目模块：同步可供本机批准的环境配置。
from .config import Settings  # 项目模块：启动时检查部署配置。
from .database import Database  # 项目模块：入口创建数据库连接池。
from .evidence import EvidenceStore  # 项目模块：创建访问受限的截图存储。
from .mobile import MOBILE_ROUTES, MobileTickets, router as mobile_api  # 项目模块：手机窄权限入口。
from .routes import api  # 项目模块：管理后台和采集端使用同源 API。
from .remote_browser import RemoteBrowserManager, router as remote_browser_api
from .server_runner import router as server_runner_api
from .runner_registry import router as runner_registry_api, sync_all_server_environments
from .scheduler import scheduler_loop  # 项目模块：启动每周核验和名单更新。
from .warmup import cancel_active_sessions

MAX_REQUEST_BYTES = 9 * 1024 * 1024
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "frame-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:"
    ),
}


def request_is_loopback(scope, headers: Headers) -> bool:
    """只有对端 IP 和 Host 都限定为本机回环，才能用 HTTP 试运行。"""
    socket = scope.get("client")
    host = headers.get("host", "")
    host = host.split("]", 1)[0] + "]" if host.startswith("[") else host.partition(":")[0]
    if not socket or host.lower() not in {"127.0.0.1", "localhost", "[::1]"}:
        return False
    try:
        return ip_address(socket[0]).is_loopback
    except ValueError:
        return False


class Boundary:
    """在请求体解析前完成角色校验、HTTPS 校验和上传大小限制。"""

    def __init__(self, app):
        """保存被本安全中间件包裹的 ASGI 应用。"""
        self.app = app

    async def __call__(self, scope, receive, send):
        """认证管理或采集请求，并为响应统一追加安全头。"""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        path = scope["path"]
        settings = scope["app"].state.settings
        is_api = path == "/api" or path.startswith("/api/")
        is_novnc = path == "/api/novnc" or path.startswith("/api/novnc/")
        secure = scope["scheme"] == "https"

        async def guarded_send(message):
            """响应开始时追加禁止缓存和嵌入的规则。"""
            if message["type"] == "http.response.start":
                values = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    values[name] = value
                if is_novnc:
                    values["X-Frame-Options"] = "SAMEORIGIN"
                    values["Content-Security-Policy"] = (
                        "default-src 'self' blob: data:; script-src 'self' 'unsafe-inline'; object-src 'none'; "
                        "frame-ancestors 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
                        "connect-src 'self' ws: wss:"
                    )
                if path in {"/mobile", "/mobile/", "/mobile/index.html"}:
                    # 仅手机核验页可以直接读取固定 Cloudflare 诊断服务。
                    values["Content-Security-Policy"] = SECURITY_HEADERS["Content-Security-Policy"] + " https://www.cloudflare.com"
                if is_api:
                    values["Cache-Control"] = "no-store"
                if secure:
                    values["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        async def reject(code: int, detail: str, response_headers: dict | None = None):
            """按当前请求统一输出有安全头的拒绝响应。"""
            response = JSONResponse({"detail": detail}, status_code=code, headers=response_headers)
            await response(scope, receive, guarded_send)

        loopback = request_is_loopback(scope, headers)
        local_no_auth = settings.no_auth and settings.deploy_mode == "local" and loopback

        if settings.require_https and not secure and not loopback:
            await reject(403, "此服务要求 HTTPS")
            return
        if is_novnc and not local_no_auth:
            session = Request(scope).cookies.get(COOKIE, "")
            if not scope["app"].state.admin_sessions.valid(session):
                await reject(401, "请先登录管理员后台后再访问远程浏览器")
                return
        if is_api and path != "/api/health" and path not in MOBILE_ROUTES:
            # 管理员设置云端运行器清单走管理员 Cookie；其余 collector API 仅接受采集令牌。
            runner_admin_route = path.startswith("/api/collector/runner/")
            runner_worker_route = path.startswith("/api/runner/")
            collector_route = path.startswith("/api/collector/") and not runner_admin_route
            if collector_route or runner_worker_route:
                auth = headers.get("authorization", "")
                scheme, _, token = auth.partition(" ")
                if scheme.lower() != "bearer" or not compare_digest(token.encode("latin-1"), settings.collector_token.encode("ascii")):
                    await reject(401, "需要有效的采集凭据", {"WWW-Authenticate": "Bearer"})
                    return
            else:
                if path != "/api/auth/login" and not local_no_auth:
                    session = Request(scope).cookies.get(COOKIE, "")
                    if not scope["app"].state.admin_sessions.valid(session):
                        await reject(401, "请使用管理员账号登录")
                        return
                # 跨站表单不能携带自定义头，跨源脚本也没有 CORS 授权。
                if scope["method"] not in {"GET", "HEAD", "OPTIONS"} and headers.get("x-gm-request") != "1":
                    await reject(403, "请从后台页面发起操作")
                    return

        if path.startswith("/api/collector/runner/profile/") and scope["method"] == "POST":
            # Browser profile archives can be large. Enforce a dedicated cap while
            # streaming through to Starlette's multipart parser instead of buffering GiBs.
            limit = 2 * 1024 * 1024 * 1024
            try:
                content_length = int(headers.get("content-length", "0"))
            except ValueError:
                await reject(400, "上传长度无效")
                return
            if content_length > limit:
                await reject(413, "浏览器配置超过 2 GiB")
                return
            received = 0

            async def bounded_upload():
                nonlocal received
                event = await receive()
                received += len(event.get("body", b""))
                if received > limit:
                    return {"type": "http.disconnect"}
                return event

            await self.app(scope, bounded_upload, guarded_send)
            return

        if path.startswith("/api/collector/runner/credentials") and scope["method"] == "POST":
            limit = 16 * 1024
            try:
                content_length = int(headers.get("content-length", "0"))
            except ValueError:
                await reject(400, "请求长度无效")
                return
            if content_length > limit:
                await reject(413, "代理凭据请求超出限制")
                return

        if is_api and scope["method"] in {"POST", "PATCH", "PUT"}:
            # 同时验证实际接收字节，分块请求没有 Content-Length 时也无法绕过限制。
            limit = 16 * 1024 if path in MOBILE_ROUTES or path == "/api/auth/login" else MAX_REQUEST_BYTES
            body = bytearray()
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return
                body.extend(event.get("body", b""))
                if len(body) > limit:
                    await reject(413, "请求体大小超出限制")
                    return
                if not event.get("more_body"):
                    break

            async def bounded_body():
                """将完成大小校验的请求内容交给 FastAPI。"""
                if body:
                    data = bytes(body)
                    body.clear()
                    return {"type": "http.request", "body": data, "more_body": False}
                return {"type": "http.request", "body": b"", "more_body": False}

            await self.app(scope, bounded_body, guarded_send)
            return
        await self.app(scope, receive, guarded_send)


def create_app(settings: Settings | None = None) -> FastAPI:
    """构造 FastAPI 应用。测试通过 settings 注入隔离目录与独立令牌。"""

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        """打开数据库服务并管理后台定时任务。测试可关闭调度器。"""
        effective = settings or Settings.from_env()
        database = Database(effective.database_url)
        updater = CatalogUpdater(database, effective.catalog_refresh_hours)
        application.state.settings = effective
        application.state.database = database
        application.state.evidence = EvidenceStore(effective.evidence_dir)
        application.state.catalog = updater
        application.state.mobile_tickets = MobileTickets()
        application.state.admin_sessions = AdminSessions()
        application.state.runner_reload = asyncio.Event()
        application.state.remote_browsers = RemoteBrowserManager()
        application.state.warmup_previews = {}
        from .runner_registry import RUNNER_DIR
        runner_dir = RUNNER_DIR
        runner_dir.mkdir(parents=True, exist_ok=True)
        if effective.deploy_mode == "server":
            with database.read() as session:
                sync_all_server_environments(session)
        elif effective.deploy_mode == "local":
            # 本地桌面软件上次若强制退出，启动时先清理遗留未收尾的养号任务，避免永远卡在进行中。
            with suppress(Exception):
                with database.write() as session:
                    cancel_active_sessions(session, reason="软件重新启动，已自动清理上次未完成的养号任务")
        background = asyncio.create_task(scheduler_loop(database, effective, updater)) if effective.run_scheduler else None
        try:
            yield
        finally:
            application.state.remote_browsers.close_all()
            if effective.deploy_mode == "local":
                with suppress(Exception):
                    with database.write() as session:
                        cancel_active_sessions(session, reason="软件关闭时已自动停止本次养号")
                application.state.warmup_previews.clear()
            if background:
                background.cancel()
                with suppress(asyncio.CancelledError):
                    await background
            database.engine.dispose()

    application = FastAPI(
        title="Google 账号地区核验与管理中心", lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,
    )
    application.add_middleware(Boundary)
    application.include_router(auth_api)
    application.include_router(remote_browser_api)
    application.include_router(api)
    application.include_router(mobile_api)
    application.include_router(collector_setup_api)
    application.include_router(runner_registry_api)
    application.include_router(server_runner_api)

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, error: RequestValidationError):
        """校验响应只包含字段位置和错误类别，不回显邮箱、租约或证据。"""
        details = [{"loc": item["loc"], "type": item["type"]} for item in error.errors()]
        return JSONResponse({"detail": details}, status_code=422)

    novnc_dir = Path("/usr/share/novnc")
    if novnc_dir.is_dir():
        application.mount("/api/novnc", StaticFiles(directory=novnc_dir, html=True), name="novnc")
    static_dir = settings.static_dir if settings else environ.get("GM_STATIC_DIR")
    if static_dir:
        assets = Path(static_dir).resolve()
        application.mount("/", StaticFiles(directory=assets, html=True), name="web")
    return application


app = create_app()
