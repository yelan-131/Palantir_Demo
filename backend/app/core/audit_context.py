"""Associate audit writes with their request and execution source."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal

from starlette.types import ASGIApp, Receive, Scope, Send


@dataclass
class _AuditContext:
    address: str | None
    active: bool = True


AuditSource = Literal["human", "ai", "system", "import", "sync"]


@dataclass
class _AuditOrigin:
    source: AuditSource
    run_id: str | None = None
    active: bool = True


_audit_context: ContextVar[_AuditContext | None] = ContextVar("audit_context", default=None)
_audit_origin: ContextVar[_AuditOrigin | None] = ContextVar("audit_origin", default=None)


def current_audit_ip_address() -> str | None:
    context = _audit_context.get()
    return context.address if context and context.active else None


def current_audit_source() -> AuditSource:
    origin = _audit_origin.get()
    if origin and origin.active:
        return origin.source
    request = _audit_context.get()
    return "human" if request and request.active else "system"


def current_audit_run_id() -> str | None:
    origin = _audit_origin.get()
    if origin and origin.active and origin.source == "ai":
        return origin.run_id
    return None


@contextmanager
def bind_audit_origin(source: AuditSource, *, run_id: str | None = None) -> Iterator[None]:
    origin = _AuditOrigin(source, run_id)
    token = _audit_origin.set(origin)
    try:
        yield
    finally:
        origin.active = False
        _audit_origin.reset(token)


@contextmanager
def bind_audit_ip_address(address: str | None) -> Iterator[None]:
    context = _AuditContext(address)
    token = _audit_context.set(context)
    try:
        yield
    finally:
        # Inherited copies share this object. Detached work cannot keep an expired request address.
        context.active = False
        _audit_context.reset(token)


def _client_address(scope: Scope) -> str | None:
    if not (client := scope.get("client")):
        return None
    try:
        # The ASGI server is responsible for applying its trusted proxy policy.
        return str(ip_address(client[0])).partition("%")[0]
    except ValueError:
        return None


class AuditIPMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        with bind_audit_ip_address(_client_address(scope)):
            await self.app(scope, receive, send)
