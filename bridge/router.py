"""FastAPI read-only GET routes and hardened local bridge application factory."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, TypeVar

from fastapi import APIRouter, FastAPI, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from core.config import settings
from core.logging import get_logger, redact_sensitive_data

from .schemas import (
    BridgeErrorResponse,
    BridgeForecastResponse,
    BridgeHealthResponse,
    BridgeMarketStateResponse,
    BridgeSignalEvaluateResponse,
    BridgeUniverseSearchResponse,
    JarvisIntelligenceRequestV1,
)
from .security import (
    BridgeTokenManager,
    SlidingWindowRateLimiter,
    TokenPrincipal,
    get_bridge_token_manager,
    require_bridge_scope,
    verify_loopback_request,
)
from .service import BridgeNotFoundError, BridgeValidationError, JarvisBridgeService

logger = get_logger(__name__)
T = TypeVar("T")

bridge_router = APIRouter(prefix="/api/v1/bridge", tags=["DualMind Read-Only Bridge"])
_DEFAULT_SERVICE = JarvisBridgeService()


def _get_service(request: Request) -> JarvisBridgeService:
    svc = getattr(request.app.state, "bridge_service", None)
    return svc if svc is not None else _DEFAULT_SERVICE


async def _execute_bounded(request: Request, fn: Callable[..., T], *args: Any, **kwargs: Any) -> Response:
    """Run synchronous analytical service within timeout and response byte caps."""
    try:
        model_result = await asyncio.wait_for(
            run_in_threadpool(fn, *args, **kwargs),
            timeout=float(settings.BRIDGE_REQUEST_TIMEOUT_SECONDS),
        )
    except BridgeValidationError as exc:
        err = BridgeErrorResponse(error_code="BRIDGE_VALIDATION_ERROR", detail=redact_sensitive_data(str(exc)))
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content=json.loads(err.model_dump_json()))
    except BridgeNotFoundError as exc:
        err = BridgeErrorResponse(error_code="BRIDGE_NOT_FOUND", detail=redact_sensitive_data(str(exc)))
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content=json.loads(err.model_dump_json()))
    except TimeoutError:
        err = BridgeErrorResponse(
            error_code="BRIDGE_TIMEOUT",
            detail=f"Request exceeded bridge timeout of {settings.BRIDGE_REQUEST_TIMEOUT_SECONDS}s",
        )
        return JSONResponse(status_code=status.HTTP_504_GATEWAY_TIMEOUT, content=json.loads(err.model_dump_json()))
    except Exception as exc:
        logger.error("Unhandled bridge error", error=redact_sensitive_data(str(exc)))
        err = BridgeErrorResponse(
            error_code="BRIDGE_INTERNAL_ERROR",
            detail="Internal error executing read-only bridge request",
        )
        return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content=json.loads(err.model_dump_json()))

    raw_json = model_result.model_dump_json()
    raw_bytes = raw_json.encode("utf-8")
    max_bytes = int(settings.BRIDGE_MAX_RESPONSE_BYTES)
    if len(raw_bytes) > max_bytes:
        err = BridgeErrorResponse(
            error_code="BRIDGE_RESPONSE_TOO_LARGE",
            detail=f"Response payload ({len(raw_bytes)} bytes) exceeds max cap ({max_bytes} bytes)",
        )
        return JSONResponse(status_code=status.HTTP_413_CONTENT_TOO_LARGE, content=json.loads(err.model_dump_json()))

    return Response(content=raw_bytes, media_type="application/json", status_code=status.HTTP_200_OK)


@bridge_router.get("/health", response_model=BridgeHealthResponse)
async def bridge_health_endpoint(
    request: Request,
    _principal: TokenPrincipal = require_bridge_scope("bridge:health"),
) -> Response:
    svc = _get_service(request)
    return await _execute_bounded(request, svc.get_health)


@bridge_router.get("/universe/search", response_model=BridgeUniverseSearchResponse)
async def bridge_universe_search_endpoint(
    request: Request,
    q: str = Query(default="", max_length=64),
    market: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=20, ge=1, le=100),
    _principal: TokenPrincipal = require_bridge_scope("market:read"),
) -> Response:
    svc = _get_service(request)
    return await _execute_bounded(request, svc.search_universe, query=q, market=market, limit=limit)


@bridge_router.get("/market-state/{symbol:path}", response_model=BridgeMarketStateResponse)
async def bridge_market_state_endpoint(
    request: Request,
    symbol: str,
    timeframe: str = Query(default="5m"),
    limit_candles: int = Query(default=60, ge=1, le=240),
    _principal: TokenPrincipal = require_bridge_scope("market:read"),
) -> Response:
    svc = _get_service(request)
    return await _execute_bounded(
        request,
        svc.get_market_state,
        symbol=symbol,
        timeframe=timeframe,
        limit_candles=limit_candles,
    )


@bridge_router.get("/signals/evaluate", response_model=BridgeSignalEvaluateResponse)
async def bridge_signals_evaluate_endpoint(
    request: Request,
    symbol: str = Query(..., min_length=1, max_length=40),
    timeframe: str = Query(default="5m"),
    horizon: str = Query(default="1h"),
    _principal: TokenPrincipal = require_bridge_scope("signals:read"),
) -> Response:
    svc = _get_service(request)
    return await _execute_bounded(
        request,
        svc.evaluate_signal,
        symbol=symbol,
        timeframe=timeframe,
        horizon=horizon,
    )


@bridge_router.get("/forecast/{symbol:path}", response_model=BridgeForecastResponse)
async def bridge_forecast_endpoint(
    request: Request,
    symbol: str,
    horizon: str = Query(default="1h"),
    timeframe: str = Query(default="5m"),
    _principal: TokenPrincipal = require_bridge_scope("signals:read"),
) -> Response:
    svc = _get_service(request)
    return await _execute_bounded(
        request,
        svc.get_forecast,
        symbol=symbol,
        horizon=horizon,
        timeframe=timeframe,
    )


def create_bridge_app(
    *,
    service: JarvisBridgeService | None = None,
    token_manager: BridgeTokenManager | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Create the standalone hardened loopback FastAPI app exposing ONLY read-only bridge routes."""
    app = FastAPI(
        title="JARVIS DualMind Local Bridge",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.bridge_service = service or JarvisBridgeService()
    app.state.bridge_token_manager = token_manager or get_bridge_token_manager()
    app.state.bridge_rate_limiter = rate_limiter or SlidingWindowRateLimiter()

    @app.middleware("http")
    async def enforce_read_only_loopback_boundary(request: Request, call_next):
        try:
            verify_loopback_request(request)
        except Exception as exc:
            status_code = getattr(exc, "status_code", status.HTTP_403_FORBIDDEN)
            detail = getattr(exc, "detail", "Forbidden request origin or Host header")
            err = BridgeErrorResponse(error_code="BRIDGE_HOST_FORBIDDEN", detail=str(detail))
            return JSONResponse(status_code=status_code, content=json.loads(err.model_dump_json()))

        if request.method.upper() != "GET":
            err = BridgeErrorResponse(
                error_code="BRIDGE_METHOD_NOT_ALLOWED",
                detail=f"Method {request.method} is prohibited; Phase 1 bridge allows GET requests only",
            )
            return JSONResponse(
                status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
                content=json.loads(err.model_dump_json()),
                headers={"Allow": "GET"},
            )

        return await call_next(request)

    @app.exception_handler(Exception)
    async def sanitized_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Bridge unhandled exception intercepted", error=redact_sensitive_data(str(exc)))
        err = BridgeErrorResponse(
            error_code="BRIDGE_INTERNAL_ERROR",
            detail="An unexpected internal error occurred",
        )
        return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content=json.loads(err.model_dump_json()))

    app.include_router(bridge_router)
    return app
