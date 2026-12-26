"""A-share disclosures and news without web-search credentials."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from data_provider import akshare_stock_news as ak_news
from src.agent.tools import search_tools
from src.search_service import SearchService


def _response(payload, *, callback=None, status=200, headers=None):
    response = Mock(status_code=status, headers=headers or {})
    response.json.return_value = payload
    if callback:
        response.text = f"{callback}({json.dumps(payload)})"
    if status >= 400:
        response.raise_for_status.side_effect = ak_news.requests.HTTPError(response=response)
    return response


def test_free_stock_intel_uses_real_akshare_parsing_and_shared_cache(monkeypatch):
    # Execute both AkShare wrappers, replacing only HTTP and the clock.
    elapsed = [0.0]
    monkeypatch.setattr(ak_news, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(ak_news, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    monkeypatch.setattr(ak_news, "_CNINFO", ak_news._Upstream())
    monkeypatch.setattr(ak_news, "_EASTMONEY", ak_news._Upstream())
    ak_news._cninfo_codes.cache_clear()
    calls = []
    today = datetime.now()
    timestamp = int(today.replace(tzinfo=timezone.utc, hour=6, minute=0, second=0).timestamp() * 1000)
    filings = [
        {
            "secCode": "600519", "secName": "贵州茅台", "announcementTitle": title,
            "announcementTime": timestamp, "announcementId": str(index), "orgId": "mockissuer",
        }
        for index, title in enumerate(("股东<em>减持</em>计划公告", "年度业绩预告", "公司收到监管函的公告"), 1)
    ]

    def request(method, url, **kwargs):
        calls.append((method, url, elapsed[0]))
        assert 0 < kwargs["timeout"] <= 5
        if url.endswith("szse_stock.json"):
            return _response({"stockList": [{"code": "600519", "orgId": "mockissuer"}]})
        if url.endswith("/query"):
            params = kwargs.get("data") or kwargs["params"]
            assert params["stock"] == "600519,mockissuer"
            return _response({"totalAnnouncement": 3, "announcements": filings})
        params = kwargs["params"]
        assert json.loads(params["param"])["keyword"] == "600519"
        return _response({"result": {"cmsArticleWebOld": [{
            "date": today.isoformat(), "title": "贵州茅台（600519）发布公告", "code": "123",
            "mediaName": "媒体", "content": "贵州茅台\u3000发布公告",
        }]}}, callback=params["cb"])

    monkeypatch.setattr(ak_news.requests, "request", request)
    service = SearchService()
    assert not service.is_available
    assert service.can_search_stock("600519.SH", "贵州茅台")
    assert not service.can_search_stock("sh000001", "上证指数")
    assert not service.can_search_stock("510300", "沪深300ETF")
    assert not service.can_search_stock("AAPL", "Apple")
    intel = service.search_comprehensive_intel("600519", "贵州茅台")
    report = service.format_intel_report(intel, "贵州茅台")
    assert [item.title for item in intel["risk_check"].results] == ["股东减持计划公告", "公司收到监管函的公告"]
    assert intel["earnings"].results[0].title == "年度业绩预告"
    assert intel["latest_news"].results[0].snippet == "贵州茅台发布公告"
    assert "announcementId=2" in report
    assert "监管事项限公司已披露的公告" in report

    db = SimpleNamespace(save_news_intel=Mock())
    monkeypatch.setattr(search_tools, "_get_search_service", lambda: service)
    monkeypatch.setattr(search_tools, "_get_db", lambda: db)
    agent_result = search_tools._handle_search_stock_news("600519", "贵州茅台")
    assert agent_result["success"]
    assert {item["source"] for item in agent_result["results"]} == {"CNInfo", "媒体"}
    assert all(item["url"] for item in agent_result["results"])
    assert db.save_news_intel.call_count == 1
    cninfo_times = [time for _, url, time in calls if "cninfo.com.cn" in url]
    assert cninfo_times == [0, 2.5, 5]
    assert len(calls) == 4


def test_http_429_cools_only_affected_source_and_preserves_partial_failure(monkeypatch):
    monkeypatch.setattr(ak_news, "_CNINFO", ak_news._Upstream())
    monkeypatch.setattr(ak_news, "_EASTMONEY", ak_news._Upstream())
    ak_news._cninfo_codes.cache_clear()
    calls = []

    def request(method, url, **kwargs):
        calls.append(url)
        if "cninfo.com.cn" in url:
            return _response(None, status=429, headers={"Retry-After": "120"})
        return _response({"result": {"cmsArticleWebOld": []}}, callback=kwargs["params"]["cb"])

    monkeypatch.setattr(ak_news.requests, "request", request)
    service = SearchService()
    response = service.search_comprehensive_intel("600519", "贵州茅台")
    assert not response["announcements"].success
    assert response["announcements"].error_message == "HTTP 429"
    assert response["latest_news"].success and response["latest_news"].results == []
    combined = service.search_stock_news("600519", "贵州茅台")
    assert not combined.success
    assert combined.results == []
    assert len(calls) == 2
