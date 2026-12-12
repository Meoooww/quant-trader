"""Read-only prices/FX for explicitly selected IPO comparables."""
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from quant_trader.strategies.ipo_config import positive
from .digest_quotes import PublicQuotes
from .opend import OpenD


class ValuationData:
    def __init__(self, settings, now, offline=False):
        self.settings, self.now, self.offline = settings, now, offline
        self.opend = OpenD(config=settings.api_config)
        self.quotes = PublicQuotes(config=settings.api_config, opend=self.opend)
        if settings.proxy:
            self.quotes.session.trust_env = False
            self.quotes.session.proxies.update({"http": settings.proxy, "https": settings.proxy})
        self.evidence = {}

    def check_time(self, at):
        age = (self.now - at).total_seconds()
        if not -60 <= age <= float(self.settings.quote_max_age_hours) * 3600:
            raise ValueError("估值行情或汇率已过期")

    def snapshot(self, code):
        if self.offline:
            raise ValueError("离线回放不获取同行行情")
        key = "opend:" + code
        if key not in self.evidence:
            rows = self.opend.snapshot(code)
            if len(rows) != 1 or rows[0].get("code") != code:
                raise ValueError("同行行情代码不匹配")
            row = rows[0]
            at = datetime.strptime(row["update_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            self.check_time(at)
            self.evidence[key] = {"code": code, "price": str(row["last_price"]),
                                  "pe": str(row.get("pe_ratio")), "at": at.isoformat(), "source": "富途 OpenD"}
        return self.evidence[key]

    def price(self, code):
        return positive(self.snapshot(code)["price"], "同行股价")

    def pe(self, code):
        return positive(self.snapshot(code)["pe"], "同行静态 PE")

    def fx(self, currency, rule):
        if currency == "HKD":
            return positive(1)
        if currency == "CNY" and "hkd_per_cny" in rule:
            at = datetime.fromisoformat(rule["fx_as_of"])
            if at.tzinfo is None:
                raise ValueError("fx_as_of 必须包含时区")
            self.check_time(at)
            rate = positive(rule["hkd_per_cny"])
            self.evidence["manual:CNYHKD"] = {"rate": str(rate), "at": at.isoformat(), "source": "用户配置"}
            return rate
        if self.offline:
            raise ValueError("离线回放需配置 hkd_per_cny 及 fx_as_of")
        if currency not in {"CNY", "USD"}:
            raise ValueError("财报币种尚不支持换算")
        key = currency + "HKD=X"
        if key not in self.evidence:
            quote = self.quotes.read(SimpleNamespace(provider="yahoo", symbol=key, category="fx", currency="HKD"), self.now)
            if quote is None:
                raise ValueError("汇率获取失败")
            self.check_time(quote.at)
            self.evidence[key] = {"rate": str(quote.price), "at": quote.at.isoformat(), "source": quote.source}
        return positive(self.evidence[key]["rate"])

    def close(self):
        self.quotes.close()
