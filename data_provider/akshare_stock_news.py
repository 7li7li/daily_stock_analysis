"""Bounded access to the AkShare wrappers for A-share news and announcements."""

from functools import lru_cache
from threading import Lock
from time import monotonic, sleep
from types import FunctionType, SimpleNamespace

import pandas as pd
import requests

from src.core.stock_execution_context import get_current_stock_cancellation, raise_if_stock_cancelled
from src.llm.native_pool import parse_retry_after


LOOKBACK_DAYS = 45
FETCH_BUDGET_SECONDS = 30


class _Upstream:
    """Serialize actual HTTP requests from the wrapper, including pagination."""

    def __init__(self):
        self._lock = Lock()
        self._next_request = 0.0
        self._cooldown_until = 0.0

    def for_fetch(self, deadline):
        def request(method, url, **kwargs):
            while True:
                raise_if_stock_cancelled()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("AkShare news request deadline exceeded")
                if self._lock.acquire(timeout=min(remaining, 0.2)):
                    break
            try:
                delay = self._next_request - monotonic()
                if self._cooldown_until > monotonic():
                    raise requests.HTTPError("AkShare news upstream is cooling down after HTTP 429")
                while delay > 0:
                    raise_if_stock_cancelled()
                    if self._next_request >= deadline:
                        raise TimeoutError("AkShare news request deadline exceeded")
                    sleep(min(delay, 0.2))
                    delay = self._next_request - monotonic()
                raise_if_stock_cancelled()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("AkShare news request deadline exceeded")
                self._next_request = monotonic() + 2.5
                response = requests.request(method, url, timeout=min(5, remaining), **kwargs)
                if response.status_code == 429:
                    delay = parse_retry_after(response.headers.get("Retry-After"), max_seconds=float("inf"))
                    self._cooldown_until = monotonic() + (delay or 30)
                response.raise_for_status()
                return response
            finally:
                self._lock.release()

        return SimpleNamespace(
            get=lambda url, **kwargs: request("GET", url, **kwargs),
            post=lambda url, **kwargs: request("POST", url, **kwargs),
        )


_EASTMONEY = _Upstream()
_CNINFO = _Upstream()


def _deadline():
    token = get_current_stock_cancellation()
    remaining = token.remaining_seconds() if token else None
    return monotonic() + min(FETCH_BUDGET_SECONDS, remaining if remaining is not None else FETCH_BUDGET_SECONDS)


def _bind(function, **overrides):
    # AkShare has no session/timeout argument for these functions. Bind only
    # this invocation to our HTTP client. Other AkShare users keep their own globals.
    bound = FunctionType(function.__code__, {**function.__globals__, **overrides},
                         argdefs=function.__defaults__, closure=function.__closure__)
    bound.__kwdefaults__ = function.__kwdefaults__
    return bound


def _news_frame(rows):
    # AkShare uses a Python regex escape (\u3000) which Arrow's regex engine
    # rejects. Scope Python-backed columns to this one frame.
    if rows == []:
        return pd.DataFrame(columns=["date", "mediaName", "code", "title", "content"], dtype=object)
    return pd.DataFrame(rows, dtype=object)


def fetch_stock_news(code):
    import akshare as ak

    fetch = _bind(ak.stock_news_em, requests=_EASTMONEY.for_fetch(_deadline()),
                  pd=SimpleNamespace(DataFrame=_news_frame))
    return fetch(symbol=code)


@lru_cache(maxsize=1)
def _cninfo_codes(market, lookup):
    # Cache the successful map for this upstream function without sharing
    # AkShare's process-wide requests module or caching transient failures.
    return _bind(lookup.__wrapped__, requests=_CNINFO.for_fetch(_deadline()))(market)


def fetch_stock_announcements(code, start, end):
    import akshare as ak

    wrapper = ak.stock_zh_a_disclosure_report_cninfo
    lookup = wrapper.__globals__["__get_stock_json"]
    fetch = _bind(wrapper, requests=_CNINFO.for_fetch(_deadline()),
                  __get_stock_json=lambda market: _cninfo_codes(market, lookup))
    return fetch(symbol=code, market="沪深京", start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
