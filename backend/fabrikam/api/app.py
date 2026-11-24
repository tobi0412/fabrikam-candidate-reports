from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from os import environ
from uuid import UUID

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from psycopg import OperationalError
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from starlette.exceptions import HTTPException

from fabrikam.api.dependencies import Portal
from fabrikam.api.http import ApiError, invalid, not_found
from fabrikam.api.openapi import generate
from fabrikam.database import database_url, now_utc
from fabrikam.engines import PdfEngine, WordEngine, default_pdf, default_word


def create_app(
    *,
    url: str | None = None,
    origin: str | None = None,
    secure_cookie: bool | None = None,
    clock: Callable[[], datetime] = now_utc,
    word: WordEngine | None = None,
    pdf: PdfEngine | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        load_dotenv()
        mode = environ.get("PORTAL_AUTH_MODE", "local")
        if mode not in {"local", "entra"}:
            raise ValueError("Invalid PORTAL_AUTH_MODE")
        tenant = UUID(environ["PORTAL_ENTRA_TENANT_ID"]) if mode == "entra" else None
        async with AsyncConnectionPool(
            url or database_url(),
            kwargs={"autocommit": True, "row_factory": dict_row},
            open=False,
            min_size=1,
            max_size=10,
        ) as pool:
            await pool.wait()
            application.state.portal = Portal(
                pool,
                origin
                if origin is not None
                else environ.get("PORTAL_ORIGIN", "http://localhost:3000"),
                secure_cookie
                if secure_cookie is not None
                else environ.get("PORTAL_SECURE_COOKIE") == "1",
                clock,
                word if word is not None else default_word(),
                pdf if pdf is not None else default_pdf(),
                tenant,
            )
            yield

    application = FastAPI(
        title="Fabrikam Candidate Reports",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )

    @application.exception_handler(ApiError)
    async def api_error(_: Request, error: ApiError) -> JSONResponse:
        return JSONResponse(error.body, status_code=error.status)

    @application.exception_handler(RequestValidationError)
    async def validation_error(
        _: Request, error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(invalid().body, status_code=422)

    @application.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> JSONResponse:
        if error.status_code == 405:
            return JSONResponse(
                {
                    "code": "method_not_allowed",
                    "message": "This endpoint does not support that HTTP method.",
                },
                status_code=405,
                headers=error.headers,
            )
        if error.status_code == 404:
            return JSONResponse(not_found().body, status_code=404)
        return JSONResponse(
            {
                "code": "invalid_request",
                "message": "Check the request method and path.",
            },
            status_code=error.status_code,
            headers=error.headers,
        )

    @application.middleware("http")
    async def uncached(request: Request, call_next: Callable) -> Response:
        try:
            response = await call_next(request)
        except OperationalError:
            response = JSONResponse(
                {
                    "code": "database_unavailable",
                    "message": "The portal lost access to its database. Try again shortly.",
                },
                status_code=503,
            )
        except Exception:  # noqa: BLE001
            # Driver and engine diagnostics can include uploaded data.
            response = JSONResponse(
                {
                    "code": "internal_error",
                    "message": "The request could not be completed.",
                },
                status_code=500,
            )
        response.headers["Cache-Control"] = "no-store"
        return response

    from fabrikam.api import candidates, sessions, templates

    routers = (sessions.router, candidates.router, templates.router)
    for router in routers:
        application.include_router(router, prefix="/api/v1")

    def openapi() -> dict[str, object]:
        if application.openapi_schema is None:
            routes = [
                route
                for router in routers
                for route in router.routes
                if isinstance(route, APIRoute)
            ]
            application.openapi_schema = generate(application, routes)
        return application.openapi_schema

    application.openapi = openapi
    return application


app = create_app()
