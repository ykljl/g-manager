"""把用户选定的 Mihomo 节点映射为本机专用 SOCKS 入口。"""

from pathlib import Path  # 标准库。将配置及内核保留在项目的受保护目录。
from secrets import token_urlsafe  # 标准库。为每个回环代理生成独立凭据。
from subprocess import TimeoutExpired  # 标准库。测试内核退出后才能删除临时配置。
from socket import socket, create_connection  # 标准库。分配端口并确认内核已经监听。
from time import monotonic, sleep  # 标准库。限制启动等待。
import subprocess  # 标准库。以无窗口进程运行本机代理内核。

import yaml  # PyYAML。仅加载安全数据类型和明确选中的节点。

from .settings import RUNTIME_DIR

HOME = RUNTIME_DIR / "mihomo"
ENGINE = HOME / "mihomo.exe"
SUPPORTED = {
    "http", "socks5", "ss", "ssr", "vmess", "vless", "trojan", "hysteria", "hysteria2",
    "tuic", "wireguard", "anytls", "snell", "mieru", "ssh",
}
MAX_FILE = 4 * 1024 * 1024


def parse_nodes(data: bytes) -> list[dict]:
    """读取 Mihomo YAML 的 proxies 列表。全局配置、规则和脚本不进入运行时。"""
    if len(data) > MAX_FILE:
        raise ValueError("配置超出 4 MB")
    try:
        # 节点配置无需 YAML 别名，拒绝循环引用及别名扩展。
        if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for token in yaml.scan(data)):
            raise ValueError("节点文件请使用不含 YAML 锚点的配置")
        document = yaml.safe_load(data)
    except yaml.YAMLError:
        raise ValueError("无法读取 Mihomo YAML") from None
    raw = document.get("proxies") if isinstance(document, dict) else None
    if not isinstance(raw, list) or len(raw) > 2000:
        raise ValueError("需要含 proxies 列表的 Mihomo YAML（最多 2000 项）")
    nodes = []
    for node in raw:
        if not isinstance(node, dict) or node.get("type") not in SUPPORTED:
            continue
        name, host, port = node.get("name"), node.get("server"), node.get("port")
        if isinstance(name, str) and isinstance(host, str) and type(port) is int and 0 < port < 65536:
            nodes.append(node)
    if not nodes:
        raise ValueError("没有找到可用的节点")
    return nodes


class LocalCores:
    """维护应用建立的代理子进程。外部域名始终走选中的节点。"""

    def __init__(self, home: Path = HOME):
        self.home = home
        self.processes = {}

    def prepare(self, node: dict) -> dict:
        """保存一个节点，启动其本机端口，仅将脱敏端点返回界面。"""
        if not ENGINE.is_file():
            raise ValueError("请在软件中选择 Mihomo 内核后再导入节点")
        with socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        user, password = "g-manager", token_urlsafe(24)
        directory = self.home / str(port)
        directory.mkdir()
        # 直接设置最终匹配规则，避免使用导入配置里的 DIRECT、TUN 或系统代理。
        selected = {key: value for key, value in node.items()
                    if not key.startswith("_") and key not in {"name", "dialer-proxy", "interface-name", "routing-mark"}}
        selected["name"] = "selected"
        config = {"allow-lan": False, "bind-address": "127.0.0.1", "socks-port": port,
                  "authentication": [f"{user}:{password}"], "mode": "rule", "log-level": "silent",
                  "proxies": [selected], "rules": ["MATCH,selected"]}
        (directory / "config.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        self.ensure(port)
        return {"name": str(node["name"])[:80], "host": "127.0.0.1", "port": port,
                "protocol": "socks5h", "provider": node.get("_provider", "Mihomo · " + node["type"].upper())}

    def credentials(self, port: int):
        """读取本应用创建的回环节点鉴权；不接触外部代理资料。"""
        path = self.home / str(port) / "config.yaml"
        if not path.is_file():
            return None
        row = yaml.safe_load(path.read_text(encoding="utf-8"))["authentication"][0]
        return tuple(row.split(":", 1))

    def ensure(self, port: int):
        """重启后按原端口启动，不修改 Windows 的全局网络配置。"""
        path = self.home / str(port)
        config = path / "config.yaml"
        if not config.is_file() or not ENGINE.is_file():
            raise ValueError("该节点的本机内核或配置文件不可用")
        current = self.processes.get(port)
        if current and current.poll() is None:
            return
        process = subprocess.Popen([str(ENGINE), "-d", str(path), "-f", str(config)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        self.processes[port] = process
        until = monotonic() + 6
        while monotonic() < until and process.poll() is None:
            try:
                with create_connection(("127.0.0.1", port), timeout=0.25):
                    return
            except OSError:
                sleep(0.08)
        if process.poll() is None:
            process.terminate()
        raise ValueError("Mihomo 启动失败，请核对节点参数或监听端口")

    def close(self):
        """只停止当前应用启动的代理进程。"""
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
