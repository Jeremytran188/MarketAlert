from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import httpx

from .api import accounts, alerts, markets, notifications
from .config import settings
from .db import auxiliary_engine, engine
from .providers.base import MarketError
from .providers.registry import Registry
from .security import UNSAFE, encryption_keys, hash_password, token


@asynccontextmanager
async def lifespan(app):
    config = settings()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    encryption_keys()
    app.state.dummy_password = await hash_password(token())
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), follow_redirects=False, trust_env=False) as client:
        app.state.client = client
        app.state.registry = Registry(client, config.enabled_markets)
        yield
    await engine().dispose()
    await auxiliary_engine().dispose()


app = FastAPI(title="MarketAlert", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
for router in (accounts.router, alerts.router, markets.router, notifications.router):
    app.include_router(router, prefix="/api/v1")


@app.middleware("http")
async def protect_origin(request: Request, call_next):
    if request.method in UNSAFE and request.headers.get("origin") != settings().app_origin:
        response = JSONResponse({"detail": {"code": "origin", "message": "Open MarketAlert from its configured address."}},
                                status_code=403)
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    # Never echo webhook URLs, passwords, tokens or malformed JSON values.
    fields = sorted({item["loc"][1] for item in error.errors()
                     if len(item["loc"]) > 1 and item["type"] not in {"extra_forbidden", "json_invalid"}
                     and isinstance(item["loc"][1], str)})
    return JSONResponse({"detail": {"code": "validation", "message": "Check the highlighted request fields.",
                                    "fields": fields}}, status_code=422)


@app.exception_handler(MarketError)
async def invalid_market(request, error):
    return JSONResponse({"detail": {"code": error.code, "message": str(error)}}, status_code=error.status)
