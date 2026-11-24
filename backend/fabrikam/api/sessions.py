import secrets
from datetime import timedelta

from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

from fabrikam.accounts import password_hasher
from fabrikam.api.dependencies import (
    COOKIE,
    Both,
    Database,
    PortalConfig,
    token_hash,
    validate_envelope,
)
from fabrikam.api.http import ApiError, SignIn, read_json, require_empty, timestamp
from fabrikam.api.openapi import transport
from fabrikam.api.views import Session
from fabrikam.database import fetch, write_lock

router = APIRouter()
# Unknown usernames still incur password verification cost.
DUMMY_HASH = password_hasher.hash(secrets.token_urlsafe(32))
SESSION_DURATION = timedelta(hours=24)


@router.post("/session", response_model=Session, openapi_extra=transport(SignIn))
async def sign_in(
    request: Request, response: Response, config: PortalConfig, connection: Database
) -> dict[str, object]:
    validate_envelope(request, config)
    if config.entra_tenant is not None:
        raise ApiError(403, "forbidden", "Use Microsoft sign-in for this portal.")
    credentials = await read_json(request, SignIn)
    account = await fetch(
        connection,
        "SELECT id, username, password_hash, role FROM accounts WHERE username = %s",
        (credentials.username,),
    )
    # Unknown usernames share a bucket so arbitrary input cannot grow this table.
    bucket = account["id"] if account else "unknown"
    attempt = await fetch(
        connection,
        """
        INSERT INTO login_attempts VALUES (%s, now(), 1)
        ON CONFLICT (bucket) DO UPDATE SET
            attempts = CASE WHEN login_attempts.started_at <= now() - interval '5 minutes'
                            THEN 1 ELSE login_attempts.attempts + 1 END,
            started_at = CASE WHEN login_attempts.started_at <= now() - interval '5 minutes'
                              THEN now() ELSE login_attempts.started_at END
        WHERE login_attempts.attempts < 10
           OR login_attempts.started_at <= now() - interval '5 minutes'
        RETURNING started_at
        """,
        (bucket,),
    )
    if attempt is None:
        raise ApiError(
            429,
            "login_rate_limited",
            "Too many sign-in attempts. Try again in five minutes.",
        )
    try:
        await run_in_threadpool(
            password_hasher.verify,
            account["password_hash"] if account else DUMMY_HASH,
            credentials.password,
        )
    except VerifyMismatchError:
        raise ApiError(
            401, "invalid_credentials", "The username or password is incorrect."
        ) from None
    if account is None:
        raise ApiError(
            401, "invalid_credentials", "The username or password is incorrect."
        )

    token = secrets.token_urlsafe(32)
    async with connection.transaction():
        await write_lock(connection)
        await connection.execute(
            "DELETE FROM login_attempts WHERE bucket = %s", (bucket,)
        )
        if previous := request.cookies.get(COOKIE):
            await connection.execute(
                "DELETE FROM sessions WHERE token_hash = %s", (token_hash(previous),)
            )
        expires = config.clock() + SESSION_DURATION
        await connection.execute(
            "INSERT INTO sessions (token_hash, account_id, expires_at) VALUES (%s, %s, %s)",
            (token_hash(token), account["id"], expires),
        )
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(SESSION_DURATION.total_seconds()),
        expires=expires,
        path="/api/v1",
        httponly=True,
        secure=config.secure_cookie,
        samesite="lax",
    )
    return {
        "account_id": account["id"],
        "username": account["username"],
        "role": account["role"],
        "expires_at": timestamp(expires),
    }


@router.get("/session", response_model=Session)
async def session_info(request: Request, session: Both) -> dict[str, object]:
    await require_empty(request)
    return session


@router.delete("/session", status_code=204)
async def sign_out(
    request: Request, _: Both, config: PortalConfig, connection: Database
) -> Response:
    await require_empty(request)
    if config.entra_tenant is not None:
        raise ApiError(403, "forbidden", "Use the portal sign-out link.")
    await connection.execute(
        "DELETE FROM sessions WHERE token_hash = %s",
        (token_hash(request.cookies[COOKIE]),),
    )
    response = Response(status_code=204)
    response.delete_cookie(
        COOKIE,
        path="/api/v1",
        httponly=True,
        secure=config.secure_cookie,
        samesite="lax",
    )
    return response
