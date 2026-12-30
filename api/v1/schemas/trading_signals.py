"""Trading signal API schemas."""
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class TradingSignalEvent(BaseModel):
    id: int
    stock_code: str
    signal_period: str
    signal_type: str
    stage: str
    reason: str
    metrics: Dict[str, Any] = Field(default_factory=dict)
    data_source: Optional[str] = None
    data_timestamp: Optional[str] = None
    trading_date: Optional[str] = None
    rule_version: str


class TradingSignalEvents(BaseModel):
    items: List[TradingSignalEvent] = Field(default_factory=list)
    total: int
    page: int
    page_size: int


class TradingSignalResponse(BaseModel):
    items: List[str] = Field(default_factory=list)
    watchlist: List[str] = Field(default_factory=list)
    target_code: Optional[str] = None
    target_mode: str = "watchlist"
    watchlist_version: str
    monitor_limit: int
    enabled: bool
    stages: Dict[str, str] = Field(default_factory=dict)
    status: Dict[str, str] = Field(default_factory=dict)
    events: TradingSignalEvents
