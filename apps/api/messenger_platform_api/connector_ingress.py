"""Separate internal ASGI listener; do not mount on the public client API."""
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from messenger_common.http import BodyLimitMiddleware

from .config import Settings
from .db import make_engine
from .provider_inbox import ProviderEvent, IngressError, ingest_event, ingest_telegram_update, ingest_email_message


def _credential(authorization):
    if not authorization or not authorization.startswith("Connector ") or len(authorization) > 256:
        raise HTTPException(401, "invalid_connector_credential")
    return authorization[10:]


def create_connector_app(settings=None, engine=None):
    settings = settings or Settings.from_env()
    engine = engine or make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app):
        from .main import assert_runtime_role
        async with engine.connect() as connection:
            await assert_runtime_role(connection)
        yield
        await engine.dispose()

    app = FastAPI(title="Internal connector ingestion", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware, max_bytes=65536)

    @app.middleware("http")
    async def metadata(request: Request, call_next):
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def error(request, code, status):
        return JSONResponse(status_code=status, content={"error": {"code": code, "request_id": request.state.request_id}})

    @app.exception_handler(IngressError)
    async def ingress_error(request, exc):
        return error(request, exc.code, exc.status_code)

    @app.exception_handler(HTTPException)
    async def auth_error(request, exc):
        return error(request, exc.detail, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return error(request, "invalid_provider_event", 422)

    @app.exception_handler(DBAPIError)
    async def storage_error(request, exc):
        return error(request, "storage_unavailable", 503)

    @app.post("/internal/v1/provider-events", status_code=202)
    async def receive(body: ProviderEvent, authorization: str | None = Header(default=None)):
        return await ingest_event(engine, settings, _credential(authorization), body)

    @app.post("/internal/v1/telegram-test/updates", status_code=202)
    async def receive_telegram(body: dict, authorization: str | None = Header(default=None)):
        return await ingest_telegram_update(engine, settings, _credential(authorization), body)

    @app.post("/internal/v1/email-test/messages", status_code=202)
    async def receive_email(request: Request, authorization: str | None = Header(default=None)):
        token = _credential(authorization)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "message/rfc822":
            raise HTTPException(415, "email_rfc822_required")
        return await ingest_email_message(engine, settings, token, await request.body())

    return app


app = create_connector_app()
