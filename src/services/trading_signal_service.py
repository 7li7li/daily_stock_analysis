"""Deterministic daily and intraday trading signals.

The service deliberately keeps signal generation separate from alert rules.  It
uses completed daily bars and, when Futu OpenD is available, completed one
minute bars.  Missing intraday data is reported to callers instead of being
replaced with an estimate.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, datetime, time, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from data_provider.base import DataFetcherManager
from src.config import get_config
from src.core.trading_calendar import MarketPhase, get_effective_trading_date, get_market_now, infer_market_phase
from src.services.system_config_service import SystemConfigService
from src.storage import DatabaseManager, TradingSignalEventRecord, TradingSignalNotificationRecord
from src.saas import current_user_id, saas_enabled

logger = logging.getLogger(__name__)

RULE_VERSION = "v4"
MAX_INTRADAY_STOCKS = 10
ABNORMAL_MOVE_THRESHOLDS = {3: (20.0, 30.0), 10: (100.0, 100.0), 30: (200.0, 200.0)}
ABNORMAL_DROP_REFERENCE_THRESHOLDS = {3: (20.0, 30.0), 10: (50.0, 50.0), 30: (70.0, 70.0)}
ABNORMAL_MOVE_PREWARNING_RATIO = 0.8
_CN_STOCK_RE = re.compile(r"^(?:SH\.?|SZ\.?|)(?:000|001|002|003|300|301|600|601|603|605|688|689)\d{3}$", re.I)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _number(value: Any) -> Optional[float]:
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _normalise_cn_code(raw: str) -> Optional[str]:
    value = str(raw or "").strip().upper()
    if value.endswith((".SH", ".SZ")):
        core = value[:-3]
        value = core if core.startswith(("SH", "SZ")) else value[-2:] + core
    value = value.replace(".", "")
    if not _CN_STOCK_RE.fullmatch(value):
        return None
    if value.startswith(("SH", "SZ")):
        return value
    return ("SH" if value.startswith(("600", "601", "603", "605", "688", "689")) else "SZ") + value


def _abnormal_move_threshold(stock_code: str) -> float:
    """Return the first-version three-day abnormal-move threshold for A shares."""
    code = str(stock_code or "").upper().replace(".", "")
    return 30.0 if code.startswith(("SH688", "SH689", "SZ300", "SZ301")) else 20.0


def _timestamp(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return None
    result = parsed.to_pydatetime()
    if result.tzinfo is not None:
        result = result.astimezone(timezone.utc).replace(tzinfo=None)
    return result


def _completed_daily(df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    output = df.copy()
    output["date"] = pd.to_datetime(output.get("date"), errors="coerce").dt.date
    for column in ("open", "high", "low", "close", "volume", "amount"):
        if column not in output:
            output[column] = None
        output[column] = pd.to_numeric(output[column], errors="coerce")
    output = output.dropna(subset=["date", "high", "low", "close", "volume"])
    if output.empty:
        return output
    effective = get_effective_trading_date("cn")
    return output[output["date"] <= effective].sort_values("date").reset_index(drop=True)


def _daily_events(stock_code: str, df: pd.DataFrame, source: str) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    data = _completed_daily(df, stock_code)
    if len(data) < 25:
        return None, []
    close = data["close"]
    volume = data["volume"]
    ma5 = close.rolling(5).mean()
    ma10 = close.rolling(10).mean()
    ma20 = close.rolling(20).mean()
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    current = data.iloc[-1]
    previous = data.iloc[-2]
    c = float(current["close"])
    m5, m10, m20 = (float(series.iloc[-1]) for series in (ma5, ma10, ma20))
    prev_m10, prev_m20 = float(ma10.iloc[-2]), float(ma20.iloc[-2])
    recent_high = float(data["high"].iloc[-21:-1].max())
    recent_low = float(data["low"].iloc[-11:-1].min())
    volume_avg = float(volume.iloc[-21:-1].mean())
    volume_ratio = float(current["volume"] / volume_avg) if volume_avg > 0 else None
    five_day_return = float((c / float(close.iloc[-6]) - 1) * 100)
    if c < recent_low or (c < m20 and float(previous["close"]) >= prev_m20):
        stage = "risk"
    elif c < m20:
        stage = "empty_watch"
    elif m5 > m10 > m20 and five_day_return >= 8:
        stage = "acceleration"
    elif m5 > m10 > m20:
        stage = "rising"
    else:
        stage = "entry_watch"
    metrics = {"close": round(c, 4), "ma5": round(m5, 4), "ma10": round(m10, 4), "ma20": round(m20, 4), "volume_ratio": round(volume_ratio, 4) if volume_ratio is not None else None}
    rows: List[Dict[str, Any]] = []

    def add(signal_type: str, reason: str, extra: Optional[Dict[str, Any]] = None) -> None:
        rows.append({"stock_code": stock_code, "signal_period": "daily", "signal_type": signal_type, "stage": stage, "reason": reason, "metrics": {**metrics, **(extra or {})}, "data_source": source, "data_timestamp": _timestamp(current["date"]), "trading_date": current["date"]})

    if c >= m20 and float(previous["close"]) < prev_m20 and volume_ratio is not None and volume_ratio >= 1.2:
        add("建仓", "收盘上穿 MA20 且成交量达到前 20 日均量的 1.2 倍")
    if c > recent_high and volume_ratio is not None and volume_ratio >= 1.2:
        add("启动", "放量突破前 20 日最高价", {"breakout_high": recent_high})
        if volume_ratio >= 1.5:
            add("看多启动点", "放量突破前 20 日最高价，量比达到 1.5")
    if float(macd.iloc[-2]) <= float(signal.iloc[-2]) < float(macd.iloc[-1]):
        add("金叉", "MACD 快线上穿信号线")
    if stage in {"rising", "acceleration"} and c > float(data["high"].iloc[-11:-1].max()):
        add("推进", "上升阶段突破前 10 日最高价")
    if m5 > m10 > m20 and c >= m5:
        add("加仓观察", "均线保持多头排列且收盘在 MA5 上方")
    if c < m10 <= float(previous["close"]) and c >= m20:
        add("卖点", "收盘下穿 MA10")
    if c < m20 <= float(previous["close"]):
        add("了结", "收盘下穿 MA20")
    if c < recent_low:
        add("短期支撑失守", "收盘跌破前 10 日最低价")
    if float(macd.iloc[-2] - signal.iloc[-2]) >= 0 > float(macd.iloc[-1] - signal.iloc[-1]):
        add("趋势衰退", "MACD 快线下穿信号线")
    if c >= m20 * 1.10:
        add("高位异常波动", "收盘高出 MA20 达到 10%")
    three_day_threshold = _abnormal_move_threshold(stock_code)
    for window, (main_board_threshold, growth_board_threshold) in ABNORMAL_MOVE_THRESHOLDS.items():
        if len(data) <= window + 1:
            continue
        reference_threshold = growth_board_threshold if window == 3 and three_day_threshold == 30.0 else main_board_threshold
        prewarning_threshold = reference_threshold * ABNORMAL_MOVE_PREWARNING_RATIO
        window_return = float((c / float(close.iloc[-(window + 1)]) - 1) * 100)
        previous_window_return = float((float(previous["close"]) / float(close.iloc[-(window + 2)]) - 1) * 100)
        if window_return >= prewarning_threshold and previous_window_return < prewarning_threshold:
            add(
                f"异动预警（{window}日）",
                f"近 {window} 个已完成交易日累计上涨 {window_return:.2f}%，首次达到提前预警线 {prewarning_threshold:.0f}%（异动观察参考线 {reference_threshold:.0f}%）",
                {
                    "abnormal_window_days": window,
                    "abnormal_return_pct": round(window_return, 4),
                    "abnormal_prewarning_threshold_pct": prewarning_threshold,
                    "abnormal_move_reference_threshold_pct": reference_threshold,
                },
            )
    for window, (main_board_threshold, growth_board_threshold) in ABNORMAL_DROP_REFERENCE_THRESHOLDS.items():
        if len(data) <= window + 1:
            continue
        reference_threshold = growth_board_threshold if window == 3 and three_day_threshold == 30.0 else main_board_threshold
        prewarning_threshold = -reference_threshold * ABNORMAL_MOVE_PREWARNING_RATIO
        window_return = float((c / float(close.iloc[-(window + 1)]) - 1) * 100)
        previous_window_return = float((float(previous["close"]) / float(close.iloc[-(window + 2)]) - 1) * 100)
        if window_return <= prewarning_threshold and previous_window_return > prewarning_threshold:
            add(
                f"异动下跌预警（{window}日）",
                f"近 {window} 个已完成交易日累计下跌 {abs(window_return):.2f}%，首次达到下跌预警线 {abs(prewarning_threshold):.0f}%（下跌异动观察参考线 {reference_threshold:.0f}%）",
                {
                    "abnormal_window_days": window,
                    "abnormal_return_pct": round(window_return, 4),
                    "abnormal_prewarning_threshold_pct": prewarning_threshold,
                    "abnormal_move_reference_threshold_pct": -reference_threshold,
                },
            )
    return stage, rows


def _akshare_intraday(stock_code: str, previous_close: Optional[float]) -> Tuple[pd.DataFrame, Optional[float], str]:
    """Fetch one-minute A-share bars from AkShare's Eastmoney adapter."""
    try:
        import akshare as ak
        from data_provider.akshare_fetcher import _akshare_call_with_timeout

        now = get_market_now("cn").replace(tzinfo=None)
        raw = _akshare_call_with_timeout(
            ak.stock_zh_a_hist_min_em,
            symbol=stock_code[-6:],
            start_date=now.replace(hour=9, minute=0, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S"),
            end_date=now.strftime("%Y-%m-%d %H:%M:%S"),
            period="1",
            adjust="",
            timeout=10,
            call_name="ak.stock_zh_a_hist_min_em",
        )
        if raw is None or raw.empty:
            return pd.DataFrame(), previous_close, "AkShare 东财分钟行情暂无数据"
        rows = raw.rename(columns={
            "时间": "timestamp",
            "开盘": "open",
            "收盘": "close",
            "最高": "high",
            "最低": "low",
            "成交量": "volume",
            "成交额": "amount",
        }).copy()
        rows["timestamp"] = pd.to_datetime(rows.get("timestamp"), errors="coerce")
        for column in ("open", "close", "high", "low", "volume", "amount"):
            if column not in rows:
                rows[column] = None
            rows[column] = pd.to_numeric(rows[column], errors="coerce")
        rows = rows.dropna(subset=["timestamp", "close", "high", "low", "volume"])
        current_minute = now.replace(second=0, microsecond=0)
        rows = rows[
            (rows["timestamp"].dt.date == now.date())
            & (rows["timestamp"] < current_minute)
        ].sort_values("timestamp").reset_index(drop=True)
        # Eastmoney minute volume is reported in lots while amount is in CNY.
        rows["volume"] = rows["volume"] * 100
        rows["capital_flow"] = None
        return rows, previous_close, "AkShare 东财 1 分钟（大单资金流不可用）"
    except Exception as exc:
        logger.warning("Trading signal AkShare intraday fetch failed for %s: %s", stock_code, exc)
        return pd.DataFrame(), previous_close, "AkShare 东财分钟行情不可用"


def _futu_intraday(stock_code: str, previous_close: Optional[float] = None) -> Tuple[pd.DataFrame, Optional[float], str]:
    fetcher = None
    try:
        from data_provider.futu_fetcher import FutuFetcher, _futu_symbol
        if infer_market_phase("cn") != MarketPhase.INTRADAY:
            return pd.DataFrame(), None, "非连续竞价时段"
        if not FutuFetcher.has_configured_endpoint():
            return _akshare_intraday(stock_code, previous_close)
        fetcher = FutuFetcher()
        context = fetcher._get_ctx()
        symbol = _futu_symbol(stock_code)
        if context is None or not symbol:
            return _akshare_intraday(stock_code, previous_close)
        import futu as ft
        ret, bars, _ = context.request_history_kline(symbol, ktype=ft.KLType.K_1M, max_count=240)
        if ret != ft.RET_OK or bars is None or bars.empty:
            return _akshare_intraday(stock_code, previous_close)
        rows = bars.rename(columns={"time_key": "timestamp", "turnover": "amount"}).copy()
        rows["timestamp"] = pd.to_datetime(rows["timestamp"], errors="coerce")
        rows = rows.dropna(subset=["timestamp", "close", "high", "low", "volume"])
        now = get_market_now("cn").replace(tzinfo=None, second=0, microsecond=0)
        rows = rows[rows["timestamp"] < now].sort_values("timestamp").reset_index(drop=True)
        try:
            snapshot_ret, snapshot = context.get_market_snapshot([symbol])
            if snapshot_ret == ft.RET_OK and snapshot is not None and not snapshot.empty:
                snapshot_previous_close = _number(snapshot.iloc[0].get("prev_close_price"))
                if snapshot_previous_close is not None:
                    previous_close = snapshot_previous_close
        except Exception as exc:
            logger.warning("Trading signal previous close fetch failed for %s: %s", stock_code, exc)
        flow_ret, flow_rows = context.get_capital_flow(symbol)
        if flow_ret == ft.RET_OK and isinstance(flow_rows, list):
            flow_by_time = {
                _timestamp(item.get("capital_flow_item_time")): (
                    (_number(item.get("big_in_flow")) or 0.0)
                    + (_number(item.get("super_in_flow")) or 0.0)
                )
                for item in flow_rows
                if isinstance(item, dict)
            }
            rows["capital_flow"] = rows["timestamp"].map(flow_by_time)
        else:
            rows["capital_flow"] = None
            return rows, previous_close, "Futu OpenD"
    except Exception as exc:  # provider boundary must not break daily signals
        logger.warning("Trading signal intraday fetch failed for %s: %s", stock_code, exc)
        return _akshare_intraday(stock_code, previous_close)
    finally:
        if fetcher is not None:
            try:
                fetcher.close()
            except Exception as exc:
                logger.warning("Trading signal Futu context close failed: %s", exc)


def _intraday_events(stock_code: str, bars: pd.DataFrame, source: str, previous_close: Optional[float] = None, daily_stage: Optional[str] = None, daily_high_risk: bool = False) -> List[Dict[str, Any]]:
    if len(bars) < 6:
        return []
    bars = bars.copy()
    bars["timestamp"] = pd.to_datetime(bars["timestamp"], errors="coerce")
    bars = bars.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    if len(bars) < 6:
        return []
    latest_date = bars.iloc[-1]["timestamp"].date()
    bars = bars[bars["timestamp"].dt.date == latest_date].reset_index(drop=True)
    if len(bars) < 6:
        return []
    recent = bars.iloc[-6:]
    if not all(
        (right - left).total_seconds() == 60
        for left, right in zip(recent["timestamp"].iloc[:-1], recent["timestamp"].iloc[1:])
    ):
        return []
    bars = bars.iloc[:].reset_index(drop=True)
    amount_values = bars.get("amount")
    bars["amount"] = pd.to_numeric(
        amount_values if amount_values is not None else pd.Series(index=bars.index, dtype="float64"),
        errors="coerce",
    ).fillna(0)
    bars["volume"] = pd.to_numeric(bars["volume"], errors="coerce").fillna(0)
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    bars["high"] = pd.to_numeric(bars["high"], errors="coerce")
    bars["low"] = pd.to_numeric(bars["low"], errors="coerce")
    flow_values = bars.get("capital_flow")
    bars["capital_flow"] = pd.to_numeric(
        flow_values if flow_values is not None else pd.Series(index=bars.index, dtype="float64"),
        errors="coerce",
    )
    latest = bars.iloc[-1]
    previous = bars.iloc[-2]
    volume_mean = float(bars["volume"].iloc[-6:-1].mean())
    volume_ratio = float(latest["volume"] / volume_mean) if volume_mean > 0 else 0
    day = bars[bars["timestamp"].dt.date == latest["timestamp"].date()]
    day_volume = float(day["volume"].sum())
    day_amount = float(day["amount"].sum())
    vwap = day_amount / day_volume if day_volume > 0 else None
    direction: Optional[Tuple[str, str]] = None
    if vwap is not None and volume_ratio >= 1.5 and float(previous["close"]) >= vwap and float(latest["close"]) < vwap:
        direction = ("卖出观察", "放量跌破盘中均价")
    elif vwap is not None and volume_ratio >= 1.5 and float(previous["low"]) <= vwap * 1.002 and float(previous["close"]) >= vwap and float(latest["close"]) > float(previous["high"]):
        direction = ("强势确认", "回踩盘中均价后放量突破上一分钟高点")
    elif volume_ratio >= 1.5 and float(latest["close"]) > float(day["high"].iloc[:-1].max() if len(day) > 1 else previous["high"]):
        direction = ("冲高确认", "放量突破此前日内高点")
    elif vwap is not None and volume_ratio >= 1.5 and float(previous["close"]) <= vwap and float(latest["close"]) > vwap:
        direction = ("买入观察", "放量收复盘中均价")
    events: List[Dict[str, Any]] = []
    metrics = {"close": round(float(latest["close"]), 4), "volume_ratio": round(volume_ratio, 4), "vwap": round(vwap, 4) if vwap is not None else None}
    if direction:
        reason = direction[1]
        if daily_stage in {"rising", "acceleration"}:
            reason += "（日线共振）"
        elif daily_high_risk:
            reason += "（日线高位风险）"
        events.append({"stock_code": stock_code, "signal_period": "intraday", "signal_type": direction[0], "stage": "intraday", "reason": reason, "metrics": {**metrics, "daily_stage": daily_stage}, "data_source": source, "data_timestamp": _timestamp(latest["timestamp"]), "trading_date": latest["timestamp"].date()})
    flow_delta = None
    if bars["capital_flow"].notna().sum() >= 2:
        flow_delta = float(bars["capital_flow"].iloc[-1] - bars["capital_flow"].iloc[-2])
        turnover = _number(latest["amount"])
        if turnover and abs(flow_delta) >= turnover * 0.15:
            events.append({"stock_code": stock_code, "signal_period": "intraday", "signal_type": "净额突增" if flow_delta > 0 else "净额突减", "stage": "intraday", "reason": "大单净额较上一分钟变化达到当分钟成交额的 15%", "metrics": {**metrics, "capital_flow_delta": round(flow_delta, 2)}, "data_source": source, "data_timestamp": _timestamp(latest["timestamp"]), "trading_date": latest["timestamp"].date()})
    if previous_close and previous_close > 0 and len(day) >= 2:
        prior_highs = day["high"].cummax()
        near_high = (
            float(day.iloc[-2]["close"]) >= float(prior_highs.iloc[-2]) * 0.998
            and float(day.iloc[-1]["close"]) >= float(prior_highs.iloc[-1]) * 0.998
        )
        if float(latest["close"]) / previous_close - 1 >= 0.03 and near_high:
            events.append({"stock_code": stock_code, "signal_period": "intraday", "signal_type": "日内高位预警", "stage": "intraday", "reason": "较昨收涨幅达到 3%，连续两根收盘接近日内高点", "metrics": {**metrics, "change_pct": round((float(latest["close"]) / previous_close - 1) * 100, 4)}, "data_source": source, "data_timestamp": _timestamp(latest["timestamp"]), "trading_date": latest["timestamp"].date()})
    return events


class TradingSignalService:
    def __init__(self, manager: Optional[DataFetcherManager] = None):
        self.manager = manager or DataFetcherManager()
        self._daily_context: Dict[str, Tuple[Optional[str], bool]] = {}
        self._previous_close_context: Dict[str, Optional[float]] = {}
        self._background_status: Dict[str, str] = {}

    def _load_background_context(self, stock_code: str) -> Dict[str, Any]:
        context: Dict[str, Any] = {}
        try:
            index_df, index_source = self.manager.get_daily_data("sh000300", days=5)
            index_data = _completed_daily(index_df, "sh000300")
            if len(index_data) >= 2:
                previous_close = float(index_data["close"].iloc[-2])
                current_close = float(index_data["close"].iloc[-1])
                context["index_change_pct"] = round((current_close / previous_close - 1) * 100, 4) if previous_close else None
                context["index_source"] = index_source
                self._background_status["index"] = "available"
            else:
                self._background_status["index"] = "unavailable"
        except Exception as exc:
            logger.warning("Trading signal index context failed: %s", exc)
            self._background_status["index"] = "unavailable"
        try:
            boards = self.manager.get_belong_boards(stock_code)
            names = [str(item.get("name", "")).strip() for item in boards if isinstance(item, dict) and str(item.get("name", "")).strip()]
            if names:
                context["board_names"] = names[:5]
                self._background_status["board"] = "available"
            else:
                self._background_status["board"] = "unavailable"
        except Exception as exc:
            logger.warning("Trading signal board context failed for %s: %s", stock_code, exc)
            self._background_status["board"] = "unavailable"
        return context

    def evaluate_code(self, stock_code: str, *, include_intraday: bool = True) -> Tuple[Optional[str], List[Dict[str, Any]], Dict[str, str]]:
        """Evaluate one normalized code without changing the watchlist or history."""
        code = _normalise_cn_code(stock_code)
        if code is None:
            raise ValueError("仅支持沪深 A 股正股代码，例如 600519 或 SZ000001")
        daily, source = self.manager.get_daily_data(code, days=90)
        stage, daily_events = _daily_events(code, daily, source)
        completed_daily = _completed_daily(daily, code)
        effective_date = get_effective_trading_date("cn")
        prior_rows = completed_daily[completed_daily["date"] < effective_date]
        previous_close = float(prior_rows.iloc[-1]["close"]) if not prior_rows.empty else None
        context = self._load_background_context(code)
        daily_high_risk = any(item["signal_type"] == "高位异常波动" for item in daily_events)
        for event in daily_events:
            event["metrics"].update(context)
        events = list(daily_events)
        status = {
            "daily": "available" if stage else "unavailable",
            "intraday": "unavailable",
            "intraday_message": "未请求盘中数据",
            "index": self._background_status.get("index", "unavailable"),
            "board": self._background_status.get("board", "unavailable"),
        }
        if include_intraday:
            bars, previous_close, intraday_source = _futu_intraday(code, previous_close)
            if not bars.empty:
                events.extend(_intraday_events(code, bars, intraday_source, previous_close, stage, daily_high_risk))
                status["intraday"] = "available"
                status["intraday_message"] = intraday_source
            else:
                status["intraday_message"] = intraday_source
        return stage, events, status

    @staticmethod
    def stock_codes() -> Tuple[List[str], str]:
        service = SystemConfigService()
        codes, version = service.get_watchlist_snapshot()
        return [code for code in (_normalise_cn_code(item) for item in codes) if code], version

    def run_once(self) -> Dict[str, int]:
        codes, _ = self.stock_codes()
        stats = {"daily": 0, "intraday": 0, "stored": 0, "degraded": 0}
        phase = infer_market_phase("cn")
        persist_daily = phase in {MarketPhase.POSTMARKET, MarketPhase.NON_TRADING}
        for stock_code in codes:
            try:
                daily, source = self.manager.get_daily_data(stock_code, days=90)
                stage, events = _daily_events(stock_code, daily, source)
                completed_daily = _completed_daily(daily, stock_code)
                effective_date = get_effective_trading_date("cn")
                prior_rows = completed_daily[completed_daily["date"] < effective_date]
                previous_close = float(prior_rows.iloc[-1]["close"]) if not prior_rows.empty else None
                self._previous_close_context[stock_code] = previous_close
                self._daily_context[stock_code] = (stage, any(item["signal_type"] == "高位异常波动" for item in events))
                context = self._load_background_context(stock_code)
                for event in events:
                    event["metrics"].update(context)
                stats["daily"] += 1
                if persist_daily:
                    stats["stored"] += self._store(events)
                if stage is None:
                    stats["degraded"] += 1
            except Exception as exc:
                logger.warning("Trading signal daily evaluation failed for %s: %s", stock_code, exc)
                stats["degraded"] += 1
        for stock_code in codes[:MAX_INTRADAY_STOCKS]:
            bars, previous_close, source = _futu_intraday(stock_code, self._previous_close_context.get(stock_code))
            if bars.empty:
                stats["degraded"] += 1
                continue
            daily_stage, daily_high_risk = self._daily_context.get(stock_code, (None, False))
            events = _intraday_events(stock_code, bars, source, previous_close, daily_stage, daily_high_risk)
            stats["intraday"] += 1
            stats["stored"] += self._store(events)
        return stats

    @staticmethod
    def _store(events: Iterable[Dict[str, Any]]) -> int:
        events = list(events)
        if not events:
            return 0
        session = DatabaseManager.get_instance().get_session()
        stored = 0
        new_events: List[Dict[str, Any]] = []
        owner_id = current_user_id() if saas_enabled() else None
        owner_key = owner_id or "__local__"
        try:
            for event in events:
                existing = session.query(TradingSignalEventRecord.id).filter_by(
                    owner_key=owner_key,
                    stock_code=event["stock_code"], signal_period=event["signal_period"],
                    signal_type=event["signal_type"], data_timestamp=event["data_timestamp"],
                    rule_version=RULE_VERSION,
                ).first()
                if existing is not None:
                    continue
                record = TradingSignalEventRecord(
                    user_id=owner_id,
                    owner_key=owner_key,
                    stock_code=event["stock_code"], signal_period=event["signal_period"], signal_type=event["signal_type"],
                    stage=event["stage"], reason=event["reason"], metrics_json=_json(event["metrics"]),
                    data_source=event["data_source"], data_timestamp=event["data_timestamp"], trading_date=event["trading_date"], rule_version=RULE_VERSION,
                )
                try:
                    with session.begin_nested():
                        session.add(record)
                        session.flush()
                    stored += 1
                    new_events.append(event)
                except Exception:
                    try:
                        session.expunge(record)
                    except Exception:
                        pass
            session.commit()
            if stored and getattr(get_config(), "notification_trading_signal_channels", None):
                try:
                    from src.notification import get_notification_service
                    lines = [f"[信号] {item['stock_code']} {item['signal_type']}：{item['reason']}" for item in new_events]
                    dispatch = get_notification_service().send_with_results("\n".join(lines), route_type="trading_signal")
                    for event_record, result in zip(new_events, [dispatch] * len(new_events)):
                        event_id = session.query(TradingSignalEventRecord.id).filter_by(
                            owner_key=owner_key,
                            stock_code=event_record["stock_code"],
                            signal_period=event_record["signal_period"],
                            signal_type=event_record["signal_type"],
                            data_timestamp=event_record["data_timestamp"],
                            rule_version=RULE_VERSION,
                        ).scalar()
                        if event_id is None:
                            continue
                        for attempt in result.channel_results:
                            session.add(TradingSignalNotificationRecord(
                                user_id=owner_id,
                                owner_key=owner_key,
                                event_id=event_id,
                                channel=attempt.channel,
                                success=attempt.success,
                                error_code=attempt.error_code,
                                retryable=attempt.retryable,
                                latency_ms=attempt.latency_ms,
                                diagnostics=attempt.diagnostics,
                            ))
                    session.commit()
                except Exception as exc:
                    logger.warning("Trading signal notification failed: %s", exc)
        finally:
            session.close()
        return stored

    def list_events(self, *, stock_code: Optional[str] = None, signal_period: Optional[str] = None, page: int = 1, page_size: int = 20) -> Dict[str, Any]:
        session = DatabaseManager.get_instance().get_session()
        try:
            statement = session.query(TradingSignalEventRecord)
            if saas_enabled():
                statement = statement.filter(TradingSignalEventRecord.user_id == current_user_id())
            if stock_code and isinstance(stock_code, str):
                statement = statement.filter(TradingSignalEventRecord.stock_code == (_normalise_cn_code(stock_code) or stock_code.upper()))
            if signal_period in {"daily", "intraday"}:
                statement = statement.filter(TradingSignalEventRecord.signal_period == signal_period)
            total = statement.count()
            rows = statement.order_by(TradingSignalEventRecord.data_timestamp.desc(), TradingSignalEventRecord.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
            return {"items": [{"id": row.id, "stock_code": row.stock_code, "signal_period": row.signal_period, "signal_type": row.signal_type, "stage": row.stage, "reason": row.reason, "metrics": json.loads(row.metrics_json or "{}"), "data_source": row.data_source, "data_timestamp": row.data_timestamp.isoformat() if row.data_timestamp else None, "trading_date": row.trading_date.isoformat() if row.trading_date else None, "rule_version": row.rule_version} for row in rows], "total": total, "page": page, "page_size": page_size}
        finally:
            session.close()

    def snapshot(self, *, stock_code: Optional[str] = None, watchlist_stock_code: Optional[str] = None, signal_period: Optional[str] = None, page: int = 1, page_size: int = 20) -> Dict[str, Any]:
        codes, version = self.stock_codes()
        selected_watchlist_code = _normalise_cn_code(watchlist_stock_code) if isinstance(watchlist_stock_code, str) and watchlist_stock_code.strip() else None
        if watchlist_stock_code and selected_watchlist_code not in codes:
            raise ValueError("所选股票不在当前自选股列表中")
        manual_code = _normalise_cn_code(stock_code) if isinstance(stock_code, str) and stock_code.strip() else None
        if stock_code and manual_code is None:
            raise ValueError("仅支持沪深 A 股正股代码，例如 600519 或 SZ000001")
        if manual_code:
            stage, dynamic_events, dynamic_status = self.evaluate_code(
                manual_code,
                include_intraday=signal_period in (None, "intraday"),
            )
            if signal_period in {"daily", "intraday"}:
                dynamic_events = [item for item in dynamic_events if item["signal_period"] == signal_period]
            start = (page - 1) * page_size
            selected = dynamic_events[start:start + page_size]
            event_items = [
                {"id": -(start + index + 1), "stock_code": item["stock_code"], "signal_period": item["signal_period"], "signal_type": item["signal_type"], "stage": item["stage"], "reason": item["reason"], "metrics": item["metrics"], "data_source": item["data_source"], "data_timestamp": item["data_timestamp"].isoformat() if item["data_timestamp"] else None, "trading_date": item["trading_date"].isoformat() if hasattr(item["trading_date"], "isoformat") else item["trading_date"], "rule_version": RULE_VERSION}
                for index, item in enumerate(selected)
            ]
            return {"items": [manual_code], "watchlist": codes, "target_code": manual_code, "target_mode": "manual", "watchlist_version": version, "monitor_limit": MAX_INTRADAY_STOCKS, "enabled": bool(getattr(get_config(), "trading_signals_enabled", False)), "stages": {manual_code: stage or "unknown"}, "status": dynamic_status, "events": {"items": event_items, "total": len(dynamic_events), "page": page, "page_size": page_size}}
        stored_events = self.list_events(
            stock_code=selected_watchlist_code,
            signal_period=signal_period,
            page=page if page > 1 else 1,
            page_size=page_size if page > 1 else 100,
        )
        stage_by_code = {code: "unknown" for code in codes}
        for event in stored_events["items"]:
            if event["signal_period"] == "daily":
                stage_by_code[event["stock_code"]] = event["stage"]
        current_events: List[Dict[str, Any]] = []
        current_phase = infer_market_phase("cn")
        for code_index, code in enumerate(codes):
            try:
                daily, source = self.manager.get_daily_data(code, days=90)
                stage, daily_events = _daily_events(code, daily, source)
                if stage:
                    stage_by_code[code] = stage
                if signal_period in (None, "daily"):
                    current_events.extend(daily_events)
                if (
                    code_index < MAX_INTRADAY_STOCKS
                    and (selected_watchlist_code is None or code == selected_watchlist_code)
                    and current_phase == MarketPhase.INTRADAY
                    and signal_period in (None, "intraday")
                ):
                    completed_daily = _completed_daily(daily, code)
                    effective_date = get_effective_trading_date("cn")
                    prior_rows = completed_daily[completed_daily["date"] < effective_date]
                    previous_close = float(prior_rows.iloc[-1]["close"]) if not prior_rows.empty else None
                    bars, previous_close, intraday_source = _futu_intraday(code, previous_close)
                    if not bars.empty:
                        current_events.extend(
                            _intraday_events(
                                code,
                                bars,
                                intraday_source,
                                previous_close,
                                stage,
                                any(item["signal_type"] == "高位异常波动" for item in daily_events),
                            )
                        )
            except Exception as exc:
                logger.warning("Trading signal stage snapshot failed for %s: %s", code, exc)
        if page == 1:
            stored_keys = {
                (item["stock_code"], item["signal_period"], item["signal_type"], item["data_timestamp"], item["rule_version"])
                for item in stored_events["items"]
            }
            visible_events = list(stored_events["items"])
            for index, item in enumerate(current_events):
                if selected_watchlist_code and item["stock_code"] != selected_watchlist_code:
                    continue
                timestamp = item["data_timestamp"].isoformat() if item["data_timestamp"] else None
                event_key = (item["stock_code"], item["signal_period"], item["signal_type"], timestamp, RULE_VERSION)
                if event_key in stored_keys:
                    continue
                stored_keys.add(event_key)
                visible_events.append({
                    "id": -(index + 1),
                    "stock_code": item["stock_code"],
                    "signal_period": item["signal_period"],
                    "signal_type": item["signal_type"],
                    "stage": item["stage"],
                    "reason": item["reason"],
                    "metrics": item["metrics"],
                    "data_source": item["data_source"],
                    "data_timestamp": timestamp,
                    "trading_date": item["trading_date"].isoformat() if hasattr(item["trading_date"], "isoformat") else item["trading_date"],
                    "rule_version": RULE_VERSION,
                })
            visible_events.sort(key=lambda item: item["data_timestamp"] or item["trading_date"] or "", reverse=True)
            total_events = stored_events["total"] + sum(
                1 for item in visible_events if item["id"] < 0
            )
            start = (page - 1) * page_size
            page_events = visible_events[start:start + page_size]
        else:
            page_events = stored_events["items"]
            total_events = stored_events["total"]
        events = {"items": page_events, "total": total_events, "page": page, "page_size": page_size}
        daily_status = "available" if any(value != "unknown" for value in stage_by_code.values()) else ("unavailable" if codes else "empty")
        index_change_pct: Optional[float] = None
        index_source: Optional[str] = None
        board_status = "empty" if not codes else "unavailable"
        board_message = "暂无自选股" if not codes else "所属板块映射不可用"
        try:
            index_df, index_source = self.manager.get_daily_data("sh000300", days=5)
            index_data = _completed_daily(index_df, "sh000300")
            if len(index_data) >= 2:
                previous_close = float(index_data["close"].iloc[-2])
                current_close = float(index_data["close"].iloc[-1])
                index_change_pct = round((current_close / previous_close - 1) * 100, 4) if previous_close else None
        except Exception as exc:
            logger.warning("Trading signal index snapshot failed: %s", exc)
        if codes:
            try:
                target_code = stock_code if isinstance(stock_code, str) and stock_code.strip() else codes[0]
                boards = self.manager.get_belong_boards(target_code)
                board_status = "available" if boards else "unavailable"
                board_message = "板块映射已提供" if boards else "所属板块映射不可用"
            except Exception as exc:
                logger.warning("Trading signal board snapshot failed: %s", exc)
        try:
            from data_provider.futu_fetcher import FutuFetcher
            if FutuFetcher.has_configured_endpoint():
                intraday_status = "available"
                intraday_message = "Futu OpenD 已配置"
            else:
                import importlib.util
                has_akshare = importlib.util.find_spec("akshare") is not None
                intraday_status = "available" if has_akshare else "unavailable"
                intraday_message = (
                    "AkShare 东财分钟行情备用源已就绪（大单资金流不可用）"
                    if has_akshare else "未配置 Futu OpenD，且 AkShare 不可用"
                )
        except Exception:
            intraday_status, intraday_message = "unavailable", "Futu OpenD 不可用"
        return {"items": codes, "watchlist": codes, "target_code": selected_watchlist_code, "target_mode": "watchlist", "watchlist_version": version, "monitor_limit": MAX_INTRADAY_STOCKS, "enabled": bool(getattr(get_config(), "trading_signals_enabled", False)), "stages": stage_by_code, "status": {"daily": daily_status, "intraday": intraday_status, "intraday_message": intraday_message, "index": "available" if index_change_pct is not None else "unavailable", "index_message": f"沪深 300 {index_change_pct:+.2f}%（{index_source or '未知来源'}）" if index_change_pct is not None else "沪深 300 背景数据不可用", "board": board_status, "board_message": board_message}, "events": events}
