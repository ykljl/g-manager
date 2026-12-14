"""应用程序名称、发行版本号与 GitHub 更新检测定义。"""

from datetime import datetime, timezone  # Python 标准库：记录更新检查时间戳。
from http.client import HTTPException  # Python 标准库：捕获 HTTP 响应截断等异常。
import json  # Python 标准库：解析 GitHub Releases 接口 JSON。
import re  # Python 标准库：解析语义化版本号及 GitHub 标签跳转地址。
from threading import Lock  # Python 标准库：保护内存更新缓存免受并发读写竞争。
import time  # Python 标准库：控制自动检查更新的缓存有效期。
from urllib.error import HTTPError, URLError  # Python 标准库：统一捕获连接与状态码异常。
from urllib.request import HTTPRedirectHandler, Request, build_opener  # Python 标准库：发起 HTTPS 请求（无额外依赖）。

APP_NAME = "G Manager"
APP_VERSION = "0.5.14"
GITHUB_REPO = "ykljl/g-manager"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
GITHUB_API_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_TAG_PATH = re.compile(r"/releases/tag/(v?\d+\.\d+\.\d+)(?:[/?#]|$)")
_UPDATE_CACHE_TTL_SECONDS = 1800.0
_update_lock = Lock()
_update_cache: tuple[float, dict] | None = None


def parse_semver(value: str | None) -> tuple[int, int, int] | None:
    """将 vX.Y.Z 或 X.Y.Z 解析为可比较的三元组；无效版本返回 None。"""
    if not value:
        return None
    match = _SEMVER.fullmatch(value.strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def _safe_release_url(url: str | None) -> str:
    """只接受本仓库 GitHub Releases 的 HTTPS 链接，其余回退到官方最新页。"""
    if url and url.startswith(f"https://github.com/{GITHUB_REPO}/releases"):
        return url
    return GITHUB_RELEASES_URL


def _build_update_payload(
    *,
    latest_version: str | None,
    release_url: str | None = None,
    release_name: str | None = None,
    notes: str | None = None,
    published_at: str | None = None,
    error: str | None = None,
) -> dict:
    """统一构造给前端和桌面端使用的版本检查返回体。"""
    current_tuple = parse_semver(APP_VERSION)
    latest_tuple = parse_semver(latest_version)
    normalized_latest = ".".join(map(str, latest_tuple)) if latest_tuple else None
    has_update = bool(current_tuple and latest_tuple and latest_tuple > current_tuple)
    trimmed_notes = notes.strip()[:1200] if isinstance(notes, str) and notes.strip() else None
    return {
        "current_version": APP_VERSION,
        "latest_version": normalized_latest,
        "has_update": has_update,
        "release_url": _safe_release_url(release_url),
        "release_name": release_name.strip()[:160] if isinstance(release_name, str) and release_name.strip() else None,
        "notes": trimmed_notes,
        "published_at": published_at.strip()[:64] if isinstance(published_at, str) and published_at.strip() else None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "error": error,
    }


class _NoRedirect(HTTPRedirectHandler):
    """禁用自动重定向，以便在 API 限流时直接读取 releases/latest 的 302 Location 标签。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get(url: str, *, headers: dict[str, str], follow_redirects: bool = True) -> tuple[int, dict[str, str], bytes]:
    """发起精简 HTTPS GET 请求，返回 (状态码, 小写响应头, 响应体字节)。"""
    opener = build_opener() if follow_redirects else build_opener(_NoRedirect())
    request = Request(url, headers=headers)
    try:
        with opener.open(request, timeout=6.0) as response:
            resp_headers = {k.lower(): v for k, v in response.headers.items()}
            return response.status, resp_headers, response.read(256 * 1024)
    except HTTPError as error:
        resp_headers = {k.lower(): v for k, v in (error.headers.items() if error.headers else ())}
        return error.code, resp_headers, b""


def check_latest_release(*, force: bool = False) -> dict:
    """查询 GitHub Releases 最新版本；默认带 30 分钟缓存且网络失败时安全降级。"""
    global _update_cache
    now = time.monotonic()
    if not force:
        with _update_lock:
            if _update_cache and now - _update_cache[0] < _UPDATE_CACHE_TTL_SECONDS:
                return dict(_update_cache[1])

    headers = {"User-Agent": f"{APP_NAME}/{APP_VERSION}"}
    payload: dict | None = None
    try:
        status, _, body = _http_get(
            GITHUB_API_LATEST_URL,
            headers={**headers, "Accept": "application/vnd.github+json"},
            follow_redirects=True,
        )
        if status == 200 and body:
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, dict) and not data.get("draft") and not data.get("prerelease"):
                payload = _build_update_payload(
                    latest_version=data.get("tag_name"),
                    release_url=data.get("html_url"),
                    release_name=data.get("name"),
                    notes=data.get("body"),
                    published_at=data.get("published_at"),
                )
        if payload is None:
            _, web_headers, _ = _http_get(GITHUB_RELEASES_URL, headers=headers, follow_redirects=False)
            location = web_headers.get("location", "")
            if match := _TAG_PATH.search(location):
                tag = match.group(1)
                payload = _build_update_payload(
                    latest_version=tag,
                    release_url=f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}",
                )
            else:
                payload = _build_update_payload(latest_version=None, error="未获取到最新发行版信息")
    except (URLError, OSError, HTTPException, ValueError):
        return _build_update_payload(latest_version=None, error="无法连接 GitHub 检查更新")

    with _update_lock:
        _update_cache = (time.monotonic(), dict(payload))
    return payload
