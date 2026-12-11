"""Public IPO calendars. Dates/statuses are source facts, never trade signals."""
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
import re

import requests

from quant_trader.monitoring.runtime_log import get_logger


SOURCES = {
    "HK": ("香港", "东方财富", "https://hk.eastmoney.com/ipolist.html"),
    "CN": ("内地", "东方财富", "https://data.eastmoney.com/xg/"),
    "US": ("美国", "Nasdaq", "https://www.nasdaq.com/market-activity/ipos"),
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
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("IPO text schema changed")
    return " ".join(value.split())


def day(value):
    value = clean(value)
    if value in ("", "-", "--", "N/A", "TBD"):
        return None
    for pattern in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            pass
    raise ValueError("IPO date schema changed")


class _Tables(HTMLParser):
    """Read the server-rendered HK table without a browser or an HTML dependency."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.table = None
        self.row = None
        self.cell = None
        self.link = None
        self.link_text = []
        self.next_page = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag == "a":
            self.link = dict(attrs).get("href", "")
            self.link_text = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        if self.link is not None:
            self.link_text.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(clean("".join(self.cell)))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None
        elif tag == "a" and self.link is not None:
            if clean("".join(self.link_text)) == "下一页":
                match = re.fullmatch(r"ipolist_(\d+)\.html(?:\?.*)?", self.link)
                if not match:
                    raise ValueError("Unexpected HK pagination link")
                self.next_page = int(match[1])
            self.link = None


def parse_hk(text):
    parser = _Tables()
    parser.feed(text)
    required = ("股票代码", "股票名称", "招股日期", "上市日期")
    table = next((t for t in parser.tables if t and all(k in t[0] for k in required)), None)
    if table is None:
        raise ValueError("HK IPO table missing")
    columns = [table[0].index(k) for k in required]
    rows = []
    for cells in table[1:]:
        if len(cells) == 1 and cells[0] in ("暂无数据", "没有相关数据"):
            continue
        symbol, name, offer, listing = [cells[i] for i in columns]
        if not re.fullmatch(r"\d{5}", symbol) or not name:
            raise ValueError("HK IPO row schema changed")
        rows.append((symbol, name, day(offer), day(listing)))
    return rows, parser.next_page


def months(start, end):
    current = start.replace(day=1)
    while current <= end:
        yield current.strftime("%Y-%m")
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)


class PublicIpos:
    def __init__(self, session=None):
        self.session = session or requests.Session()

    def _get(self, url, **kwargs):
        response = self.session.get(url, timeout=(3, 8),
                                    headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/html,*/*"},
                                    **kwargs)
        response.raise_for_status()
        return response

    def read(self, market, start, end):
        events = set()
        status = "ok"
        received = 0
        try:
            iterator = {"HK": self._hk, "CN": self._cn, "US": self._us}[market](start, end)
            for event in iterator:
                received += 1
                if event.day is None or start <= event.day <= end:
                    events.add(event)
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            status = "partial" if received else "unavailable"
            get_logger().warning("DAILY_IPO %s %s", market, type(exc).__name__)
        ordered = sorted(events, key=lambda e: (e.day or date.max, e.symbol, e.name, e.kind))
        return IpoResult(market, tuple(ordered), status)

    def _hk(self, start, end):
        page = 1
        for _ in range(10):
            url = SOURCES["HK"][2] if page == 1 else f"https://hk.eastmoney.com/ipolist_{page}.html"
            response = self._get(url)
            response.encoding = "utf-8"
            rows, next_page = parse_hk(response.text)
            for symbol, name, offer, listing in rows:
                if offer is not None:
                    yield IpoEvent(symbol, name, "招股日期", offer)
                if listing is not None:
                    yield IpoEvent(symbol, name, "上市日期", listing)
                if offer is None and listing is None:
                    yield IpoEvent(symbol, name, "日程待确认", None)
            if next_page is None:
                return
            # This source paginates by listing date descending. Stop only after
            # verifying that order and reaching dates before the requested window.
            dates = [r[3] for r in rows]
            if dates and all(d is not None for d in dates) and dates == sorted(dates, reverse=True) and dates[-1] < start:
                return
            if next_page <= page:
                raise ValueError("HK pagination did not advance")
            page = next_page
        raise ValueError("HK calendar page limit reached")

    def _cn(self, start, end):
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
                if data.get("code") == 9201 and data.get("message") == "返回数据为空":
                    return
                raise ValueError("CN calendar rejected request")
            result = data["result"]
            rows = result["data"]
            if not isinstance(rows, list):
                raise ValueError("CN rows missing")
            for row in rows:
                symbol, name = clean(row["SECURITY_CODE"]), clean(row["SECURITY_NAME"])
                if not re.fullmatch(r"\d{6}", symbol) or not name:
                    raise ValueError("CN IPO row schema changed")
                found = False
                for field, label in (("APPLY_DATE", "申购"), ("BALLOT_PAY_DATE", "缴款"), ("LISTING_DATE", "上市日期")):
                    stamp = day(row[field])
                    if stamp is not None:
                        found = True
                        yield IpoEvent(symbol, name, label, stamp)
                if not found:
                    yield IpoEvent(symbol, name, "日程待确认", None)
            pages = result["pages"]
            if type(pages) is not int or pages < 0:
                raise ValueError("CN pages missing")
            if page >= pages:
                return
            if not rows:
                raise ValueError("CN page unexpectedly empty")
        raise ValueError("CN calendar page limit reached")

    def _us(self, start, end):
        for month in months(start, end):
            payload = self._get("https://api.nasdaq.com/api/ipo/calendar", params={"date": month}).json()
            if payload["status"]["rCode"] != 200:
                raise ValueError("US calendar rejected request")
            data = payload["data"]
            if f"{data['year']:04d}-{data['month']:02d}" != month:
                raise ValueError("US calendar month mismatch")
            for section, date_field, label in (("upcoming", "expectedPriceDate", "预计IPO"),
                                               ("priced", "pricedDate", "定价"),
                                               ("filed", "filedDate", "申报"),
                                               ("withdrawn", "withdrawDate", "撤回")):
                table = data[section]
                if section == "upcoming":
                    table = table["upcomingTable"]
                rows = table["rows"]
                if rows is None:
                    continue  # Nasdaq explicitly uses null rows for empty sections.
                if not isinstance(rows, list):
                    raise ValueError("US rows missing")
                for row in rows:
                    name = clean(row["companyName"])
                    symbol = clean(row.get("proposedTickerSymbol"))
                    if not name:
                        raise ValueError("US company missing")
                    yield IpoEvent(symbol, name, label, day(row[date_field]))

    def close(self):
        self.session.close()


class OfflineIpos:
    def read(self, market, start, end):
        return IpoResult(market, status="offline")

    def close(self):
        pass
