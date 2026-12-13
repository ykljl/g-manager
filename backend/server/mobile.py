"""一次性手机核验链接。手机只获得提交单一环境观察记录的权限。"""

from dataclasses import dataclass, replace  # Python 标准库。用不可变对象表示链接授权与提交状态。
from datetime import datetime, timedelta  # Python 标准库。有效期与统一时区时间比较。
from hashlib import sha256  # Python 标准库。内存仅保存随机令牌摘要。
from re import fullmatch  # Python 标准库。拒绝未知格式的令牌。
from secrets import token_urlsafe  # Python 标准库。生成不可预测的链接令牌。
from threading import Lock  # Python 标准库。防止重复提交并限制链接内存开销。

from fastapi import APIRouter, HTTPException, Request  # FastAPI。区分管理员签发与手机窄权限接口。
from sqlalchemy.orm import Session  # SQLAlchemy。标注已从应用状态获得的会话。

from .database import now_utc  # 项目模块。环境和令牌记录都使用 UTC。
from .environments import record_observation  # 项目模块。手机和后台使用同样的观察值校验及存储。
from .ledger import attached_account, get_environment  # 项目模块。读取当前设备和可选账号。
from .models import Account, BrowserProfile, ProxyProfile  # 项目模块。核验链接只提供对应的手机和脱敏账号。
from .schemas import MobileObservationInput  # 项目模块。统一解析手动提交字段。

MOBILE_ROUTES = {
    "/api/mobile/session",
    "/api/mobile/observation",
}
TICKET_TTL = timedelta(minutes=20)
MAX_TICKETS = 256
router = APIRouter(prefix="/api")


@dataclass(frozen=True)
class MobileTicket:
    """缓存环境及登录绑定摘要，用于阻止改绑后旧手机链接继续写入。"""

    environment_id: int
    account_id: int | None
    identity: str | None
    environment_updated_at: datetime
    environment_revision: int
    expires_at: datetime
    reserved: bool = False


class MobileTickets:
    """单个后台进程的短期令牌。重启后未使用的链接需重新生成。"""

    def __init__(self):
        """初始化小型有界映射和互斥锁。"""
        self._items: dict[str, MobileTicket] = {}
        self._lock = Lock()

    def issue(self, environment: BrowserProfile, account: Account | None) -> dict:
        """为当前手机环境发放随机令牌，返回给发起操作的管理员。"""
        token = token_urlsafe(32)
        now = now_utc()
        expires_at = now + TICKET_TTL
        ticket = MobileTicket(environment.id, account.id if account else None, account.email_digest if account else None,
                              environment.updated_at, environment.platform_revision, expires_at)
        with self._lock:
            for key, other in list(self._items.items()):
                if not other.reserved and (other.expires_at <= now or other.environment_id == environment.id):
                    del self._items[key]
            if len(self._items) >= MAX_TICKETS:
                raise HTTPException(429, "活动手机链接过多，请等待旧链接过期")
            self._items[token_digest(token)] = ticket
        return {"token": token, "expires_at": expires_at}

    def lookup(self, key: str, *, reserve: bool = False) -> MobileTicket:
        """检查链接是否有效。提交前占位，防止两个请求同时使用一个链接。"""
        with self._lock:
            ticket = self._items.get(key)
            if ticket is None or ticket.expires_at <= now_utc():
                raise HTTPException(401, "手机链接已过期或已使用")
            if ticket.reserved:
                raise HTTPException(409, "该链接正在提交，请稍后查看")
            if reserve:
                self._items[key] = replace(ticket, reserved=True)
            return ticket

    def finalize(self, key: str, *, submitted: bool) -> None:
        """数据库提交后消费令牌，校验失败时允许在过期前修正。"""
        with self._lock:
            ticket = self._items.get(key)
            if ticket is None:
                return
            if submitted or ticket.expires_at <= now_utc():
                del self._items[key]
            else:
                self._items[key] = replace(ticket, reserved=False)


def token_digest(token: str) -> str:
    """对随机令牌计算 SHA-256，避免原始授权值留在后台映射中。"""
    return sha256(token.encode("ascii")).hexdigest()


def ticket_from_request(request: Request) -> str:
    """从请求头读取手机专用令牌。查询串和 URL 路径均不接收令牌。"""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise HTTPException(401, "请使用环境专属手机链接")
    return token_digest(token)


def mobile_target(session: Session, environment_id: int) -> tuple[BrowserProfile, Account | None]:
    """读取手机环境。尚未绑定时可检测网络出口。"""
    environment = get_environment(session, environment_id)
    if environment.kind not in {"android", "ios"}:
        raise HTTPException(409, "仅 Android 或 iPhone 环境可以签发手机链接")
    return environment, attached_account(session, environment_id)


def validate_binding(session: Session, ticket: MobileTicket) -> tuple[BrowserProfile, Account | None]:
    """手机授权仅覆盖发放时的环境和账号。环境编辑、账号更换均使旧票失效。"""
    environment, account = mobile_target(session, ticket.environment_id)
    if (
        (account.id if account else None) != ticket.account_id or (account.email_digest if account else None) != ticket.identity
        or environment.updated_at != ticket.environment_updated_at
        or environment.platform_revision != ticket.environment_revision
    ):
        raise HTTPException(409, "环境或账号绑定已变更，请重新生成手机链接")
    return environment, account


@router.post("/environments/{environment_id}/mobile-ticket", status_code=201)
def create_ticket(environment_id: int, request: Request):
    """管理员为指定手机环境生成仅限一次提交的链接材料。"""
    with request.app.state.database.read() as session:
        environment, account = mobile_target(session, environment_id)
        return request.app.state.mobile_tickets.issue(environment, account)


@router.get("/mobile/session")
def read_mobile_session(request: Request):
    """向持票手机返回所需的显示字段，无账号权限或代理凭据。"""
    tickets = request.app.state.mobile_tickets
    ticket = tickets.lookup(ticket_from_request(request))
    with request.app.state.database.read() as session:
        environment, account = validate_binding(session, ticket)
        proxy = session.get(ProxyProfile, environment.proxy_id) if environment.proxy_id else None
        return {
            "environment_name": environment.name,
            "proxy_plan": {"name": proxy.name, "protocol": proxy.protocol} if proxy and not proxy.deleted_at else None,
            "platform": environment.kind,
            "account_masked": account.email_masked if account else None,
            "expires_at": ticket.expires_at,
        }


@router.post("/mobile/observation", status_code=201)
def submit_mobile_observation(payload: MobileObservationInput, request: Request):
    """在绑定和授权仍有效时保存一条手工观察，成功后关闭此链接。"""
    tickets = request.app.state.mobile_tickets
    key = ticket_from_request(request)
    ticket = tickets.lookup(key, reserve=True)
    stored = False
    try:
        with request.app.state.database.write() as session:
            environment, account = validate_binding(session, ticket)
            if not account and any((payload.search_location, payload.search_source_original, payload.terms_country_original,
                                    payload.terms_effective_date)):
                raise HTTPException(422, "请先绑定 Google 账号，再提交搜索或条款信息")
            result = record_observation(session, environment.id, payload, actor="mobile")
        stored = True
        return result
    finally:
        tickets.finalize(key, submitted=stored)
