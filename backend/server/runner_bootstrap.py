"""把服务器上的运行器清单合并成采集端配置，容器启动时执行一次。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile

DEFAULT_CONFIG = Path(os.environ.get("GM_RUNNER_CONFIG", "/var/lib/g-manager/runner/runner.json"))
DEFAULT_SETTINGS = Path(os.environ.get("GM_COLLECTOR_SETTINGS", "/var/lib/g-manager/runner/collector.json"))
PROFILE_ID = re.compile(r"(?!(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\Z)[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z", re.IGNORECASE)
BROWSER_KINDS = {"chrome", "edge"}


def build(config: dict, environment: dict[str, str]) -> dict:
    """只接受清单里的浏览器和代理，云端地址由容器环境决定。"""
    if not isinstance(config, dict):
        raise ValueError("运行器清单必须是 JSON 对象")
    profiles = config.get("browser_profiles") or {}
    proxies = config.get("proxy_profiles") or {}
    bindings = config.get("browser_proxy_bindings") or {}
    if not isinstance(profiles, dict) or not all(
        isinstance(key, str) and PROFILE_ID.fullmatch(key) and isinstance(value, str) and value in BROWSER_KINDS
        for key, value in profiles.items()
    ):
        raise ValueError("browser_profiles 必须是合法的配置ID -> chrome/edge")
    if not isinstance(proxies, dict) or not all(
        isinstance(key, str) and key.isascii() and key.isdecimal() and 0 < int(key) < 2**63 and isinstance(value, dict)
        for key, value in proxies.items()
    ):
        raise ValueError("proxy_profiles 必须是 代理ID -> 代理条目")
    if not isinstance(bindings, dict) or not all(
        isinstance(key, str) and key in profiles and type(value) is int and str(value) in proxies
        for key, value in bindings.items()
    ):
        raise ValueError("browser_proxy_bindings 必须是已选配置ID -> 已选代理ID")
    proxies = json.loads(json.dumps(proxies))
    credentials = config.get("credential_keys") or {}
    if not isinstance(credentials, dict):
        raise ValueError("credential_keys 必须是对象")
    credential_path = Path(environment.get("GM_CREDENTIAL_FILE", "/var/lib/g-manager/runner/credentials.json"))
    try:
        stored = json.loads(credential_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        stored = {}
    if not isinstance(stored, dict):
        raise ValueError("credentials 文件格式无效")
    mapped = {}
    for proxy_id, identity in credentials.items():
        if proxy_id not in proxies or not isinstance(identity, str) or identity not in stored:
            continue
        value = stored[identity]
        if not isinstance(value, list) or len(value) != 2 or not all(isinstance(item, str) and item for item in value):
            raise ValueError("代理凭据格式无效")
        mapped[proxy_id] = value
        proxies[proxy_id]["credentials"] = True
    # Keep the private credential file on the persistent runner volume; the API never reads its contents.
    worker_id = environment.get("GM_WORKER_ID") or config.get("worker_id") or "server-runner"
    if not isinstance(worker_id, str) or not PROFILE_ID.fullmatch(worker_id):
        raise ValueError("worker_id 格式无效")
    result = {
        "worker_id": worker_id,
        "cloud_url": environment.get("GM_CLOUD_URL") or "http://127.0.0.1:8000",
        "poll_seconds": int(environment.get("GM_RUNNER_POLL_SECONDS") or 10),
        "windows_notifications": False,
        "browser_profiles": profiles,
        "adspower_profiles": [],
        "proxy_profiles": proxies,
        "browser_proxy_bindings": bindings,
        "proxy_credentials": mapped,
    }
    return result


def write(settings: dict, destination: Path) -> None:
    """原子写入 0600 配置，避免运行中的采集端读到半份文件。"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".collector-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(settings, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "posix":
            os.chmod(temporary, 0o600)
        os.replace(temporary, destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def sync_collector_settings(
    config_path: Path | None = None,
    settings_path: Path | None = None,
    environment: dict[str, str] | None = None,
) -> dict:
    """从 runner.json 与私有凭据文件原子重建 collector.json。"""
    env = dict(os.environ) if environment is None else environment
    source = config_path or Path(env.get("GM_RUNNER_CONFIG") or DEFAULT_CONFIG)
    target = settings_path or Path(env.get("GM_COLLECTOR_SETTINGS") or DEFAULT_SETTINGS)
    config = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {}
    if not isinstance(config, dict):
        raise ValueError("运行器清单必须是 JSON 对象")
    settings = build(config, env)
    write(settings, target)
    return settings


def main() -> int:
    config_path = Path(os.environ.get("GM_RUNNER_CONFIG") or DEFAULT_CONFIG)
    settings_path = Path(os.environ.get("GM_COLLECTOR_SETTINGS") or DEFAULT_SETTINGS)
    try:
        settings = sync_collector_settings(config_path, settings_path)
    except (OSError, ValueError) as error:
        print(f"运行器配置无法生成：{error}", file=sys.stderr)
        return 1
    print(
        f"运行器配置已写入 {settings_path}：浏览器 {len(settings['browser_profiles'])} 个，"
        f"代理 {len(settings['proxy_profiles'])} 条，绑定 {len(settings['browser_proxy_bindings'])} 条。",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
