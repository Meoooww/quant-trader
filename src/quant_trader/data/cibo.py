"""Read-only Cibo IPO data. Preserve source responses for reproducible estimates."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
import time

import requests


BASE_URL = "https://cibo.hk"


class CiboError(RuntimeError):
    pass


def source_date(value):
    if value in (None, "", 0, "0", "--"):
        return None
    text = str(value)
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    raise ValueError("Cibo 日期格式无效")


@dataclass(frozen=True)
class IpoCandidate:
    market: str
    code: str
    name: str
    listing_date: date | None = None


class Cibo:
    def __init__(self, session=None, proxy="", interval=2.1, sleep=time.sleep, clock=time.monotonic):
        self.session = session or requests.Session()
        if proxy:
            # Explicit proxy also works in LaunchAgents without shell environment.
            self.session.trust_env = False
            self.session.proxies.update({"http": proxy, "https": proxy})
        self.interval, self.sleep, self.clock = interval, sleep, clock
        self.last_request = None
        self.responses = {}

    def get(self, path):
        for attempt in range(3):
            if self.last_request is not None:
                self.sleep(max(0, self.interval - (self.clock() - self.last_request)))
            self.last_request = self.clock()
            try:
                response = self.session.get(BASE_URL + path, timeout=(5, 25),
                                            headers={"Accept": "application/json", "User-Agent": "quant-trader-ipo/1"})
                if response.status_code == 429 or response.status_code >= 500:
                    delay = response.headers.get("Retry-After", "")
                    delay = int(delay) if delay.isdigit() else 3 * (attempt + 1)
                    if attempt < 2 and delay <= 30:
                        self.sleep(delay)
                        continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or payload.get("ok") is not True:
                    raise CiboError("Cibo 返回失败或结构已变化")
                self.responses[path] = payload
                return payload
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt < 2:
                    self.sleep(3 * (attempt + 1))
                    continue
                raise CiboError(f"Cibo 连接失败：{type(exc).__name__}") from None
            except (requests.RequestException, ValueError) as exc:
                raise CiboError(f"Cibo 请求失败：{type(exc).__name__}") from None
        raise CiboError("Cibo 请求重试耗尽")

    def candidates(self, today, days_ahead=31, codes=()):
        rows = self.get("/api/stocks").get("stocks")
        if not isinstance(rows, list):
            raise CiboError("Cibo 新股列表缺失")
        result = {}
        for row in rows:
            code = row.get("code", "")
            if not re.fullmatch(r"\d{5}", code):
                continue
            listing = source_date(row.get("listing_date"))
            if codes:
                include = code in codes
            else:
                include = (row.get("listing_status") == "prelisting" and listing is not None
                           and today <= listing <= today + timedelta(days=days_ahead))
            if include:
                result[code] = IpoCandidate("HK", code, row.get("name_zh") or row.get("name") or code, listing)
        if codes:
            missing = set(codes) - set(result)
            if missing:
                raise CiboError("Cibo 找不到指定代码：" + ", ".join(sorted(missing)))
            return [result[code] for code in codes]
        return sorted(result.values(), key=lambda item: (item.listing_date or date.max, item.code))

    def prospectus(self, code):
        payload = self.get(f"/api/stocks/{code}/prospectus")
        if payload.get("stock_code") != code:
            raise CiboError("Cibo 招股资料代码不匹配")
        return payload

    def predict(self, code):
        payload = self.get(f"/api/stocks/{code}/predict")
        if payload.get("data", {}).get("stock_code") != code:
            raise CiboError("Cibo 预测代码不匹配")
        return payload

    def close(self):
        self.session.close()
