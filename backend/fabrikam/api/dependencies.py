import hashlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request
from psycopg_pool import AsyncConnectionPool

from fabrikam.api.http import ApiError, invalid, timestamp
from fabrikam.database import Connection, fetch
from fabrikam.engines import PdfEngine, WordEngine

COOKIE = "fabrikam_session"


@dataclass(frozen=True)
class Portal:
    pool: AsyncConnectionPool[Connection]
    origin: str
    secure_cookie: bool
    clock: Callable[[], datetime]
    word: WordEngine
    pdf: PdfEngine


def portal(request: Request) -> Portal:
    return request.app.state.portal


PortalConfig = Annotated[Portal, Depends(portal)]


async def database(config: PortalConfig) -> AsyncIterator[Connection]:
    async with config.pool.connection() as connection:
        yield connection


Database = Annotated[Connection, Depends(database)]


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def validate_envelope(request: Request, config: Portal) -> None:
    if request.method in {"POST", "PATCH", "DELETE"} and request.headers.getlist(
        "origin"
    ) != [config.origin]:
        raise ApiError(403, "invalid_origin", "Use the portal origin for this action.")
    if request.scope["query_string"]:
        raise invalid()


async def get_session(
    request: Request, config: Portal, connection: Connection, manager: bool = False
) -> dict[str, object]:
    token = request.cookies.get(COOKIE)
    row = None
    if token:
        row = await fetch(
            connection,
            """
            SELECT a.id, a.username, a.role, s.expires_at
            FROM sessions s JOIN accounts a ON a.id = s.account_id
            WHERE s.token_hash = %s AND s.expires_at > %s
            """,
            (token_hash(token), config.clock()),
        )
    if row is None:
        raise ApiError(401, "authentication_required", "Sign in to continue.")
    if manager and row["role"] != "Manager":
        raise ApiError(403, "forbidden", "A Manager account is required.")
    validate_envelope(request, config)
    return {
        "account_id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "expires_at": timestamp(row["expires_at"]),
    }


async def both(
    request: Request, config: PortalConfig, connection: Database
) -> dict[str, object]:
    return await get_session(request, config, connection)


async def manager(
    request: Request, config: PortalConfig, connection: Database
) -> dict[str, object]:
    return await get_session(request, config, connection, manager=True)


Both = Annotated[dict[str, object], Depends(both)]
Manager = Annotated[dict[str, object], Depends(manager)]
