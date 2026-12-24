"""Public IPO calendars. Dates/statuses are source facts, never trade signals."""
from dataclasses import dataclass
from datetime import date, datetime
import re

import requests

from quant_trader.validation import reject_if
from quant_trader.settings import API_CONFIG
from quant_trader.network import http_session
from quant_trader.monitoring.runtime_log import get_logger
from .opend import OpenD, OpenDQueryError


SOURCES = {
    "HK": ("香港", "富途 OpenD", "https://openapi.futunn.com/futu-api-doc/quote/get-ipo-list.html"),
    "CN": ("内地", "东方财富", "https://data.eastmoney.com/xg/"),
    "US": ("美国", "富途 OpenD", "https://openapi.futunn.com/futu-api-doc/quote/get-ipo-list.html"),
}


@dataclass(frozen=True)
class IpoEvent:
    symbol: str
    name: str
    kind: str
    day: date | None


@dataclass(frozen=True)
class IpoResult:
    market: str
    events: tuple[IpoEvent, ...] = ()
    status: str = "ok"


def clean(value):
    if value is None: return ""
    reject_if(not isinstance(value, str), "IPO text schema changed")
    return " ".join(value.split())


def day(value):
    value = clean(value)
    if value in ("", "-", "--", "N/A", "TBD"): return None
    for pattern in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            pass
    raise ValueError("IPO date schema changed")


class PublicIpos:
    def __init__(self, session=None, opend=None, config=API_CONFIG, proxy=None):
        self.session = session or http_session(proxy)
        self.opend = opend or OpenD(config=config)

    def _get(self, url, **kwargs):
        response = self.session.get(url, timeout=(3, 8),
                                    headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/html,*/*"},
                                    **kwargs)
        response.raise_for_status()
        return response

    def read(self, market, start, end):
        events, status, received = set(), "ok", 0
        try:
            reject_if(market not in SOURCES, "Unsupported IPO market")
            iterator = self._cn(start) if market == "CN" else self._opend(market)
            for event in iterator:
                received += 1
                if event.day is None or start <= event.day <= end:
                    events.add(event)
        except (requests.RequestException, OpenDQueryError, OSError, ImportError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            status = "partial" if received else "unavailable"
            get_logger().warning("DAILY_IPO %s %s: %s", market, type(exc).__name__, exc)
        ordered = sorted(events, key=lambda e: (e.day or date.max, e.symbol, e.name, e.kind))
        return IpoResult(market, tuple(ordered), status)

    def _opend(self, market):
        for row in self.opend.ipos(market):
            code, name = clean(row["code"]), clean(row["name"])
            prefix, separator, symbol = code.partition(".")
            reject_if(prefix != market or not separator or not symbol or not name, "OpenD IPO identity mismatch")
            reject_if(market == "HK" and not re.fullmatch(r"\d{5}", symbol), "OpenD HK IPO code invalid")
            listing = day(row["list_time"])
            if market == "US":
                # OpenD documents US dates as estimates, not confirmed listings.
                yield IpoEvent(symbol, name, "预计IPO", listing)
                continue
            cutoff, active = day(row["apply_end_time"]), row["is_subscribe_status"]
            reject_if(type(active) is not bool, "OpenD IPO subscription status invalid")
            if cutoff is not None:
                kind = "富途认购中（截止）" if active else "富途认购截止"
                yield IpoEvent(symbol, name, kind, cutoff)
            if listing is not None:
                yield IpoEvent(symbol, name, "上市日期", listing)
            if cutoff is None and listing is None:
                yield IpoEvent(symbol, name, "日程待确认", None)

    def _cn(self, start):
        params = {
            "reportName": "RPTA_APP_IPOAPPLY",
            "columns": "SECURITY_CODE,SECURITY_NAME,APPLY_DATE,BALLOT_PAY_DATE,LISTING_DATE,TRADE_MARKET",
            "pageSize": 100, "sortColumns": "APPLY_DATE,SECURITY_CODE", "sortTypes": "-1,-1",
            "source": "WEB", "client": "WEB",
            "filter": f"((APPLY_DATE>='{start}')(|BALLOT_PAY_DATE>='{start}')(|LISTING_DATE>='{start}'))",
        }
        for page in range(1, 11):
            data = self._get("https://datacenter-web.eastmoney.com/api/data/v1/get",
                             params={**params, "pageNumber": page}).json()
            if data.get("success") is not True:
                if data.get("code") == 9201 and data.get("message") == "返回数据为空": return
                raise ValueError("CN calendar rejected request")
            result = data["result"]
            rows = result["data"]
            reject_if(not isinstance(rows, list), "CN rows missing")
            for row in rows:
                symbol, name = clean(row["SECURITY_CODE"]), clean(row["SECURITY_NAME"])
                reject_if(not re.fullmatch(r"\d{6}", symbol) or not name, "CN IPO row schema changed")
                found = False
                for field, label in (("APPLY_DATE", "申购"), ("BALLOT_PAY_DATE", "缴款"), ("LISTING_DATE", "上市日期")):
                    if stamp := day(row[field]):
                        found = True
                        yield IpoEvent(symbol, name, label, stamp)
                if not found:
                    yield IpoEvent(symbol, name, "日程待确认", None)
            pages = result["pages"]
            reject_if(type(pages) is not int or pages < 0, "CN pages missing")
            if page >= pages: return
            reject_if(not rows, "CN page unexpectedly empty")
        raise ValueError("CN calendar page limit reached")

    def close(self):
        self.opend.close()
        self.session.close()


class OfflineIpos:
    def read(self, market, start, end): return IpoResult(market, status="offline")

    def close(self):
        pass
