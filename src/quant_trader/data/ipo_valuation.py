"""Read-only IPO prices, FX and industry peers selected by market cap."""
from datetime import datetime
from math import isfinite
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from quant_trader.strategies.ipo_config import positive
from quant_trader.strategies.ipo_peers import nearest_peers, peer_median
from .digest_quotes import PublicQuotes
from .opend import OpenD


def nullable_market_data(value):
    """SDK missing numeric fields are NaN; archive them as JSON null."""
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: nullable_market_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [nullable_market_data(item) for item in value]
    return value


class ValuationData:
    def __init__(self, settings, now, offline=False):
        self.settings, self.now, self.offline = settings, now, offline
        self.opend = OpenD(config=settings.api_config)
        self.quotes = PublicQuotes(config=settings.api_config, opend=self.opend)
        if settings.proxy:
            self.quotes.session.trust_env = False
            self.quotes.session.proxies.update({"http": settings.proxy, "https": settings.proxy})
        self.evidence = {}
        self._peer_cache = {}

    def _peer_query(self, key, method, *args, **kwargs):
        if self.offline:
            raise ValueError("离线回放不获取同行行情")
        if key not in self.evidence:
            try:
                data = nullable_market_data(self.opend.query(method, *args, **kwargs))
            except Exception as exc:
                self.evidence[key] = {"error": type(exc).__name__}
                raise ValueError("富途同行数据获取失败：" + method) from exc
            self.evidence[key] = {"data": data, "collected_at": self.now.isoformat(), "source": "富途 OpenD"}
        record = self.evidence[key]
        if "error" in record:
            raise ValueError("富途同行数据获取失败：" + method)
        return record["data"]

    def peer_cohort(self, code, target_cap, industry=None):
        key = (code, str(target_cap), industry)
        if key in self._peer_cache:
            return self._peer_cache[key]
        owners = self._peer_query("owners:" + code, "get_owner_plate", [code])
        industries = {r["plate_code"]: r["plate_name"] for r in owners
                      if r.get("code") == code and r.get("plate_type") == "INDUSTRY"}
        industry_source = "富途个股行业归属"
        if not industries and industry:
            catalogue = self._peer_query("industry_catalogue:HK", "get_plate_list", "HK", "INDUSTRY")
            industries = {r["code"]: r["plate_name"] for r in catalogue
                          if r.get("plate_name", "").strip() == industry.strip()}
            industry_source = "Cibo 招股行业名称精确匹配富途行业目录"
        if not industries:
            message = "待补行业：富途未提供新股行业板块"
            if industry:
                message += f"，Cibo 行业“{industry}”未能精确匹配富途目录"
            raise ValueError(message)
        if len(industries) != 1:
            raise ValueError("待确认行业：富途返回多个行业板块")
        plate, name = next(iter(industries.items()))
        members = self._peer_query("members:" + plate, "get_plate_stock", plate)
        codes = sorted({r["code"] for r in members if r.get("stock_type") == "STOCK"
                        and r.get("code", "").startswith("HK.")})
        rows, excluded = [], []
        for start in range(0, len(codes), 400):
            batch = codes[start:start + 400]
            snapshots = self._peer_query(f"snapshots:{plate}:{start}", "get_market_snapshot", batch)
            if {r.get("code") for r in snapshots} != set(batch):
                raise ValueError("同行行情缺失，无法完整按市值排序")
            for row in snapshots:
                try:
                    if not row.get("equity_valid") or row.get("suspension"):
                        raise ValueError("停牌或非有效股票行情")
                    at = datetime.strptime(row["update_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Hong_Kong"))
                    self.check_time(at)
                    if row.get("listing_date", "9999") > self.now.strftime("%Y-%m-%d"):
                        raise ValueError("同行尚未上市")
                    cap = positive(row.get("total_market_val"), "同行市值")
                except (ValueError, KeyError, TypeError) as exc:
                    excluded.append({"code": row.get("code"), "reason": str(exc)})
                    continue
                rows.append({"symbol": row["code"], "name": row["name"], "market_cap": cap,
                             "quote_at": at.isoformat(), "pe": row.get("pe_ttm_ratio")})
        settings = self.settings.valuation
        selected = nearest_peers(rows, target_cap, exclude=code, count=settings.get("peer_count", 10),
                                 cap_ratio=settings.get("cap_ratio", 2))
        result = {"industry_code": plate, "industry_name": name, "industry_source": industry_source,
                  "cibo_industry": industry, "target_market_cap": target_cap,
                  "selected": selected, "excluded": excluded, "universe_count": len(codes),
                  "peer_count": settings.get("peer_count", 10), "cap_ratio": settings.get("cap_ratio", 2)}
        self._peer_cache[key] = result
        self.evidence["peer_cohort:" + code] = result
        return result

    def peer_multiple(self, code, target_cap, method, industry=None):
        cohort = self.peer_cohort(code, target_cap, industry)
        minimum = self.settings.valuation.get("min_peers", 3)
        if method == "pe":
            values = {r["symbol"]: r.get("pe") for r in cohort["selected"]}
        else:
            plate = cohort["industry_code"]
            values, seen, cursor = {}, set(), None
            while True:
                page = self._peer_query(f"ps:{plate}:{cursor}", "get_valuation_plate_stock_list", plate,
                                       valuation_type=3, num=50, next_key=cursor)
                for row in page.get("stock_list", []):
                    values[row["symbol"]] = row.get("valuation_val")
                cursor = page.get("next_key")
                if cursor == "-1":
                    break
                if not cursor or cursor in seen:
                    raise ValueError("同行 PS 分页不完整")
                seen.add(cursor)
        value, used = peer_median(cohort["selected"], values, minimum=minimum)
        return value, {**cohort, "used": used, "valid_count": len(used), "multiple_basis": "TTM",
                       "multiple_source": "同行同规模中位数"}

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
