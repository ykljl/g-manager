"""限制请求输入，规范账号、代理、采集结果和证据链接。"""

from datetime import datetime, date  # Python 标准库：表示含时区时间和自然日。
from ipaddress import ip_address  # Python 标准库：解析代理主机或实测 IP。
from re import fullmatch  # Python 标准库：拒绝含路径和认证字段的代理主机。
from typing import Annotated, Literal  # Python 标准库：给字段添加校验元数据和枚举值。
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # 标准库。检查 IANA 时区。
from urllib.parse import parse_qsl, urlsplit  # Python 标准库：验证证据链接只指向指定的 Google 页面。
from unicodedata import normalize  # Python 标准库：统一组合字符表示，避免相同标签重复。

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator  # Pydantic：运行时校验 JSON 数据。
from pycountry import countries  # pycountry：按 ISO 标准检查地区代码。

MAX_PNG_BYTES = 3 * 1024 * 1024
AccountType = Literal["personal", "workspace", "unknown"]
BrowserKind = Literal["adspower", "chrome", "edge", "android", "ios"]
DESKTOP_KINDS = {"adspower", "chrome", "edge"}
MOBILE_KINDS = {"android", "ios"}
ProxyProtocol = Literal["http", "https", "socks5", "socks5h"]
# 复检范围：完整核验，或只重测 Google 我的位置 / 服务条款地区。
CheckScope = Literal["all", "location", "terms", "locale"]
Code = Annotated[str, Field(min_length=1, max_length=80)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Email = Annotated[str, Field(min_length=3, max_length=254)]
GroupName = Annotated[str, Field(max_length=100)]
Notes = Annotated[str, Field(max_length=1000)]
ProfileId = Annotated[str, Field(min_length=1, max_length=160)]
PngBase64 = Annotated[str, Field(max_length=(MAX_PNG_BYTES * 4 + 2) // 3 + 4)]


class StrictRequest(BaseModel):
    """忽略密钥类字段可能掩盖客户端错误，所以拒绝未定义字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def email_address(value: str) -> str:
    """校验台账邮箱格式。邮箱是识别标记，不向 Google 发起登录。"""
    if not fullmatch(r"[^@\s]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", value):
        raise ValueError("邮箱格式无效")
    return value


def profile_identifier(value: str | None) -> str | None:
    """验证本机环境标识，拒绝 URL、路径片段及控制字符。"""
    if value is None:
        return None
    if value in {".", ".."} or any(ch in value for ch in "\\/:\r\n\t@"):
        raise ValueError("浏览器配置应填写采集端本地标识")
    return value


def normalize_tags(values: list[str]) -> list[str]:
    """清理标签首尾空白、拒绝控制字符，并保留首次输入的显示文字和顺序。"""
    tags = []
    seen = set()
    for value in values:
        label = normalize("NFC", value.strip())
        if not 1 <= len(label) <= 32 or not label.isprintable():
            raise ValueError("每个标签需要包含 1 至 32 个可显示字符")
        key = label.casefold()
        if key not in seen:
            seen.add(key)
            tags.append(label)
    return tags


Tags = Annotated[list[str], Field(max_length=12), AfterValidator(normalize_tags)]


class AccountInput(StrictRequest):
    """创建或导入一条完整账号记录所需的字段。"""

    code: Code
    name: Name
    email: Email
    account_type: AccountType = "unknown"
    group_name: GroupName = ""
    notes: Notes = ""
    tags: Tags = Field(default_factory=list)
    browser_kind: BrowserKind
    browser_profile_id: ProfileId
    proxy_id: int | None = Field(default=None, gt=0)
    weekly_enabled: bool = False
    browser_options: dict = Field(default_factory=dict, max_length=0)

    _email_address = field_validator("email")(email_address)
    _profile_identifier = field_validator("browser_profile_id")(profile_identifier)


class AccountPatch(StrictRequest):
    """修改指定字段。未提供邮箱时，保留之前的摘要和掩码。"""

    code: Code | None = None
    name: Name | None = None
    email: Email | None = None
    account_type: AccountType | None = None
    group_name: GroupName | None = None
    notes: Notes | None = None
    tags: Tags | None = None
    browser_kind: BrowserKind | None = None
    browser_profile_id: ProfileId | None = None
    proxy_id: int | None = Field(default=None, gt=0)
    weekly_enabled: bool | None = None
    browser_options: dict | None = Field(default=None, max_length=0)
    environment_id: int | None = Field(default=None, gt=0)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str | None) -> str | None:
        """邮箱更新和值校验共用创建账号的格式规则。"""
        return email_address(value) if value is not None else None

    @field_validator("browser_profile_id")
    @classmethod
    def validate_profile(cls, value: str | None) -> str | None:
        """环境标识的更新和值校验共用创建账号的格式规则。"""
        return profile_identifier(value) if value is not None else None


class AccountImport(StrictRequest):
    """一个事务内验证和导入若干账号。"""

    accounts: list[AccountInput] = Field(min_length=1, max_length=100)


def required_country(value: str) -> str:
    """返回大写 ISO 3166-1 alpha-2 代码。"""
    result = value.upper()
    if not fullmatch(r"[A-Z]{2}", result) or countries.get(alpha_2=result) is None:
        raise ValueError("需要有效的两位 ISO 国家/地区代码")
    return result


class EnvironmentOptions(StrictRequest):
    """可由独立浏览器应用的常规区域设置及权限。"""

    timezone: str = Field(default="", max_length=80)
    interface_language: str = Field(default="", max_length=45)
    page_languages: str = Field(default="", max_length=180)
    geolocation: Literal["ask", "block", "allow"] = "ask"
    camera: Literal["ask", "block", "allow"] = "ask"
    microphone: Literal["ask", "block", "allow"] = "ask"
    notifications: Literal["ask", "block", "allow"] = "ask"

    @field_validator("timezone")
    @classmethod
    def timezone_exists(cls, value: str) -> str:
        """接受已存在的 IANA 时区。"""
        if value and value != "exit-ip":
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError("请输入有效的 IANA 时区，如 Asia/Tokyo") from None
        return value

    @field_validator("interface_language", "page_languages")
    @classmethod
    def language_tags(cls, value: str, info) -> str:
        """清理并验证界面与网页语言标记。"""
        if not value or value == "exit-ip":
            return value
        parts = [part.strip() for part in value.split(",")]
        limit = 1 if info.field_name == "interface_language" else 8
        if len(parts) > limit or any(part == "exit-ip" or not fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}", part) for part in parts):
            raise ValueError("请使用 zh-CN、en-US、ja-JP 等标准语言标记")
        return ",".join(parts)


class ExitMeasurement(StrictRequest):
    """浏览器和 Windows 连接测试都只上报公网 IP 和 ISO 地区。"""

    exit_ip: str = Field(max_length=45)
    exit_country: str = Field(max_length=2)

    _country = field_validator("exit_country")(required_country)

    @field_validator("exit_ip")
    @classmethod
    def validate_ip(cls, value: str) -> str:
        """确保响应为公网出口地址，拒绝内网、组播和范围标记。"""
        if "%" in value:
            raise ValueError("IP 地址不得包含范围标记")
        address = ip_address(value)
        if not address.is_global or address.is_multicast:
            raise ValueError("需填写公网出口 IP")
        return str(address)


class ProbeEndpoint(StrictRequest):
    """已登记的代理端点快照，用来核对测试以后是否修改了代理。"""

    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    protocol: ProxyProtocol


class EnvironmentProbeInput(ExitMeasurement):
    """保存表单联带的网络试连结果。未配置代理时端点为空。"""

    checked_at: AwareDatetime
    endpoint: ProbeEndpoint | None = None


class EnvironmentConnectionProbeInput(EnvironmentProbeInput):
    """列表试连同时提交开始时的配置版本和代理编号，直连必须明确交回空编号。"""

    configuration_at: AwareDatetime
    proxy_id: int | None = Field(gt=0, strict=True)


class EnvironmentInput(StrictRequest):
    """先登记浏览器或手机环境，代理和期望地区均可暂留为空。"""

    name: Name
    kind: BrowserKind
    external_id: ProfileId
    expected_country: str | None = Field(None, max_length=2)
    proxy_id: int | None = Field(None, gt=0)
    notes: Notes = ""

    options: EnvironmentOptions = Field(default_factory=EnvironmentOptions)
    connection_probe: EnvironmentProbeInput | None = None

    _profile_identifier = field_validator("external_id")(profile_identifier)

    @field_validator("expected_country")
    @classmethod
    def validate_country(cls, value: str | None) -> str | None:
        """将明确填写的期望地区转换成两位 ISO 地区代码。"""
        return required_country(value) if value else None


class EnvironmentPatch(EnvironmentInput):
    """更改设备平台或标识时开启新环境版本；已有账号需明确授权解绑。"""

    name: Name | None = None
    kind: BrowserKind | None = None
    external_id: ProfileId | None = None
    notes: Notes | None = None
    detach_account: bool = Field(default=False, strict=True)


class PendingAccountInput(StrictRequest):
    """登记等待登录核验的身份和台账资料。"""

    email: Email
    notes: Notes = ""
    tags: Tags = Field(default_factory=list)
    weekly_enabled: bool = False

    _email_address = field_validator("email")(email_address)


class EnvironmentAccountInput(PendingAccountInput):
    """解析旧客户端绑定表单，便于返回清晰的升级提示。"""

    code: Code | None = None
    name: Name | None = None
    account_type: AccountType = "unknown"
    group_name: GroupName = ""


class ExistingAccountInput(StrictRequest):
    """将已建台账账号绑定到此环境。"""

    account_id: int = Field(gt=0)


LanguageTag = Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*$")]


class BrowserLocale(StrictRequest):
    """只接受浏览器实测值，不允许把跟随策略作为测量。"""

    checked_at: AwareDatetime
    timezone_checked_at: AwareDatetime | None = None
    timezone: str | None = Field(None, max_length=80, pattern=r"^(UTC|GMT|[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)+)$")
    interface_language: LanguageTag | None = None
    page_languages: list[LanguageTag] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def nonempty(self):
        if not (self.timezone or self.interface_language or self.page_languages):
            raise ValueError("未取得浏览器环境实测值")
        return self


class LocaleProbe(StrictRequest):
    configuration_at: AwareDatetime
    browser_locale: BrowserLocale
    language_only: bool = False

    @model_validator(mode="after")
    def validate_languages(self):
        if self.language_only and not (self.browser_locale.interface_language or self.browser_locale.page_languages):
            raise ValueError("未取得浏览器语言")
        return self


class EnvironmentNetworkInput(ExitMeasurement):
    """采集端上报探测开始时的配置版本、出口 IP 和 ISO 地区。"""

    configuration_at: AwareDatetime


class ProxyInput(StrictRequest):
    """云端保存代理台账元数据。采集端独立保存本机凭据。"""

    name: Name
    expected_country: str = Field(default="", max_length=2)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    protocol: ProxyProtocol
    provider: str = Field(default="", max_length=120)
    expires_on: date | None = None
    connection_probe: EnvironmentProbeInput | None = None

    @field_validator("expected_country")
    @classmethod
    def legacy_country(cls, value: str) -> str:
        """已有接口可继续传 ISO 地区，新建代理可使用空值。"""
        return required_country(value) if value else ""

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        """仅接受裸 IP 或主机名，不接受 URL、用户名、密码、端口或路径。"""
        if "%" in value:
            raise ValueError("主机名不得包含地址范围标记")
        try:
            return str(ip_address(value))
        except ValueError:
            pass
        trimmed = value.rstrip(".").lower()
        valid_label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if not all(fullmatch(valid_label, label) for label in trimmed.split(".")):
            raise ValueError("主机格式无效")
        return trimmed


class CreateChecks(StrictRequest):
    """对指定账号创建手动核验队列。"""

    account_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=100)
    scope: CheckScope = "all"


class EnvironmentCheckInput(StrictRequest):
    """环境行发起的核验，可选择只重测单项。"""

    scope: CheckScope = "all"


class ClaimRequest(StrictRequest):
    """采集实例标识用于任务审计。"""

    worker_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")


class LeaseRequest(StrictRequest):
    """每次完成或续租时，提交本次认领返回的短期任务令牌。"""

    lease_token: str = Field(pattern=r"^[A-Za-z0-9_-]{32,128}$")


def validate_evidence_url(value: str, host: str, path: str, allowed: dict[str, set[str]]) -> str:
    """白名单输入中的主机、路径、查询键值，避免回显凭据及开放跳转。"""
    try:
        parts = urlsplit(value)
        query = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=6)
    except ValueError as error:
        raise ValueError("证据链接格式无效") from error
    if (parts.scheme, parts.netloc, parts.path) != ("https", host, path) or parts.fragment:
        raise ValueError("证据链接需要是本系统指定的 Google HTTPS 页面")
    if any(key not in allowed or val not in allowed[key] for key, val in query):
        raise ValueError("证据链接包含未允许的查询参数")
    return value


class TimedResult(StrictRequest):
    """每条独立网络信号保留采集端实际读取时间。"""

    checked_at: datetime

    @field_validator("checked_at")
    @classmethod
    def validate_time(cls, value: datetime) -> datetime:
        """禁止无时区时间，便于比较云端与 Windows 的结果。"""
        if value.utcoffset() is None:
            raise ValueError("检测时间需要包含时区")
        return value


class MobileObservationInput(StrictRequest):
    """手动记录手机当前观察到的独立信号，不接收浏览器登录核验字段。"""

    observed_at: datetime
    exit_ip: str | None = Field(None, max_length=45)
    exit_country: str | None = Field(None, max_length=2)
    search_location: str | None = Field(None, max_length=240)
    search_source_original: str | None = Field(None, max_length=240)
    terms_country_original: str | None = Field(None, max_length=160)
    terms_effective_date: date | None = None
    notes: Notes | None = None

    @field_validator("observed_at")
    @classmethod
    def validate_time(cls, value: datetime) -> datetime:
        """手机观察时间需要带时区，方便云端使用同一时间轴。"""
        if value.utcoffset() is None:
            raise ValueError("观察时间需要包含时区")
        return value

    @field_validator("exit_country")
    @classmethod
    def validate_country(cls, value: str | None) -> str | None:
        """明确声明的手机出口地区使用两位 ISO 地区代码。"""
        return required_country(value) if value else None

    @field_validator("exit_ip")
    @classmethod
    def validate_ip(cls, value: str | None) -> str | None:
        """保存公网出口 IP，避免将本机局域网地址误作互联网出口。"""
        if not value:
            return None
        address = ip_address(value)
        if not address.is_global or address.is_multicast:
            raise ValueError("需填写公网出口 IP")
        return str(address)


class BrowserNetworkInput(TimedResult):
    """由真实浏览器页面产生的 HTTPS 出口探测，与独立代理探测分开。"""

    http_ok: bool | None = None
    exit_ip: str | None = Field(None, max_length=45)
    exit_country: str | None = Field(None, max_length=2)
    reason: str | None = Field(None, max_length=500)

    @field_validator("exit_ip")
    @classmethod
    def validate_ip(cls, value: str | None) -> str | None:
        """只记录可以验证格式的公网出口地址。"""
        return MobileObservationInput.validate_ip(value)


class SearchInput(TimedResult):
    """Google 搜索证据和定位文字。"""

    estimated_location: str | None = Field(None, max_length=240)
    estimated_country: str | None = Field(None, max_length=2)
    estimated_region: str | None = Field(None, max_length=160)
    source_label_original: str | None = Field(None, max_length=240)
    source_label_chinese: str | None = Field(None, max_length=120)
    evidence_url: str = Field(max_length=350)
    screenshot_base64: PngBase64 | None = None

    @field_validator("evidence_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """保留允许的搜索查询、语言和结果限制参数。"""
        return validate_evidence_url(
            value,
            "www.google.com",
            "/search",
            {"q": {"my location", "我的位置"}, "hl": {"en", "zh-CN"}, "num": {"10"}},
        )


class TermsInput(TimedResult):
    """Google 条款地区、日期和同会话的身份核验结果。"""

    terms_country_original: str | None = Field(None, max_length=160)
    terms_country_chinese: str | None = Field(None, max_length=120)
    terms_country_code: str | None = Field(None, max_length=2)
    terms_effective_date: date | None = None
    terms_url: str = Field(max_length=350)
    signed_in_verified: bool
    screenshot_base64: PngBase64 | None = None

    @field_validator("terms_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """只接受 Google 服务条款及已知语言参数。"""
        return validate_evidence_url(value, "policies.google.com", "/terms", {"hl": {"en", "zh-CN"}})


class ProxyResultInput(TimedResult):
    """保存独立代理探测的网络、出口地址与地区数据。"""

    tcp_ok: bool | None = None
    http_ok: bool | None = None
    dns_ok: bool | None = None
    exit_ip: str | None = Field(None, max_length=45)
    exit_country: str | None = Field(None, max_length=2)
    reason: str | None = Field(None, max_length=500)

    @field_validator("exit_ip")
    @classmethod
    def validate_ip(cls, value: str | None) -> str | None:
        """验证实测出口 IP 的 IPv4/IPv6 语法。"""
        if value is None or "%" in value:
            return None
        return str(ip_address(value))


class CompleteRequest(LeaseRequest):
    """提交一次核验的各项证据。缺失字段可以显式表达局部失败。"""

    status: Literal["completed", "partial", "blocked", "failed"]
    reason_code: str | None = Field(None, pattern=r"^[a-z0-9_]{1,48}$")
    reason: str | None = Field(None, max_length=500)
    search: SearchInput | None = None
    terms: TermsInput | None = None
    proxy: ProxyResultInput | None = None
    browser_network: BrowserNetworkInput | None = None
    browser_locale: BrowserLocale | None = None


CLOCK = r"^(?:[01]\d|2[0-3]):[0-5]\d$"


class WarmupWindow(StrictRequest):
    """一个每日养号时段。跨零点由结束时间小于开始时间表达。"""

    start: str = Field(pattern=CLOCK)
    end: str = Field(pattern=CLOCK)

    @model_validator(mode="after")
    def distinct(self) -> "WarmupWindow":
        """开始和结束相同会让时段没有长度。"""
        if self.start == self.end:
            raise ValueError("时段开始和结束时间不能相同")
        return self


def default_windows() -> list[WarmupWindow]:
    """默认中午和晚上各一个随机时段。"""
    return [WarmupWindow(start="11:30", end="14:00"), WarmupWindow(start="19:30", end="22:30")]


class WarmupPlan(StrictRequest):
    """自动保活养号的随机时段与行为强度。"""

    timezone: str = Field(default="", max_length=80)
    windows: list[WarmupWindow] = Field(default_factory=default_windows, min_length=1, max_length=4)
    watch_minutes: list[Annotated[int, Field(ge=1, le=90)]] = Field(
        default_factory=lambda: [8, 20], min_length=2, max_length=2,
    )
    videos: list[Annotated[int, Field(ge=1, le=6)]] = Field(
        default_factory=lambda: [1, 3], min_length=2, max_length=2,
    )
    like_chance: float = Field(default=0.35, ge=0, le=1)
    search_chance: float = Field(default=0.5, ge=0, le=1)
    google_chance: float = Field(default=0.4, ge=0, le=1)
    gap_minutes: int = Field(default=90, ge=15, le=720)
    mute_audio: bool = True

    @field_validator("timezone")
    @classmethod
    def timezone_exists(cls, value: str) -> str:
        """空值表示跟随环境时区，其余须为已存在的 IANA 时区。"""
        if value and value != "exit-ip":
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError("请输入有效的 IANA 时区，如 Asia/Tokyo") from None
        return value

    @field_validator("watch_minutes", "videos")
    @classmethod
    def ascending(cls, value: list[int]) -> list[int]:
        """最小值不得大于最大值。"""
        if value[0] > value[1]:
            raise ValueError("范围的最小值不能大于最大值")
        return value


class WarmupInput(StrictRequest):
    """开关自动保活，并可同时保存随机时段计划。"""

    enabled: bool
    plan: WarmupPlan | None = None


class WarmupAction(StrictRequest):
    """采集端上报的一条养号行为，只保留类别、摘要和耗时。"""

    kind: str = Field(pattern=r"^[a-z_]{1,24}$")
    detail: str | None = Field(None, max_length=200)
    seconds: int = Field(default=0, ge=0, le=7200)


class WarmupComplete(LeaseRequest):
    """一次养号的实际观看时长、是否点赞和动作列表。"""

    status: Literal["completed", "partial", "failed"]
    reason_code: str | None = Field(None, pattern=r"^[a-z0-9_]{1,48}$")
    reason: str | None = Field(None, max_length=500)
    watch_seconds: int = Field(default=0, ge=0, le=7200)
    liked: bool = False
    actions: list[WarmupAction] = Field(default_factory=list, max_length=40)
    browser_locale: BrowserLocale | None = None


class WarmupHeartbeatRequest(LeaseRequest):
    """养号心跳请求：延租的同时可同步当前步骤、累计观看秒数与实时画面。"""

    actions: list[WarmupAction] | None = Field(default=None, max_length=40)
    watch_seconds: int | None = Field(default=None, ge=0, le=7200)
    preview_jpeg_b64: str | None = Field(default=None, max_length=600_000)
