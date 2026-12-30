"""Read-only trading signal API."""
from __future__ import annotations

from typing import Optional
import logging
from fastapi import APIRouter, HTTPException, Query, Request, Security
from fastapi.security import APIKeyCookie
from src.auth import COOKIE_NAME
from src.saas import saas_enabled
from api.v1.schemas.trading_signals import TradingSignalResponse
from src.services.trading_signal_service import TradingSignalService

router = APIRouter(dependencies=[Security(APIKeyCookie(name=COOKIE_NAME, auto_error=False))])
logger = logging.getLogger(__name__)


@router.get("", response_model=TradingSignalResponse, summary="List trading signals")
def list_trading_signals(
    request: Request,
    stock_code: Optional[str] = Query(None),
    watchlist_stock_code: Optional[str] = Query(None),
    signal_period: Optional[str] = Query(None, pattern="^(daily|intraday)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> TradingSignalResponse:
    if saas_enabled() and getattr(request.state, "saas_user", None) is None:
        raise HTTPException(status_code=401, detail={"error": "unauthorized", "message": "Login required"})
    try:
        return TradingSignalResponse(**TradingSignalService().snapshot(
            stock_code=stock_code,
            watchlist_stock_code=watchlist_stock_code,
            signal_period=signal_period,
            page=page,
            page_size=page_size,
        ))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": "invalid_stock_code", "message": str(exc)}) from exc
    except Exception as exc:
        logger.error("Trading signal API failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail={"error": "trading_signals_unavailable", "message": "交易信号暂时不可用"}) from exc
