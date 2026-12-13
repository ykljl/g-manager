"""在本机管理 Chrome / Edge 独立配置及采集进程的 Tkinter 界面。"""

from __future__ import annotations

import argparse  # 标准库。脚本可指定现有本机配置及环境文件。
from contextlib import contextmanager, suppress  # 标准库。释放写锁，并处理退出过程中的短管道。
from dataclasses import asdict, replace  # 标准库。转换非秘密端点字段，并为同步选择实际后台地址。
import json  # 标准库。保留已有配置中的云端、代理与 AdsPower 设置。
import msvcrt  # Windows 标准库。不同窗口共享配置文件的进程间写锁。
import os  # 标准库。构造采集子进程环境，原子替换 JSON。
import ssl  # 标准库。按采集端配置验证远端后台的 HTTPS 证书。
from pathlib import Path  # 标准库。验证选择的文件在项目本机运行目录内。
from queue import Empty, Queue  # 标准库。把后台日志传给 Tk 主线程。
import subprocess  # 标准库。运行项目现有采集程序，不将令牌写入命令行。
import sys  # 标准库。采集子进程使用与桌面客户端相同的 Python。
from tempfile import NamedTemporaryFile, TemporaryDirectory  # 标准库。配置同目录临时文件及独立冒烟环境。
from threading import Thread  # 标准库。读取子进程输出时保持窗口响应。
import tkinter as tk  # 标准库。创建原生 Windows 桌面窗口。
from tkinter import filedialog, messagebox, ttk  # 标准库。文件选择、状态提醒和系统主题控件。

import webbrowser  # Python 标准库。用默认浏览器打开经校验的后台地址。

from .proxy import save_credential
from .worker import CloudClient, WorkerError
from .settings import (
    CollectorError, DEFAULT_SETTINGS, PACKAGED, PROFILE_ID, PROJECT_ROOT, PROXY_PROTOCOLS, ProxySettings, RUNTIME_DIR,
    load_settings, proxy_settings, validate_endpoint,
)

COLLECTOR_ENV_KEYS = {"GM_COLLECTOR_TOKEN", "GM_CLOUD_URL", "GM_ADSPOWER_API_KEY", "GM_COLLECTOR_CA_FILE"}
COLLECTOR_ROOT = PROJECT_ROOT / "collector"
ASSET_ROOT = Path(__file__).resolve().parent if PACKAGED else COLLECTOR_ROOT
OCI_URL = os.environ.get("GM_CLOUD_URL", "").strip().rstrip("/") or "https://your-server.example"
BROWSERS = {"Chrome": "chrome", "Edge": "edge"}


def local_file(path: Path, *, environment: bool = False) -> Path:
    """验证选中的文件位于受保护的本机运行目录中。"""
    candidate = path.absolute()
    resolved = candidate.resolve()
    in_runtime = resolved.is_relative_to(RUNTIME_DIR)
    allowed = in_runtime if environment else in_runtime and resolved.suffix.lower() == ".json"
    if not allowed or candidate != resolved or not resolved.is_file():
        accepted = ".local 内已有的环境文件" if environment else ".local 内已有的 JSON 配置"
        raise ValueError(f"请选择{accepted}。")
    return resolved


def read_environment(path: Path | None) -> dict[str, str]:
    """读取允许传给采集端的环境字段。保留进程已有设置，绝不执行文件中的代码。"""
    environment = {
        key: value for key, value in os.environ.items()
        if not key.startswith("GM_") or key in COLLECTOR_ENV_KEYS
    }
    if path is None:
        return environment
    source = local_file(path, environment=True)
    if source.stat().st_size > 64 * 1024:
        raise ValueError("环境文件太大，无法加载。")
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        key, equal, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not equal or key not in COLLECTOR_ENV_KEYS:
            continue
        if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        environment[key] = value
    return environment


@contextmanager
def configuration_lock(path: Path):
    """锁住同一设置文件的写入，避免两个桌面窗口互相覆盖新增配置。"""
    lock = path.with_name(f".{path.name}.lock")
    if lock.is_symlink():
        raise ValueError("本机配置写锁存在路径重定向。")
    with lock.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError("另一个窗口正在保存此配置，请稍后再试。") from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def replace_configuration(target: Path, original: dict) -> None:
    """在持有锁时写入同目录临时文件，并原子替换原有配置。"""
    temporary = None
    try:
        with NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", prefix=f".{target.name}.",
            suffix=".tmp", dir=target.parent, delete=False,
        ) as output:
            temporary = Path(output.name)
            json.dump(original, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def add_profile(path: Path, profile_id: str, kind: str) -> None:
    """保存一个独立 Chrome 或 Edge ID。检查重复，保留其他字段，原子替换 JSON。"""
    if not PROFILE_ID.fullmatch(profile_id) or kind not in BROWSERS.values():
        raise ValueError("配置 ID 使用 1 至 64 个字母、数字、短横线或下划线，首位使用字母或数字。")
    target = local_file(path)
    with configuration_lock(target):
        # 锁定后重新读文件，包含窗口打开后其他编辑器已经保存的配置。
        settings = load_settings(target)
        if profile_id.casefold() in {key.casefold() for key in settings.browser_profiles}:
            raise ValueError("配置 ID 已存在。")
        original = json.loads(target.read_text(encoding="utf-8-sig"))
        profiles = original.setdefault("browser_profiles", {})
        profiles[profile_id] = kind
        replace_configuration(target, original)


def save_environment(path: Path, profile_id: str, kind: str, proxy_id: int | None, endpoint: dict | None) -> None:
    """批准一个确定的代理端点并绑定所选配置，JSON 中没有代理用户名或密码。"""
    if not PROFILE_ID.fullmatch(profile_id) or kind not in BROWSERS.values():
        raise ValueError("后台浏览器配置 ID 或类型无法用于本机 Chrome 和 Edge。")
    if proxy_id is not None and not 0 < proxy_id < 2**63:
        raise ValueError("请填写管理后台中的正整数代理 ID。")
    approved = proxy_settings(endpoint or {}) if proxy_id is not None else None
    target = local_file(path)
    with configuration_lock(target):
        settings = load_settings(target)
        collision = next((name for name in settings.browser_profiles if name.casefold() == profile_id.casefold()), None)
        if collision is not None and (collision != profile_id or settings.browser_profiles[collision] != kind):
            raise ValueError("本机已有相同 ID 的不同浏览器配置，请核对后台绑定。")
        original = json.loads(target.read_text(encoding="utf-8-sig"))
        original.setdefault("browser_profiles", {})[profile_id] = kind
        bindings = original.setdefault("browser_proxy_bindings", {})
        if approved:
            original.setdefault("proxy_profiles", {})[str(proxy_id)] = asdict(approved)
            bindings[profile_id] = proxy_id
        else:
            bindings.pop(profile_id, None)
        replace_configuration(target, original)


def save_proxy_approval(path: Path, proxy_id: int, configuration: ProxySettings) -> None:
    """保存一条已确认的代理端点，账号密码由 Windows 凭据库管理。"""
    if type(proxy_id) is not int or not 0 < proxy_id < 2**63:
        raise ValueError("代理台账编号无效。")
    target = local_file(path)
    with configuration_lock(target):
        original = json.loads(target.read_text(encoding="utf-8-sig"))
        original.setdefault("proxy_profiles", {})[str(proxy_id)] = asdict(configuration)
        replace_configuration(target, original)


def worker_process(options: list[str], environment: dict, stdin) -> subprocess.Popen:
    """在源码和 EXE 模式使用相同入口，浏览器监督进程与采集子进程均不打开控制台。"""
    executable = Path(sys.executable)
    command = [str(executable.with_name("g-manager-worker.exe"))] if PACKAGED else [sys.executable, "-m", "gm_collector"]
    # 冻结后的 EXE 不理会 PYTHONUTF8，中文日志要显式指定标准输出编码，否则窗口里是乱码。
    environment.update(PYTHONUNBUFFERED="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return subprocess.Popen(
        [*command, *options], cwd=PROJECT_ROOT if PACKAGED else COLLECTOR_ROOT,
        env=environment, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
    )


class ClientWindow:
    """显示本机浏览器配置、环境文件及采集状态。所有 Tk 操作在主线程执行。"""

    def __init__(self, root: tk.Tk, config_path: Path, env_path: Path | None) -> None:
        self.root = root
        self.config_path = local_file(config_path)
        self.env_path = local_file(env_path, environment=True) if env_path else None
        self.settings = load_settings(self.config_path)
        self.process: subprocess.Popen | None = None
        self.manual_processes: dict[str, subprocess.Popen] = {}
        self.outputs: Queue[str] = Queue()
        self.cloud_results: Queue[list[dict] | None] = Queue()
        self.importing = False
        self.closing = False
        self.stopping = False
        self.profile_id = tk.StringVar()
        self.browser = tk.StringVar(value="Chrome")
        self.status = tk.StringVar(value="采集未启动")
        self.config_display = tk.StringVar()
        self.env_display = tk.StringVar()
        self.dashboard_address = tk.StringVar()
        self.root.title("G Manager · Google 账号地区核验")
        icon_path = ASSET_ROOT / "g-manager.png" if PACKAGED else PROJECT_ROOT / "frontend" / "public" / "g-manager.png"
        if icon_path.is_file():
            self.icon = tk.PhotoImage(file=str(icon_path))
            self.root.iconphoto(True, self.icon)
        self.root.geometry("870x655")
        self.root.minsize(710, 570)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.build_ui()
        self.reload_profiles()
        self.root.after(150, self.poll_status)

    def build_ui(self) -> None:
        """创建配置栏、浏览器列表、采集控制和实时诊断日志。"""
        frame = ttk.Frame(self.root, padding=(22, 15, 22, 16))
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(3, weight=3, minsize=150)
        frame.rowconfigure(5, weight=2, minsize=85)

        ttk.Label(frame, text="Google 账号地区核验", font=("Microsoft YaHei UI", 18, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 5)
        )
        ttk.Label(frame, text="为每个账号建立独立浏览器配置，在浏览器中登录后关闭窗口，再启动采集。").grid(
            row=1, column=0, sticky="w", pady=(0, 11)
        )
        connection = ttk.LabelFrame(frame, text="本机连接配置", padding=(10, 4, 10, 7))
        connection.grid(row=2, column=0, sticky="ew", pady=(0, 9))
        connection.columnconfigure(1, weight=1)
        ttk.Label(connection, text="管理后台").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=5)
        ttk.Label(connection, textvariable=self.dashboard_address).grid(row=2, column=1, sticky="w")
        links = ttk.Frame(connection)
        links.grid(row=2, column=2, sticky="e")
        ttk.Button(links, text="打开管理后台", command=self.open_dashboard).pack(side="left", padx=(0, 6))
        ttk.Label(connection, text="配置文件").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        ttk.Label(connection, textvariable=self.config_display).grid(row=0, column=1, sticky="w")
        self.config_button = ttk.Button(connection, text="选择配置", command=self.choose_config)
        self.config_button.grid(row=0, column=2, padx=(12, 0), pady=3)
        ttk.Label(connection, text="令牌来源").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=3)
        ttk.Label(connection, textvariable=self.env_display).grid(row=1, column=1, sticky="w")
        self.env_button = ttk.Button(connection, text="选择环境文件", command=self.choose_environment)
        self.env_button.grid(row=1, column=2, padx=(12, 0), pady=3)

        profiles = ttk.LabelFrame(frame, text="独立浏览器配置", padding=(10, 7, 10, 10))
        profiles.grid(row=3, column=0, sticky="nsew")
        profiles.columnconfigure(0, weight=1)
        profiles.rowconfigure(0, weight=1)
        self.rows = ttk.Treeview(profiles, columns=("id", "browser", "proxy"), show="headings", height=6, selectmode="browse")
        self.rows.heading("id", text="配置 ID")
        self.rows.heading("browser", text="浏览器")
        self.rows.heading("proxy", text="本机代理绑定")
        self.rows.column("id", width=320, minwidth=130)
        self.rows.column("browser", width=130, minwidth=80, stretch=False, anchor="center")
        self.rows.column("proxy", width=130, minwidth=90, stretch=False, anchor="center")
        self.rows.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(profiles, orient="vertical", command=self.rows.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.rows.configure(yscrollcommand=scrollbar.set)
        self.rows.bind("<<TreeviewSelect>>", lambda _event: self.update_buttons())

        actions = ttk.Frame(profiles)
        actions.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(9, 0))
        ttk.Label(actions, text="新配置 ID").pack(side="left")
        self.profile_entry = ttk.Entry(actions, textvariable=self.profile_id, width=22)
        self.profile_entry.pack(side="left", padx=6)
        self.browser_box = ttk.Combobox(actions, textvariable=self.browser, values=tuple(BROWSERS), width=9, state="readonly")
        self.browser_box.pack(side="left", padx=(0, 6))
        self.add_button = ttk.Button(actions, text="添加配置", command=self.create_profile)
        self.add_button.pack(side="left")
        self.open_button = ttk.Button(actions, text="打开选中配置登录", command=self.open_profile)
        self.open_button.pack(side="right")
        self.proxy_button = ttk.Button(actions, text="批准并绑定代理", command=self.configure_proxy)
        self.proxy_button.pack(side="right", padx=(0, 6))
        self.sync_button = ttk.Button(profiles, text="导入云端环境", command=self.fetch_cloud_environments)
        self.sync_button.grid(row=2, column=0, sticky="w", pady=(7, 0))

        operation = ttk.Frame(frame)
        operation.grid(row=4, column=0, sticky="ew", pady=(11, 5))
        self.start_button = ttk.Button(operation, text="启动采集", command=self.start_worker)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(operation, text="停止采集", command=self.stop_worker)
        self.stop_button.pack(side="left", padx=(7, 12))
        ttk.Label(operation, textvariable=self.status).pack(side="left")
        ttk.Label(operation, text="采集日志").pack(side="right")

        self.log = tk.Text(frame, height=7, wrap="word", state="disabled", background="#f3f5f8",
                           foreground="#24334b", relief="flat", padx=8, pady=6)
        self.log.grid(row=5, column=0, sticky="nsew")

    def reload_profiles(self, preferred: str | None = None) -> None:
        """从本机 JSON 刷新浏览器配置编号，保留当前选择。"""
        selected = preferred or next(iter(self.rows.selection()), None)
        self.settings = load_settings(self.config_path)
        for row in self.rows.get_children():
            self.rows.delete(row)
        for name, kind in sorted(self.settings.browser_profiles.items(), key=lambda pair: pair[0].casefold()):
            proxy_id = self.settings.browser_proxy_bindings.get(name)
            self.rows.insert("", "end", iid=name, values=(name, "Chrome" if kind == "chrome" else "Edge",
                                                            f"#{proxy_id}" if proxy_id is not None else "未绑定"))
        if selected and self.rows.exists(selected):
            self.rows.selection_set(selected)
            self.rows.see(selected)
        self.config_display.set(str(self.config_path.relative_to(PROJECT_ROOT)))
        self.env_display.set(str(self.env_path.relative_to(PROJECT_ROOT)) if self.env_path else "当前进程环境")
        self.refresh_dashboard()
        self.update_buttons()

    def refresh_dashboard(self) -> None:
        """显示当前选定连接的公开地址。地址无效时提示检查配置。"""
        try:
            self.dashboard_address.set(self.dashboard_url())
        except (OSError, ValueError):
            self.dashboard_address.set("连接配置无效")

    def dashboard_url(self) -> str:
        """从当前环境配置取得同一后台地址，打开链接前校验 HTTPS 或本机回环。"""
        environment = read_environment(self.env_path)
        return validate_endpoint(environment.get("GM_CLOUD_URL") or self.settings.cloud_url)

    def open_dashboard(self) -> None:
        """由用户点击打开已配置的后台，URL 中没有令牌或查询参数。"""
        try:
            if not webbrowser.open_new_tab(self.dashboard_url()):
                raise OSError("浏览器启动失败")
        except (OSError, ValueError):
            messagebox.showerror("无法打开后台", "请检查本机浏览器和后台连接配置。", parent=self.root)

    def update_buttons(self) -> None:
        """采集正在运行时暂停编辑和交互登录，避免同一浏览器配置被同时使用。"""
        active = self.process is not None
        common = "disabled" if active or self.closing or self.importing else "normal"
        for widget in (self.config_button, self.env_button, self.profile_entry, self.add_button, self.start_button):
            widget.configure(state=common)
        self.browser_box.configure(state="disabled" if common == "disabled" else "readonly")
        selected = next(iter(self.rows.selection()), None)
        for button in (self.open_button, self.proxy_button):
            button.configure(state=common if selected and selected not in self.manual_processes else "disabled")
        self.sync_button.configure(state="disabled" if self.importing else common)
        self.stop_button.configure(state="normal" if active and not self.stopping else "disabled")

    def choose_config(self) -> None:
        """由用户选择项目 .local 中已存在的 JSON。"""
        selected = filedialog.askopenfilename(parent=self.root, title="选择本机采集配置", initialdir=RUNTIME_DIR,
                                              filetypes=(("采集端 JSON", "*.json"),))
        if not selected:
            return
        try:
            path = local_file(Path(selected))
            load_settings(path)
            self.config_path = path
            self.reload_profiles()
        except (OSError, ValueError):
            messagebox.showerror("无法加载配置", "请选择项目 .local 下有效的采集端 JSON 文件。", parent=self.root)

    def choose_environment(self) -> None:
        """由用户选择令牌文件，文件内容不进界面和日志。"""
        selected = filedialog.askopenfilename(parent=self.root, title="选择本机采集环境文件", initialdir=RUNTIME_DIR,
                                              filetypes=(("环境文件", ("*.env", ".env")), ("所有文件", "*.*")))
        if not selected:
            return
        try:
            path = local_file(Path(selected), environment=True)
            read_environment(path)
            self.env_path = path
            self.env_display.set(str(path.relative_to(PROJECT_ROOT)))
            self.refresh_dashboard()
        except (OSError, ValueError):
            messagebox.showerror("无法加载环境文件", "请选择项目 .local 内的环境文件。", parent=self.root)

    def create_profile(self) -> None:
        """保存新增 ID。用户后续主动打开时才创建浏览器数据目录。"""
        value = self.profile_id.get().strip()
        try:
            add_profile(self.config_path, value, BROWSERS[self.browser.get()])
            self.profile_id.set("")
            self.reload_profiles(value)
        except ValueError as error:
            # 当前提示来自固定的配置校验文本，不显示原始 JSON 或环境值。
            messagebox.showerror("无法添加配置", str(error), parent=self.root)
        except OSError:
            messagebox.showerror("无法添加配置", "本机配置文件不可写。", parent=self.root)

    def fetch_cloud_environments(self) -> None:
        """用采集令牌读取可导入的云端环境，不上传本机浏览器和代理凭据。"""
        try:
            environment = read_environment(self.env_path)
            token = environment.get("GM_COLLECTOR_TOKEN", "").strip()
            if not token:
                raise ValueError("采集令牌没有配置")
            settings = replace(self.settings, cloud_url=self.dashboard_url())
        except (OSError, ValueError):
            messagebox.showerror("无法同步", "请先选择有效的后台地址和采集令牌文件。", parent=self.root)
            return

        def fetch() -> None:
            """在后台线程进行只读网络请求，Tk 控件更新交给主线程。"""
            try:
                ca_file = environment.get("GM_COLLECTOR_CA_FILE")
                verify = ssl.create_default_context(cafile=ca_file) if ca_file else True
                rows = CloudClient(settings, token, verify=verify).request("GET", "/api/collector/environments").get(
                    "environments"
                )
                self.cloud_results.put(rows if isinstance(rows, list) else None)
            except (OSError, ValueError, WorkerError):
                self.cloud_results.put(None)

        self.importing = True
        self.update_buttons()
        Thread(target=fetch, daemon=True).start()

    def choose_cloud_environment(self, rows: list[dict]) -> None:
        """让用户选择一个云端环境，再展示并明确批准绑定参数。"""
        options = {
            f'#{row.get("id")}  {row.get("name", "")}  [{row["kind"]}/{row["external_id"]}]': row
            for row in rows if isinstance(row, dict) and row.get("kind") in BROWSERS.values()
            and isinstance(row.get("external_id"), str) and PROFILE_ID.fullmatch(row["external_id"])
            and "proxy" in row
        }
        if not options:
            messagebox.showinfo("没有可导入环境", "请先在管理后台创建 Windows Chrome 或 Edge 环境。", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("选择云端环境")
        dialog.transient(self.root)
        dialog.grab_set()
        selection = tk.StringVar(value=next(iter(options)))
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Combobox(frame, state="readonly", width=62, values=tuple(options), textvariable=selection).pack(pady=(0, 10))

        def review() -> None:
            """关闭选择窗口，把选中环境交给显式批准表单。"""
            selected = options[selection.get()]
            dialog.destroy()
            self.configure_proxy(selected)

        ttk.Button(frame, text="查看环境并批准", command=review).pack(side="right")

    def configure_proxy(self, remote: dict | None = None) -> None:
        """授权一个本机端点，或从云端导入环境。只有用户确认才保存配置。"""
        profile_id = remote["external_id"] if remote else next(iter(self.rows.selection()), None)
        if not profile_id or profile_id in self.manual_processes:
            return
        kind = remote["kind"] if remote else self.settings.browser_profiles[profile_id]
        if remote and remote.get("proxy") is None:
            if messagebox.askyesno("批准导入环境", f"导入 {kind} 配置 {profile_id}。该云端环境未绑定代理。", parent=self.root):
                try:
                    save_environment(self.config_path, profile_id, kind, None, None)
                    self.reload_profiles(profile_id)
                except (OSError, ValueError) as error:
                    messagebox.showerror("导入未完成", str(error), parent=self.root)
            return

        inferred_id = self.settings.browser_proxy_bindings.get(profile_id)
        previous = self.settings.proxy_profiles.get(inferred_id)
        initial = remote["proxy"] if remote else asdict(previous) if previous else {}
        if not isinstance(initial, dict):
            messagebox.showerror("导入未完成", "后台没有返回有效代理端点。", parent=self.root)
            return
        proxy_id = tk.StringVar(value=str(initial.get("id", inferred_id or "")))
        host = tk.StringVar(value=str(initial.get("host", "")))
        port = tk.StringVar(value=str(initial.get("port", "")))
        protocol = tk.StringVar(value=str(initial.get("protocol", "http")))
        credentials = tk.BooleanVar(value=bool(previous and previous.credentials))
        username, password = tk.StringVar(), tk.StringVar()
        dialog = tk.Toplevel(self.root)
        dialog.title("批准代理和浏览器环境")
        dialog.transient(self.root)
        dialog.grab_set()
        fields = ttk.Frame(dialog, padding=16)
        fields.pack(fill="both", expand=True)
        ttk.Label(fields, text=f"浏览器配置 {profile_id}  ·  {kind}").grid(row=0, column=0, columnspan=2, pady=(0, 10))
        for row, (label, value) in enumerate((
            ("后台代理 ID", proxy_id), ("代理主机", host), ("端口", port), ("协议", protocol),
            ("代理用户名", username), ("代理密码", password),
        ), 1):
            ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
            if value is protocol and not remote:
                widget = ttk.Combobox(fields, textvariable=value, values=sorted(PROXY_PROTOCOLS), state="readonly", width=33)
            else:
                state = "readonly" if remote and row <= 4 else "normal"
                widget = ttk.Entry(fields, textvariable=value, state=state, show="*" if value is password else "", width=35)
            widget.grid(row=row, column=1, sticky="ew", pady=3)
        ttk.Checkbutton(fields, text="该代理需要凭据", variable=credentials).grid(row=7, column=0, columnspan=2, sticky="w")
        ttk.Label(fields, text="凭据留在当前 Windows 用户的凭据管理器。").grid(row=8, column=0, columnspan=2, sticky="w", pady=5)

        def save() -> None:
            """记录批准的端点，按端点作用域保存可选代理凭据。"""
            try:
                if (username.get() or password.get()) and not (credentials.get() and username.get() and password.get()):
                    raise ValueError("保存代理凭据需要勾选认证并填写完整的用户名和密码。")
                endpoint = {"host": host.get().strip(), "port": int(port.get()), "protocol": protocol.get(),
                            "credentials": credentials.get()}
                identifier = int(proxy_id.get())
                save_environment(self.config_path, profile_id, kind, identifier, endpoint)
                if username.get():
                    save_credential(identifier, proxy_settings(endpoint), username.get(), password.get())
                self.reload_profiles(profile_id)
                dialog.destroy()
            except CollectorError as error:
                messagebox.showerror("凭据未保存", error.message, parent=dialog)
            except (OSError, ValueError):
                messagebox.showerror("设置未保存", "请检查代理 ID、主机、端口、协议及当前配置是否有效。", parent=dialog)
            finally:
                password.set("")

        ttk.Button(fields, text="批准并保存", command=save).grid(row=9, column=1, sticky="e", pady=(5, 0))

    def open_profile(self) -> None:
        """正常启动所选专用浏览器，登录、安全验证均由用户在浏览器中完成。"""
        selected = next(iter(self.rows.selection()), None)
        if not selected or selected in self.manual_processes:
            return
        try:
            self.settings = load_settings(self.config_path)
            kind = self.settings.browser_profiles.get(selected)
            if not kind:
                raise CollectorError("browser_unavailable", "该配置已被更改，请重新选择。")
            process = worker_process(
                ["--open-profile", selected, "--browser", kind, "--settings", str(self.config_path)],
                read_environment(self.env_path), subprocess.DEVNULL,
            )
            self.manual_processes[selected] = process
            Thread(target=self.read_logs, args=(process, self.outputs), daemon=True).start()
            self.write_log(f"正在打开配置 {selected}。")
            self.update_buttons()
        except CollectorError as error:
            messagebox.showerror("无法打开浏览器", error.message, parent=self.root)
        except (OSError, ValueError):
            messagebox.showerror("无法打开浏览器", "本机配置或浏览器安装路径不可用。", parent=self.root)

    def start_worker(self) -> None:
        """把令牌仅传给子进程的环境，使用同一窗口显示采集进程的安全日志。"""
        if self.process is not None:
            return
        try:
            environment = read_environment(self.env_path)
            if not environment.get("GM_COLLECTOR_TOKEN", "").strip():
                raise CollectorError("configuration_error", "请选择包含独立采集令牌 GM_COLLECTOR_TOKEN 的文件。")
            # 校验配置本身，并让启动的采集端使用当前选中的配置和环境文件。
            load_settings(self.config_path)
            self.process = worker_process(
                ["--managed", "--settings", str(self.config_path)], environment, subprocess.PIPE,
            )
        except CollectorError as error:
            messagebox.showerror("采集未启动", error.message, parent=self.root)
            return
        except (OSError, ValueError):
            messagebox.showerror("采集未启动", "无法读取本机文件或创建采集进程。", parent=self.root)
            return
        Thread(target=self.read_logs, args=(self.process, self.outputs), daemon=True).start()
        self.status.set("采集运行中")
        self.update_buttons()

    @staticmethod
    def read_logs(process: subprocess.Popen, output: Queue[str]) -> None:
        """后台线程逐行读取标准输出，仅把采集日志放入线程安全队列。"""
        if process.stdout is not None:
            with process.stdout:
                for line in process.stdout:
                    output.put(line.rstrip())

    def write_log(self, line: str) -> None:
        """只保留最近约 300 行本机日志，避免客户端轮询时无限增长。"""
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > 300:
            self.log.delete("1.0", f"{line_count - 299}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def poll_status(self) -> None:
        """由 Tk 主线程更新日志、退出码与按钮状态。"""
        for _ in range(80):
            try:
                self.write_log(self.outputs.get_nowait())
            except Empty:
                break
        if self.importing:
            try:
                rows = self.cloud_results.get_nowait()
            except Empty:
                pass
            else:
                self.importing = False
                self.update_buttons()
                if rows is None:
                    messagebox.showerror("同步未完成", "无法读取云端环境，请核对后台和采集令牌。", parent=self.root)
                else:
                    self.choose_cloud_environment(rows)
        for name, manual in list(self.manual_processes.items()):
            if (status := manual.poll()) is not None:
                self.manual_processes.pop(name)
                self.write_log(f"配置 {name} 已关闭。" if status == 0 else f"配置 {name} 未正常启动或异常退出。")
                self.update_buttons()
        if self.process is not None and (code := self.process.poll()) is not None:
            if self.process.stdin is not None:
                with suppress(OSError):
                    self.process.stdin.close()
            self.process = None
            self.stopping = False
            self.status.set("采集已停止" if code == 0 else f"采集已退出（{code}）")
            self.update_buttons()
        if self.closing and self.process is None:
            self.root.destroy()
        else:
            self.root.after(150, self.poll_status)

    def stop_worker(self) -> None:
        """通知采集子进程结束领取，当前任务结束后自然关闭浏览器和进程。"""
        if self.process is None or self.stopping:
            return
        self.stopping = True
        self.status.set("停止中，等待当前任务结束")
        self.update_buttons()
        if self.process.stdin is not None:
            try:
                self.process.stdin.write("stop\n")
                self.process.stdin.close()
            except OSError:
                pass

    def close(self) -> None:
        """关闭窗口前先等待采集端收尾，不截断正进行的截图和结果上传。"""
        self.closing = True
        if self.process is None:
            self.root.destroy()
        else:
            self.stop_worker()


def main() -> int:
    """启动桌面客户端。自检模式验证控件和配置写入，但不会打开浏览器或网络。"""
    args_parser = argparse.ArgumentParser(description="g-manager Windows 桌面采集端")
    args_parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    args_parser.add_argument("--env-file", type=Path)
    args_parser.add_argument("--smoke", action="store_true", help=argparse.SUPPRESS)
    args = args_parser.parse_args()
    root = tk.Tk()
    root.withdraw()
    if args.smoke:
        with TemporaryDirectory(prefix="qa-client-", dir=RUNTIME_DIR) as directory:
            fixture = Path(directory) / "collector.json"
            fixture.write_text((ASSET_ROOT / "settings.example.json").read_text(encoding="utf-8-sig"), encoding="utf-8")
            window = ClientWindow(root, fixture, None)
            original_count = len(window.rows.get_children())
            for index in range(30):
                add_profile(fixture, f"qa-{index:02}", "chrome" if index % 2 == 0 else "edge")
            window.reload_profiles("qa-00")
            root.update_idletasks()
            assert len(window.rows.get_children()) == original_count + 30 and window.rows.selection() == ("qa-00",)
            root.destroy()
        print("Tkinter 客户端通过 30 个独立配置的添加与显示自检。")
        return 0
    try:
        env_path = args.env_file
        if env_path is None:
            names = ("oci-collector.env", "server.env") if PACKAGED else ("server.env", "oci-collector.env")
            env_path = next((RUNTIME_DIR / name for name in names if (RUNTIME_DIR / name).is_file()), None)
        ClientWindow(root, args.settings, env_path)
    except (OSError, ValueError):
        messagebox.showerror("g-manager", "无法读取本机采集配置，请检查项目 .local 目录中的设置。", parent=root)
        root.destroy()
        return 1
    root.deiconify()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
