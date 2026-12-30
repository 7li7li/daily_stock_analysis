"""Deterministic tests for trading signal rules."""
from datetime import datetime

import pandas as pd

from src.services import trading_signal_service
from src.services.trading_signal_service import _akshare_intraday, _daily_events, _intraday_events, _normalise_cn_code


def _daily(closes, volumes=None):
    volumes = volumes or [1000] * len(closes)
    return pd.DataFrame({
        "date": pd.date_range("2025-01-01", periods=len(closes)),
        "open": closes,
        "high": [value * 1.01 for value in closes],
        "low": [value * 0.99 for value in closes],
        "close": closes,
        "volume": volumes,
    })


def test_normalise_cn_code_filters_non_a_share_symbols():
    assert _normalise_cn_code("600519") == "SH600519"
    assert _normalise_cn_code("sz000001") == "SZ000001"
    assert _normalise_cn_code("AAPL") is None


def test_daily_stage_and_signal_are_deterministic():
    closes = [10 + index * 0.1 for index in range(40)]
    stage, events = _daily_events("SH600519", _daily(closes), "fixture")
    assert stage == "rising"
    assert any(item["signal_type"] == "加仓观察" for item in events)


def test_daily_abnormal_move_signal_uses_board_threshold():
    closes = [10.0] * 39 + [12.3]

    _, main_board_events = _daily_events("SH600519", _daily(closes), "fixture")
    _, growth_board_events = _daily_events("SZ300750", _daily(closes), "fixture")

    main_board = next(item for item in main_board_events if item["signal_type"] == "异动预警（3日）")
    assert main_board["metrics"]["abnormal_prewarning_threshold_pct"] == 16.0
    assert main_board["metrics"]["abnormal_move_reference_threshold_pct"] == 20.0
    assert "首次达到提前预警线" in main_board["reason"]
    assert not any(item["signal_type"] == "异动预警（3日）" for item in growth_board_events)


def test_daily_abnormal_move_signals_cover_ten_and_thirty_sessions():
    ten_day_closes = [10.0] * 39 + [20.0]
    thirty_day_closes = [10.0] * 39 + [30.0]

    _, ten_day_events = _daily_events("SH600519", _daily(ten_day_closes), "fixture")
    _, thirty_day_events = _daily_events("SH600519", _daily(thirty_day_closes), "fixture")

    ten_day = next(item for item in ten_day_events if item["signal_type"] == "异动预警（10日）")
    thirty_day = next(item for item in thirty_day_events if item["signal_type"] == "异动预警（30日）")
    assert ten_day["metrics"]["abnormal_return_pct"] == 100.0
    assert ten_day["metrics"]["abnormal_prewarning_threshold_pct"] == 80.0
    assert ten_day["metrics"]["abnormal_move_reference_threshold_pct"] == 100.0
    assert thirty_day["metrics"]["abnormal_return_pct"] == 200.0
    assert thirty_day["metrics"]["abnormal_prewarning_threshold_pct"] == 160.0
    assert thirty_day["metrics"]["abnormal_move_reference_threshold_pct"] == 200.0


def test_daily_abnormal_prewarning_only_records_on_first_threshold_crossing():
    crossing_closes = [10.0] * 38 + [17.5, 18.5]
    continuing_closes = [10.0] * 38 + [18.5, 19.0]

    _, crossing_events = _daily_events("SH600519", _daily(crossing_closes), "fixture")
    _, continuing_events = _daily_events("SH600519", _daily(continuing_closes), "fixture")

    assert any(item["signal_type"] == "异动预警（10日）" for item in crossing_events)
    assert not any(item["signal_type"] == "异动预警（10日）" for item in continuing_events)


def test_daily_abnormal_drop_warning_covers_three_ten_and_thirty_sessions():
    three_day_closes = [10.0] * 38 + [8.5, 8.3]
    ten_day_closes = [10.0] * 30 + [6.1] * 9 + [5.8]
    thirty_day_closes = [10.0] * 10 + [8.0] * 29 + [4.1]

    _, three_day_events = _daily_events("SH600519", _daily(three_day_closes), "fixture")
    _, ten_day_events = _daily_events("SH600519", _daily(ten_day_closes), "fixture")
    _, thirty_day_events = _daily_events("SH600519", _daily(thirty_day_closes), "fixture")

    three_day = next(item for item in three_day_events if item["signal_type"] == "异动下跌预警（3日）")
    ten_day = next(item for item in ten_day_events if item["signal_type"] == "异动下跌预警（10日）")
    thirty_day = next(item for item in thirty_day_events if item["signal_type"] == "异动下跌预警（30日）")
    assert three_day["metrics"]["abnormal_prewarning_threshold_pct"] == -16.0
    assert ten_day["metrics"]["abnormal_prewarning_threshold_pct"] == -40.0
    assert thirty_day["metrics"]["abnormal_prewarning_threshold_pct"] == -56.0


def test_intraday_direction_priority_prefers_sell_observation():
    timestamps = pd.date_range("2025-01-02 09:30", periods=6, freq="min")
    bars = pd.DataFrame({
        "timestamp": timestamps,
        "open": [10, 10, 10, 10, 10, 10],
        "high": [10.1] * 6,
        "low": [9.9] * 6,
        "close": [10, 10, 10, 10, 10, 9.7],
        "volume": [100] * 5 + [200],
        "amount": [1000] * 5 + [1940],
    })
    events = _intraday_events("SH600519", bars, "fixture")
    assert events[0]["signal_type"] == "卖出观察"


def test_akshare_intraday_normalizes_completed_minutes_and_marks_missing_flow(monkeypatch):
    raw = pd.DataFrame({
        "时间": ["2025-01-02 09:30:00", "2025-01-02 09:31:00", "2025-01-02 09:32:00"],
        "开盘": [10.0, 10.1, 10.2],
        "收盘": [10.1, 10.2, 10.3],
        "最高": [10.2, 10.3, 10.4],
        "最低": [10.0, 10.0, 10.1],
        "成交量": [100, 120, 140],
        "成交额": [1010, 1220, 1440],
    })
    captured = {}
    monkeypatch.setattr(trading_signal_service, "get_market_now", lambda _market: datetime(2025, 1, 2, 9, 32, 20))

    def fake_akshare_call(func, **kwargs):
        captured.update(kwargs)
        return raw

    monkeypatch.setattr("data_provider.akshare_fetcher._akshare_call_with_timeout", fake_akshare_call)
    monkeypatch.setitem(__import__("sys").modules, "akshare", type("Akshare", (), {"stock_zh_a_hist_min_em": object()})())

    bars, previous_close, source = _akshare_intraday("SH600519", 100.0)

    assert captured["symbol"] == "600519"
    assert len(bars) == 2
    assert bars.iloc[-1]["timestamp"] == pd.Timestamp("2025-01-02 09:31:00")
    assert bars.iloc[-1]["amount"] == 1220
    assert bars.iloc[-1]["volume"] == 12000
    assert bars["capital_flow"].isna().all()
    assert previous_close == 100.0
    assert "大单资金流不可用" in source


def test_unconfigured_futu_uses_akshare_intraday_fallback(monkeypatch):
    monkeypatch.setattr(trading_signal_service, "infer_market_phase", lambda _market: trading_signal_service.MarketPhase.INTRADAY)
    monkeypatch.setattr(trading_signal_service, "_akshare_intraday", lambda code, previous_close: (pd.DataFrame({"close": [10]}), previous_close, "AkShare"))
    from data_provider.futu_fetcher import FutuFetcher
    monkeypatch.setattr(FutuFetcher, "has_configured_endpoint", staticmethod(lambda: False))

    bars, previous_close, source = trading_signal_service._futu_intraday("SH600519", 9.8)

    assert not bars.empty
    assert previous_close == 9.8
    assert source == "AkShare"


def test_watchlist_snapshot_includes_current_daily_events_without_persisted_history(monkeypatch):
    class Manager:
        def get_daily_data(self, code, days=90):
            if code == "sh000300":
                return _daily([10 + index * 0.1 for index in range(40)]), "fixture-index"
            return _daily([10 + index * 0.1 for index in range(40)]), "fixture-daily"

        def get_belong_boards(self, _code):
            return [{"name": "fixture-board"}]

    service = trading_signal_service.TradingSignalService(Manager())
    monkeypatch.setattr(service, "stock_codes", staticmethod(lambda: (["SH600519"], "version")))
    monkeypatch.setattr(service, "list_events", lambda **_kwargs: {"items": [], "total": 0, "page": 1, "page_size": 100})
    monkeypatch.setattr(trading_signal_service, "infer_market_phase", lambda _market: trading_signal_service.MarketPhase.POSTMARKET)

    result = service.snapshot()

    assert result["stages"]["SH600519"] == "rising"
    assert result["events"]["total"] > 0
    assert any(event["signal_type"] == "加仓观察" for event in result["events"]["items"])


def test_watchlist_stock_filter_keeps_watchlist_mode_and_returns_only_selected_events(monkeypatch):
    class Manager:
        def get_daily_data(self, code, days=90):
            if code == "sh000300":
                return _daily([10 + index * 0.1 for index in range(40)]), "fixture-index"
            return _daily([10 + index * 0.1 for index in range(40)]), "fixture-daily"

        def get_belong_boards(self, _code):
            return []

    service = trading_signal_service.TradingSignalService(Manager())
    monkeypatch.setattr(service, "stock_codes", staticmethod(lambda: (["SH600519", "SZ000001"], "version")))
    monkeypatch.setattr(service, "list_events", lambda **kwargs: {"items": [], "total": 0, "page": kwargs["page"], "page_size": kwargs["page_size"]})
    monkeypatch.setattr(trading_signal_service, "infer_market_phase", lambda _market: trading_signal_service.MarketPhase.POSTMARKET)

    result = service.snapshot(watchlist_stock_code="000001")

    assert result["target_mode"] == "watchlist"
    assert result["target_code"] == "SZ000001"
    assert result["items"] == ["SH600519", "SZ000001"]
    assert result["events"]["items"]
    assert {event["stock_code"] for event in result["events"]["items"]} == {"SZ000001"}
