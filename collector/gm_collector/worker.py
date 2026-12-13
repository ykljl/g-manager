"""主动领取检测试任务，完成读取并上传必要数据。"""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import suppress
from threading import Event, Thread  # 标准库。浏览器阻塞操作期间独立维持任务租约。
import logging  # 标准库。只输出任务编号和预定义诊断，不写入页面凭据。
import sys  # 标准库。判断是否可以发送 Windows 系统提示。

import httpx  # 第三方 httpx。使用独立 Bearer 令牌，主动通过 HTTPS 与管理端通信。

from .browser import open_check_page
from .browser_locale import measure_locale
from .bridge import TRACE_HOST
from .google import (
    SEARCH_HOME, SEARCH_URL, TERMS_URL, read_search, read_terms, unknown_terms, verify_account, visit,
)
from .proxy import check_browser_network, check_proxy, resolve_browser_proxy
from .settings import CollectorError, Settings
from .warmup import perform as perform_warmup

LOGGER = logging.getLogger("g-manager.collector")
IDENTITY_BLOCKED = {
    "invalid_login", "account_mismatch", "security_challenge", "consent_required", "browser_sign_in_unsupported",
}
BLOCKED = IDENTITY_BLOCKED | {"browser_unavailable", "proxy_binding_mismatch", "proxy_credentials_missing"}


def process_network_check(cloud: CloudClient, settings: Settings, job: dict, stopped: Event) -> None:
    """Run a proxy health probe on the server and submit the bounded result."""
    job_id, lease = job.get("id"), job.get("lease_token")
    if type(job_id) is not int or not isinstance(lease, str):
        raise WorkerError(None, "出口检测任务数据无效。")
    allowed_keys = ("http_ok", "dns_ok", "tcp_ok", "exit_ip", "exit_country", "reason", "checked_at")
    result = {"http_ok": False, "dns_ok": None, "tcp_ok": None, "exit_ip": None, "exit_country": None, "reason": None}
    try:
        from .proxy import probe_proxy, proxy_auth
        proxy = job.get("proxy")
        if proxy:
            requested_id = job["browser"].get("proxy_id")
            proxy_id = proxy.get("id")
            configuration = settings.proxy_profiles.get(proxy_id) if type(proxy_id) is int and requested_id == proxy_id else None
            if not configuration or (configuration.host, configuration.port, configuration.protocol) != (
                proxy.get("host"), proxy.get("port"), proxy.get("protocol")
            ):
                raise CollectorError("proxy_binding_mismatch", "服务器代理清单与环境绑定不一致。")
            auth = proxy_auth(proxy_id, configuration)
            probe = probe_proxy(configuration, auth)
        else:
            probe = probe_proxy(None)
        if isinstance(probe, dict):
            result.update({key: probe[key] for key in allowed_keys if key in probe})
    except CollectorError as error:
        result["reason"] = error.message
    except Exception as error:
        LOGGER.error("服务器出口检测异常（%s）。", type(error).__name__)
        result["reason"] = "服务器出口检测失败，请稍后重试。"
    try:
        cloud.post(f"/api/runner/network/{job_id}/complete", {"lease_token": lease, "result": result})
    except WorkerError:
        LOGGER.warning("服务器出口检测结果提交失败。")


def process_server_locale(cloud: CloudClient, settings: Settings, job: dict, stopped: Event) -> None:
    """Measure only browser locale for a server-owned environment."""
    job_id, lease = job.get("id"), job.get("lease_token")
    if type(job_id) is not int or not isinstance(lease, str):
        raise WorkerError(None, "语言检测任务数据无效。")
    result = {"lease_token": lease, "status": "completed", "reason_code": None, "reason": None,
              "search": None, "terms": None, "proxy": None, "browser_network": None}
    try:
        proxy = job.get("proxy")
        binding = resolve_browser_proxy(settings, job["browser"], proxy) if proxy else None
        with open_check_page(settings, job["browser"], binding, headless=True) as session:
            sample = measure_locale(session.page, job["browser"].get("kind"), language_only=True)
            if not sample:
                raise CollectorError("data_missing", "未读到浏览器界面语言或网页首选语言。")
            result["browser_locale"] = sample
    except CollectorError as error:
        result.update(status="failed", reason_code=error.code, reason=error.message)
    except Exception as error:
        LOGGER.error("服务器语言检测异常（%s）。", type(error).__name__)
        result.update(status="failed", reason_code="internal_error", reason="采集端内部错误，请查看运行日志。")
    try:
        cloud.post(f"/api/runner/locale/{job_id}/complete", result)
    except WorkerError:
        LOGGER.warning("服务器语言检测结果提交失败。")


class WorkerError(Exception):
    """只携带 HTTP 状态码，避免日志暴露 URL 参数、响应正文和令牌。"""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status = status


class CloudClient:
    """封装采集端固定 API。每个线程使用独立的 HTTPX 客户端。"""

    def __init__(self, settings: Settings, token: str, *, verify=True) -> None:
        self.settings = settings
        self.token = token
        self.verify = verify

    def post(self, route: str, data: dict) -> dict:
        """发送采集结果与租约操作。"""
        return self.request("POST", route, data)

    def request(self, method: str, route: str, data: dict | None = None) -> dict:
        """从采集 API 读取或上传 JSON，拒绝跟随重定向并隐藏响应内容。"""
        try:
            with httpx.Client(
                base_url=self.settings.cloud_url, verify=self.verify, trust_env=False,
                follow_redirects=False, timeout=httpx.Timeout(35, connect=8),
                headers={"Authorization": f"Bearer {self.token}"},
            ) as client:
                response = client.request(method, route, json=data)
                if not 200 <= response.status_code < 300:
                    raise WorkerError(response.status_code, "后台暂未接受采集请求。")
                value = response.json()
                if isinstance(value, dict):
                    return value
        except (httpx.HTTPError, ValueError):
            raise WorkerError(None, "无法连接采集接口或接口响应格式无效。") from None
        raise WorkerError(None, "采集接口响应格式无效。")


def perform(settings: Settings, job: dict) -> dict:
    """执行一个账号的只读核验，保留已验证的独立线索并给出缺失原因。"""
    result = {
        "lease_token": job["lease_token"], "status": "completed", "reason_code": None, "reason": None,
        "search": None, "terms": None, "proxy": None, "browser_network": None,
    }
    # 单项复检只读需要重测的页面，另一项沿用后台已保存的结果。
    scope = job.get("scope") or "all"
    if scope == "locale":
        result = {"lease_token": job["lease_token"], "status": "completed", "reason_code": None,
                  "reason": None, "search": None, "terms": None, "proxy": None, "browser_network": None}
        try:
            browser = dict(job["browser"])
            options = dict(browser.get("options") or {})
            options.pop("timezone", None)
            browser["options"] = options
            with open_check_page(settings, browser, None, create=True, headless=True) as session:
                session.page.goto("about:blank")
                sample = measure_locale(session.page, browser.get("kind"), language_only=True)
                if not sample:
                    raise CollectorError("data_missing", "未取得浏览器界面语言或网页首选语言。")
                result["browser_locale"] = sample
        except CollectorError as error:
            result.update(status="blocked" if error.code in BLOCKED else "failed",
                          reason_code=error.code, reason=error.message)
        except Exception as error:
            LOGGER.error("语言检测异常（%s）。", type(error).__name__)
            result.update(status="failed", reason_code="internal_error", reason="采集端内部错误，请查看运行日志。")
        return result
    read_terms_page = scope in {"all", "terms"}
    read_search_page = scope in {"all", "location"}
    terms_attempted = False
    try:
        requested = job.get("proxy")
        binding = resolve_browser_proxy(settings, job["browser"], requested)
        result["proxy"] = check_proxy(settings, requested)
        # 人工窗口负责登录，后台仅在已保存的专用配置中读取所需页面。
        with open_check_page(settings, job["browser"], binding, headless=True) as session:
            page, bridge = session.page, session.bridge
            before = bridge.count(TRACE_HOST) if bridge else 0
            network = check_browser_network(page)
            result["browser_network"] = network
            if scope == "all" and (sample := measure_locale(page, job["browser"].get("kind"))):
                result["browser_locale"] = sample
            if binding and (
                not network["exit_ip"] or not network["exit_country"] or not bridge or bridge.count(TRACE_HOST) <= before
            ):
                network["reason"] = network["reason"] or "出口请求没有经过当前浏览器的专用代理。"
                result.update(
                    status="blocked", reason_code="browser_network_unverified",
                    reason="无法确认浏览器经已绑定代理上网，本次未访问 Google。",
                )
                return result
            if read_terms_page:
                terms_attempted = True
                visit(page, TERMS_URL)
                verify_account(page, job["email_digest"])
                result["terms"] = read_terms(page)

            if read_search_page:
                # 先确认账号，再按环境语言搜索“我的位置”。其他语种沿用英文控件以兼容既有环境。
                visit(page, SEARCH_HOME)
                verify_account(page, job["email_digest"])
                language = (page.locator("html").get_attribute("lang") or "").split("-")[0].lower()
                search_url = SEARCH_URL if language in {"zh", "ja", "en"} else SEARCH_URL + "&hl=en"
                visit(page, search_url)
                verify_account(page, job["email_digest"])
                result["search"] = read_search(page, evidence_url=search_url)
            missing = []
            if read_search_page and not result["search"]["estimated_location"]:
                missing.append("Google 我的位置")
            if read_terms_page and not result["terms"]["terms_country_original"]:
                missing.append("Google 条款关联地区")
            if missing:
                raise CollectorError("data_missing", "Google 页面未取得" + "、".join(missing) + "。")
            proxy = result["proxy"]
            if proxy and (not proxy["http_ok"] or not proxy["exit_ip"] or not proxy["exit_country"]):
                raise CollectorError("proxy_unavailable", "代理连通性或出口地区尚未核验，请打开代理详情查看。")
            if not network["exit_ip"] or not network["exit_country"]:
                raise CollectorError("browser_network_unverified", "Google 核验结果已保留，浏览器真实出口暂未获得。")
    except CollectorError as error:
        status = "partial" if result["terms"] or result["search"] else "failed"
        if error.code in BLOCKED:
            status = "blocked"
        if error.code == "account_mismatch":
            # 若搜索页和条款页身份冲突，丢弃前面已读取的 Google 页面证据。
            result["search"] = None
            result["terms"] = unknown_terms()
        if terms_attempted and result["terms"] is None and error.code in IDENTITY_BLOCKED:
            result["terms"] = unknown_terms()
        result.update(status=status, reason_code=error.code, reason=error.message)
    except Exception as error:
        # 保留异常类别供排查，省略可能包含 URL、浏览器命令行和秘密的异常文本。
        LOGGER.error("检测程序异常（%s）。", type(error).__name__)
        result.update(status="failed", reason_code="internal_error", reason="采集端内部错误，请查看本机运行日志。")
    return result


def heartbeat(cloud: CloudClient, route: str, lease: str, completed: Event, lost: Event) -> None:
    """采集时每分钟延长租约；任务被撤销时阻止后续提交结果。"""
    while not completed.wait(60):
        try:
            cloud.post(f"{route}/heartbeat", {"lease_token": lease})
        except WorkerError as error:
            if error.status in {401, 403, 404, 409, 410, 422}:
                lost.set()
                return
            LOGGER.warning("暂时无法续订检测任务租约。")


def show_alert(settings: Settings, result: dict, job_status: str, *, silent: bool = False) -> None:
    """依据后台通知发送 Windows Toast，只显示固定消息。"""
    notifications = result.get("notifications")
    if not settings.windows_notifications or sys.platform != "win32":
        return
    if job_status == "completed" and not notifications:
        return
    try:
        # winotify 在 Windows 上调用系统通知机制。消息不使用网页或账号输入。
        from winotify import Notification, audio
        notice = Notification(
            app_id="g-manager",
            title="Google 账号地区核验",
            msg="检测结果有提醒，请打开管理后台查看。",
            duration="short",
        )
        # 自动养号在后台静默运行，只有图标提示，不播放提示音。
        if silent:
            notice.set_audio(audio.Silent, loop=False)
        notice.show()
    except Exception as error:
        LOGGER.warning("Windows 通知未能显示（%s）。", type(error).__name__)


def process_job(cloud: CloudClient, settings: Settings, job: dict, stopped: Event) -> None:
    """领取后检测并提交同一结果。遇到暂时网络失败时重试提交，避免重复搜索。"""
    job_id, lease = job["id"], job["lease_token"]
    if type(job_id) is not int or job_id <= 0 or not isinstance(lease, str):
        raise WorkerError(None, "后台返回的任务数据无效。")
    route = f"/api/collector/jobs/{job_id}"
    completed, lost = Event(), Event()
    keeper = Thread(target=heartbeat, args=(cloud, route, lease, completed, lost), daemon=True)
    keeper.start()
    try:
        LOGGER.info("开始检测任务 %d。", job_id)
        report = perform(settings, job)
        for delay in (0, 3, 10, 25):
            if lost.is_set() or (delay and stopped.wait(delay)):
                LOGGER.warning("任务 %d 的租约已失效或采集进程正在退出。", job_id)
                return
            try:
                response = cloud.post(f"{route}/complete", report)
                LOGGER.info("任务 %d 已提交（%s）。", job_id, report["status"])
                show_alert(settings, response, report["status"], silent=True)
                return
            except WorkerError as error:
                if error.status in {400, 401, 403, 404, 409, 410, 422}:
                    LOGGER.error("后台拒绝任务 %d 结果（HTTP %d）。", job_id, error.status)
                    return
        LOGGER.error("任务 %d 暂未提交，待后台回收租约后可重新领取。", job_id)
    finally:
        completed.set()
        # 线程中的 HTTP 请求本身有限时，不阻塞正常的下一次任务领取。
        keeper.join(timeout=0.2)


def process_warmup(cloud: CloudClient, settings: Settings, job: dict, stopped: Event) -> None:
    """领取后执行一次养号并提交观看结果。任务被取消或租约失效时立即中止浏览器。"""
    job_id, lease = job["id"], job["lease_token"]
    if type(job_id) is not int or job_id <= 0 or not isinstance(lease, str):
        raise WorkerError(None, "后台返回的养号任务数据无效。")
    route = f"/api/collector/warmup/{job_id}"
    completed, lost = Event(), Event()
    keeper = Thread(target=heartbeat, args=(cloud, route, lease, completed, lost), daemon=True)
    keeper.start()

    class _JobStop:
        """同时响应进程退出和后台取消/租约失效的中断信号。"""

        def is_set(self) -> bool:
            return stopped.is_set() or lost.is_set()

        def wait(self, timeout: float | None = None) -> bool:
            return self.is_set() or stopped.wait(timeout)

    job_stop = _JobStop()

    def report_progress(actions: list[dict], watch_seconds: int, preview_jpeg_b64: str | None = None) -> None:
        """养号期间把当前步骤、累计观看秒数与实时画面同步给后台。"""
        payload: dict[str, object] = {
            "lease_token": lease, "actions": actions, "watch_seconds": watch_seconds,
        }
        if preview_jpeg_b64:
            payload["preview_jpeg_b64"] = preview_jpeg_b64
        try:
            cloud.post(f"{route}/heartbeat", payload)
        except WorkerError as error:
            if error.status in {401, 403, 404, 409, 410, 422}:
                lost.set()
            LOGGER.warning("养号实时进度上报失败（HTTP %s）。", error.status)

    try:
        LOGGER.info("开始养号任务 %d。", job_id)
        try:
            report = perform_warmup(settings, job, job_stop, on_progress=report_progress)
        except TypeError:
            report = perform_warmup(settings, job, job_stop)
        for delay in (0, 3, 10, 25):
            if lost.is_set() or (delay and stopped.wait(delay)):
                LOGGER.warning("养号任务 %d 的租约已失效或采集进程正在退出。", job_id)
                return
            try:
                cloud.post(f"{route}/complete", report)
                LOGGER.info(
                    "养号任务 %d 已提交（%s，观看 %d 秒）。", job_id, report["status"], report["watch_seconds"],
                )
                return
            except WorkerError as error:
                if error.status in {400, 401, 403, 404, 409, 410, 422}:
                    LOGGER.error("后台拒绝养号任务 %d 结果（HTTP %d）。", job_id, error.status)
                    return
        LOGGER.error("养号任务 %d 暂未提交，待后台回收租约后可重新领取。", job_id)
    finally:
        completed.set()
        keeper.join(timeout=0.2)


def _claim_next(cloud: CloudClient, settings: Settings, *, runner_mode: bool, stopped: Event):
    """按运行模式领取下一条任务：云端运行器走统一队列，桌面采集端保持原有核验+养号队列。"""
    if runner_mode:
        result = cloud.post("/api/runner/claim", {"worker_id": settings.worker_id})
        job, kind = result.get("job"), result.get("kind")
        process = {
            "check": process_job,
            "warmup": process_warmup,
            "network": process_network_check,
            "locale": process_server_locale,
        }.get(kind)
        if isinstance(job, dict) and process:
            return process, job
        if job is not None or kind is not None:
            raise WorkerError(None, "服务器任务队列格式无效。")
        return None, None

    check_result = cloud.post("/api/collector/claim", {"worker_id": settings.worker_id})
    check_job = check_result.get("job")
    if isinstance(check_job, dict):
        return process_job, check_job
    if check_job is not None:
        raise WorkerError(None, "后台任务队列格式无效。")
    if stopped.is_set():
        return None, None
    warmup_result = cloud.post("/api/collector/warmup/claim", {"worker_id": settings.worker_id})
    warmup_job = warmup_result.get("job")
    if isinstance(warmup_job, dict):
        return process_warmup, warmup_job
    if warmup_job is not None:
        raise WorkerError(None, "后台养号任务队列格式无效。")
    return None, None


def run_worker(
    cloud: CloudClient,
    settings: Settings,
    *,
    once: bool = False,
    stopped: Event | None = None,
    runner_mode: bool = False,
    settings_loader=None,
) -> None:
    """串行认领，有空位才取任务。每个环境的浏览器从启动到关闭均在同一线程。"""
    stopped = stopped if stopped is not None else Event()
    delay = settings.poll_seconds
    limit = 4
    pool = ThreadPoolExecutor(max_workers=limit, thread_name_prefix="gm-environment")
    active = set()
    LOGGER.info("采集端已启动，等待后台任务。")
    try:
        while not stopped.is_set():
            try:
                if settings_loader is not None:
                    settings = settings_loader(settings)
                for task in tuple(active):
                    if task.done():
                        active.remove(task)
                        try:
                            task.result()
                        except WorkerError:
                            raise
                        except Exception as error:
                            LOGGER.error("采集任务异常退出（%s），其他任务继续。", type(error).__name__)
                if len(active) >= limit:
                    wait(active, timeout=0.5, return_when=FIRST_COMPLETED)
                    continue
                process, job = _claim_next(cloud, settings, runner_mode=runner_mode, stopped=stopped)
                if isinstance(job, dict) and process:
                    if once:
                        process(cloud, settings, job, stopped)
                        return
                    active.add(pool.submit(process, cloud, settings, job, stopped))
                elif once:
                    LOGGER.info("服务器当前无待检测或养号任务。")
                    return
                elif not stopped.is_set():
                    stopped.wait(settings.poll_seconds)
                delay = settings.poll_seconds
            except WorkerError as error:
                if error.status in {401, 403} or once:
                    if not once:
                        stopped.set()
                    raise
                LOGGER.warning("%s，下次轮询在 %d 秒后。", error, delay)
                stopped.wait(delay)
                delay = min(delay * 2, 300)
    except KeyboardInterrupt:
        stopped.set()
        LOGGER.info("已停止采集端。")
    finally:
        pool.shutdown(wait=True)
