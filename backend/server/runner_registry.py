"""管理员 API：选择服务器 Chrome / Edge 环境，并登记服务器浏览器完成的登录态。"""

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from threading import RLock

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .database import now_utc
from .models import BrowserProfile, ProxyProfile
from .runner_bootstrap import sync_collector_settings

router = APIRouter(prefix="/api/collector")
RUNNER_DIR = Path(os.environ.get("GM_RUNNER_DATA_DIR", "/var/lib/g-manager/runner"))
DEFAULT_CONFIG = RUNNER_DIR / "runner.json"
PROFILE_ROOT = Path(os.environ.get("GM_PROFILE_ROOT", "/var/lib/g-manager/profiles"))
PROXY_CREDENTIALS = RUNNER_DIR / "credentials.json"
RUNNER_FILE_LOCK = RLock()
HEARTBEAT_TTL = timedelta(seconds=60)


class RunnerRegistryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    worker_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    environments: list[int] = Field(default_factory=list, max_length=100)
    include_credentials: bool = False


class RunnerCredentialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proxy_id: int = Field(gt=0)
    username: str = Field(min_length=1, max_length=512)
    password: str = Field(min_length=1, max_length=2048)


class RunnerProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment_id: int = Field(gt=0)
    proxy_credentials: bool = False


def runner_registry(session, environment_ids: list[int]) -> dict:
    ids = sorted(set(environment_ids))
    rows = session.execute(
        select(BrowserProfile, ProxyProfile)
        .outerjoin(ProxyProfile, BrowserProfile.proxy_id == ProxyProfile.id)
        .where(BrowserProfile.deleted_at.is_(None), BrowserProfile.kind.in_(("chrome", "edge")))
        .order_by(BrowserProfile.id)
    ).all()
    selected = [(environment, proxy) for environment, proxy in rows if environment.id in ids]
    actual_ids = {environment.id for environment, _ in selected}
    if actual_ids != set(ids):
        raise ValueError("部分环境不存在或不是有效桌面环境")
    profiles = {env.external_id: env.kind for env, _ in selected}
    # 密码不在浏览器台账或 registry JSON 里；只同步代理端点。
    proxies = {
        str(proxy.id): {"host": proxy.host, "port": proxy.port, "protocol": proxy.protocol, "credentials": False}
        for _, proxy in selected if proxy and not proxy.deleted_at
    }
    bindings = {env.external_id: proxy.id for env, proxy in selected if proxy and not proxy.deleted_at}
    return {"worker_id": "server-runner", "browser_profiles": profiles,
            "adspower_profiles": [], "proxy_profiles": proxies,
            "browser_proxy_bindings": bindings}


def _write_json(path: Path, data: dict, prefix: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=prefix, suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass
        raise


def write_private_json(path: Path, data: dict, prefix: str) -> None:
    """Write non-secret runner settings readable by the API and its dedicated runner group."""
    _write_json(path, data, prefix, 0o640)


def write_private_credentials(path: Path, data: dict, prefix: str) -> None:
    """Write credential material for the dedicated runner UID only."""
    _write_json(path, data, prefix, 0o600)


def profile_ready(kind: str, external_id: str) -> bool:
    """检查服务器上是否已存在可用于启动 Chromium 的浏览器配置目录。"""
    profile = PROFILE_ROOT / kind / external_id
    return profile.is_dir() and (
        (profile / "Local State").is_file()
        or (profile / "Default").is_dir()
        or (profile / "Preferences").is_file()
    )


def heartbeat_file() -> Path:
    return DEFAULT_CONFIG.parent / "heartbeat.json"


def record_runner_heartbeat(worker_id: str) -> None:
    """记录云端运行器最近一次心跳，供管理员页面实时查看在线状态。"""
    with RUNNER_FILE_LOCK:
        write_private_json(
            heartbeat_file(),
            {"worker_id": worker_id, "last_seen_at": now_utc().isoformat()},
            ".heartbeat-",
        )


def read_runner_heartbeat() -> dict:
    """读取云端运行器心跳并判断是否在线。"""
    try:
        data = json.loads(heartbeat_file().read_text(encoding="utf-8"))
        seen_raw = data.get("last_seen_at")
        seen = datetime.fromisoformat(seen_raw) if isinstance(seen_raw, str) else None
    except (OSError, ValueError, TypeError):
        return {"online": False, "worker_id": None, "last_heartbeat_at": None}
    online = bool(seen and (now_utc() - seen) <= HEARTBEAT_TTL)
    return {
        "online": online,
        "worker_id": data.get("worker_id") if isinstance(data.get("worker_id"), str) else None,
        "last_heartbeat_at": seen_raw if isinstance(seen_raw, str) else None,
    }


def sync_runner_collector_file() -> None:
    """把当前 runner.json 与 credentials.json 同步成 collector.json，供运行器热重载。"""
    env = dict(os.environ)
    env["GM_CREDENTIAL_FILE"] = str(PROXY_CREDENTIALS)
    sync_collector_settings(DEFAULT_CONFIG, DEFAULT_CONFIG.parent / "collector.json", env)


def sync_all_server_environments(session) -> dict:
    """服务器版默认接管全部有效桌面环境，环境或代理变动后自动同步清单与采集配置。"""
    with RUNNER_FILE_LOCK:
        env_ids = list(session.scalars(select(BrowserProfile.id).where(
            BrowserProfile.deleted_at.is_(None),
            BrowserProfile.kind.in_(("chrome", "edge")),
        ).order_by(BrowserProfile.id)))
        config = runner_registry(session, env_ids)
        try:
            stored = json.loads(PROXY_CREDENTIALS.read_text(encoding="utf-8"))
            if not isinstance(stored, dict):
                stored = {}
        except (OSError, ValueError):
            stored = {}
        try:
            existing = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        old_keys = existing.get("credential_keys", {}) if isinstance(existing, dict) else {}
        kept_keys: dict[str, str] = {}
        for proxy_id, proxy_data in config["proxy_profiles"].items():
            identity = _proxy_credential_identity(
                int(proxy_id), proxy_data["host"], proxy_data["port"], proxy_data["protocol"],
            )
            if identity in stored:
                kept_keys[proxy_id] = identity
                proxy_data["credentials"] = True
            elif isinstance(old_keys, dict) and old_keys.get(proxy_id) in stored:
                kept_keys[proxy_id] = old_keys[proxy_id]
                proxy_data["credentials"] = True
        config["credential_keys"] = kept_keys
        write_private_json(DEFAULT_CONFIG, config, ".runner-")
        sync_runner_collector_file()
        return config


def sync_if_server(app_or_request, session) -> None:
    """当处于服务器模式时自动同步全部环境到运行器配置。"""
    state = getattr(app_or_request, "app", app_or_request).state
    if getattr(getattr(state, "settings", None), "deploy_mode", "local") == "server":
        sync_all_server_environments(session)
        event = getattr(state, "runner_reload", None)
        if event is not None:
            event.set()


def novnc_available() -> bool:
    """检查容器内是否已安装 noVNC 静态资源与可视化桌面工具。"""
    import shutil
    return Path("/usr/share/novnc/vnc.html").is_file() and bool(shutil.which("Xvfb") and shutil.which("x11vnc"))


def has_proxy_credential(proxy: ProxyProfile) -> bool:
    """检查服务器私有 0600 凭据文件中是否已保存该代理端点的认证信息。"""
    identity = _proxy_credential_identity(proxy.id, proxy.host, proxy.port, proxy.protocol)
    try:
        stored = json.loads(PROXY_CREDENTIALS.read_text(encoding="utf-8"))
        value = stored.get(identity) if isinstance(stored, dict) else None
        return isinstance(value, list) and len(value) == 2 and all(isinstance(x, str) and x for x in value)
    except (OSError, ValueError):
        return False


def request_runner_reload(request: Request) -> None:
    event = getattr(request.app.state, "runner_reload", None)
    if event is not None:
        event.set()


def migration_check_proxy(request: Request, proxy_id: int) -> None:
    """Ensure a credential-bearing proxy belongs to an explicitly selected server environment."""
    try:
        runner = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(409, "先选择并保存使用该代理的服务器环境。") from None
    if str(proxy_id) not in (runner.get("proxy_profiles") or {}):
        raise HTTPException(409, "先选择并保存使用该代理的服务器环境。")


@router.get("/runner/status")
def get_runner_status(request: Request):
    """返回云端运行器当前配置、已上传的浏览器资料、代理凭据就绪状态和在线心跳。"""
    try:
        runner = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
        configured = isinstance(runner, dict)
    except (OSError, ValueError):
        runner = {}
        configured = False
    selected_profiles = runner.get("browser_profiles") if isinstance(runner, dict) else {}
    selected_profiles = selected_profiles if isinstance(selected_profiles, dict) else {}
    credential_keys = runner.get("credential_keys") if isinstance(runner, dict) else {}
    credential_keys = credential_keys if isinstance(credential_keys, dict) else {}
    try:
        stored_credentials = json.loads(PROXY_CREDENTIALS.read_text(encoding="utf-8"))
        if not isinstance(stored_credentials, dict):
            stored_credentials = {}
    except (OSError, ValueError):
        stored_credentials = {}

    with request.app.state.database.read() as session:
        rows = session.scalars(select(BrowserProfile).where(
            BrowserProfile.deleted_at.is_(None),
            BrowserProfile.kind.in_(("chrome", "edge")),
        ).order_by(BrowserProfile.id)).all()
    selected_ids: list[int] = []
    profiles: dict[str, dict] = {}
    for env in rows:
        is_selected = selected_profiles.get(env.external_id) == env.kind
        if is_selected:
            selected_ids.append(env.id)
        profiles[str(env.id)] = {
            "selected": is_selected,
            "uploaded": profile_ready(env.kind, env.external_id),
            "profile_id": env.external_id,
        }
    proxy_credentials = {
        proxy_id: bool(isinstance(identity, str) and identity in stored_credentials)
        for proxy_id, identity in credential_keys.items()
    }
    beat = read_runner_heartbeat()
    return {
        "configured": configured and bool(selected_ids),
        "worker_id": beat["worker_id"] or (runner.get("worker_id") if isinstance(runner, dict) else None) or "server-runner",
        "online": beat["online"],
        "last_heartbeat_at": beat["last_heartbeat_at"],
        "selected_environment_ids": selected_ids,
        "profiles": profiles,
        "proxy_credentials": proxy_credentials,
    }


@router.post("/runner/registry")
def save_runner_registry(data: RunnerRegistryInput, request: Request):
    with RUNNER_FILE_LOCK:
        with request.app.state.database.read() as session:
            available = {row.id for row in session.scalars(select(BrowserProfile).where(
                BrowserProfile.deleted_at.is_(None), BrowserProfile.kind.in_(("chrome", "edge"))))}
            if set(data.environments) - available:
                raise HTTPException(422, "部分环境不存在或不是桌面环境。")
            try:
                config = runner_registry(session, data.environments)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
        try:
            existing = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        selected_proxies = set(config["proxy_profiles"])
        old_credential_keys = existing.get("credential_keys", {})
        kept_keys = {
            key: value for key, value in old_credential_keys.items() if key in selected_proxies
        } if isinstance(old_credential_keys, dict) else {}
        config["credential_keys"] = kept_keys
        for proxy_id in kept_keys:
            if proxy_id in config["proxy_profiles"]:
                config["proxy_profiles"][proxy_id]["credentials"] = True
        write_private_json(DEFAULT_CONFIG, config, ".runner-")
        sync_runner_collector_file()
    request_runner_reload(request)
    return {"saved": True, "count": len(config["browser_profiles"]),
            "credentials": False, "needs_profile_import": bool(config["browser_profiles"])}


@router.post("/runner/profile/{profile_id}")
def upload_runner_profile(
    profile_id: str, request: Request,
    environment_id: int = Form(...), archive: UploadFile = File(...),
):
    """上传一个用户明确选择的浏览器配置归档；流式写入，拒绝绝对路径和路径穿越。"""
    from re import fullmatch
    import tarfile
    import zipfile
    import shutil

    if not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", profile_id):
        raise HTTPException(422, "浏览器配置 ID 格式无效。")
    try:
        runner = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(409, "先选择并保存该服务器环境。") from None
    if profile_id not in (runner.get("browser_profiles") or {}):
        raise HTTPException(409, "先选择并保存该服务器环境。")
    with request.app.state.database.read() as session:
        environment = session.scalar(select(BrowserProfile).where(
            BrowserProfile.external_id == profile_id, BrowserProfile.deleted_at.is_(None),
             BrowserProfile.kind.in_(("chrome", "edge"))))
    if not environment or environment.id != environment_id:
        raise HTTPException(404, "找不到对应的有效浏览器环境。")
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > 2 * 1024 * 1024 * 1024:
                raise HTTPException(413, "浏览器配置超过 2 GiB。")
        except ValueError:
            raise HTTPException(400, "上传长度无效。") from None
    base = PROFILE_ROOT / environment.kind
    base.mkdir(parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    RUNNER_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".profile-upload-", suffix=".archive", dir=RUNNER_DIR)
    os.chmod(temp, 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            shutil.copyfileobj(archive.file, output, length=1024 * 1024)
        target = base / profile_id
        staging = base / ("." + profile_id + ".incoming")
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(mode=0o700)
        try:
            try:
                if zipfile.is_zipfile(temp):
                    opened_archive = zipfile.ZipFile(temp)
                    raw_members = opened_archive.infolist()
                    names = [(item.filename, item.file_size, item.is_dir(), item.external_attr >> 16,
                              lambda name=item.filename: opened_archive.open(name)) for item in raw_members]
                else:
                    opened_archive = tarfile.open(temp, "r:*")
                    raw_members = opened_archive.getmembers()
                    names = [(item.name, item.size, item.isdir(), item.mode,
                              lambda member=item: opened_archive.extractfile(member)) for item in raw_members]
            except (zipfile.BadZipFile, tarfile.TarError, EOFError):
                raise HTTPException(422, "无法解析浏览器配置归档，请上传有效的 ZIP 或 TAR 文件。") from None
            try:
                total = 0
                for name, size, is_dir, mode, _ in names:
                    parts = Path(name).parts
                    if Path(name).is_absolute() or ".." in parts or (mode & 0o170000 and mode & 0o170000 not in (0, 0o100000, 0o040000)):
                        raise HTTPException(422, "浏览器配置归档含不安全的路径或文件类型。")
                    if not is_dir:
                        total += max(0, size)
                if total > 2 * 1024 * 1024 * 1024:
                    raise HTTPException(413, "浏览器配置超过 2 GiB。")
                for name, size, is_dir, _, opener in names:
                    destination = staging.joinpath(*Path(name).parts)
                    if not destination.resolve().is_relative_to(staging.resolve()):
                        raise HTTPException(422, "浏览器配置归档含路径穿越。")
                    if is_dir:
                        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
                    else:
                        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        source = opener()
                        if source is None:
                            raise HTTPException(422, "浏览器配置归档内容不完整。")
                        with source, destination.open("wb") as output:
                            shutil.copyfileobj(source, output, length=1024 * 1024)
                        os.chmod(destination, 0o600)
            finally:
                opened_archive.close()
            # 浏览器上下文需直接位于 profile 根目录；若归档有单一顶层目录则剥掉它。
            children = list(staging.iterdir())
            if len(children) == 1 and children[0].is_dir():
                inner = children[0]
                moved = base / ("." + profile_id + ".expanded")
                if moved.exists(): shutil.rmtree(moved)
                os.replace(inner, moved)
                staging.rmdir(); staging = moved
            for directory, subdirs, files in os.walk(staging):
                os.chmod(directory, 0o700)
                for filename in files:
                    os.chmod(Path(directory) / filename, 0o600)
            if target.exists():
                shutil.rmtree(target)
            os.replace(staging, target)
        except BaseException:
            if staging.exists(): shutil.rmtree(staging)
            raise
    finally:
        try: os.unlink(temp)
        except FileNotFoundError: pass
    request_runner_reload(request)
    return {"uploaded": True, "kind": environment.kind, "profile_id": profile_id}


def _proxy_credential_identity(proxy_id: int, host: str, port: int, protocol: str) -> str:
    """与 collector.proxy.credential_identity 保持一致的端点作用域键。"""
    from hashlib import sha256
    from ipaddress import ip_address
    try:
        normalized_host = str(ip_address(host.strip("[]")))
    except ValueError:
        normalized_host = host.rstrip(".").lower()
    address = f"{protocol}:{normalized_host}:{port}"
    return f"{proxy_id}-{sha256(address.encode('utf-8')).hexdigest()[:20]}"


@router.post("/runner/credentials")
def save_runner_credentials(data: RunnerCredentialInput, request: Request):
    """显式提供代理凭据，仅写入 runner 卷内 0600 文件，不进入台账。"""
    server_mode = getattr(request.app.state.settings, "deploy_mode", "local") == "server"
    if not server_mode:
        migration_check_proxy(request, data.proxy_id)

    with request.app.state.database.read() as session:
        proxy = session.get(ProxyProfile, data.proxy_id)
        if not proxy or proxy.deleted_at:
            raise HTTPException(404, "代理不存在。")
        identity = _proxy_credential_identity(proxy.id, proxy.host, proxy.port, proxy.protocol)
    with RUNNER_FILE_LOCK:
        try:
            current = json.loads(PROXY_CREDENTIALS.read_text(encoding="utf-8"))
        except FileNotFoundError:
            current = {}
        except (OSError, ValueError):
            raise HTTPException(500, "代理凭据存储不可读取。") from None
        current[identity] = [data.username, data.password]
        write_private_credentials(PROXY_CREDENTIALS, current, ".credentials-")
        if server_mode:
            with request.app.state.database.read() as session:
                sync_all_server_environments(session)
        else:
            runner = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
            proxy_rows = runner.get("proxy_profiles") or {}
            if str(proxy.id) not in proxy_rows:
                raise HTTPException(409, "先选择并保存使用该代理的服务器环境。")
            proxy_rows[str(proxy.id)]["credentials"] = True
            runner["credential_keys"] = {**(runner.get("credential_keys") or {}), str(proxy.id): identity}
            write_private_json(DEFAULT_CONFIG, runner, ".runner-")
            sync_runner_collector_file()
    request_runner_reload(request)
    return {"saved": True, "proxy_id": proxy.id}
