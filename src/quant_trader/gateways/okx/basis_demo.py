"""Narrow REST adapter for cash BTC and isolated, linear dated BTC futures."""
import math
import os
import random
import re
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_CEILING

import requests
from vnpy.event import Event
from vnpy_okx.okx_gateway import DEMO_REST_HOST, RestApi
from vnpy_rest import Request

from quant_trader.strategies.btc_basis import DAY, dec, number, positive
from quant_trader.notifications.config import ROOT
from quant_trader.monitoring.runtime_log import get_logger

SPOT_IDS = ("BTC-USDC", "BTC-USD")
DATE_CONTRACT = re.compile(r"BTC-USD_UM-\d{6}\Z")
EVENT_BASIS = "quantTraderBasisRecorded"
REQUEST_TIMEOUT = 8


def now_ms():
    return time.time_ns() // 1_000_000


class DemoError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(f"OKX {code} {message}")
        self.code = code


class DemoGateway:
    gateway_name = "OKX_DEMO"

    def __init__(self, engine):
        self.engine = engine
        self.spot_mode = "cash"
        self.signer = RestApi(self)
        self.signer.simulated = True
        self.signer.key = os.getenv("OKX_DEMO_KEY", "")
        self.signer.secret = os.getenv("OKX_DEMO_SECRET", "").encode()
        self.signer.passphrase = os.getenv("OKX_DEMO_PASSPHRASE", "")
        path = ROOT / "configs/local/okx-demo.toml"
        keys = {}
        if path.exists():
            with path.open("rb") as source:
                keys = tomllib.load(source)
        retries = keys.get("network", {}).get("account_config_retries", 3)
        if type(retries) is not int or not 0 <= retries <= 3:
            raise ValueError("[network] account_config_retries 需为 0 至 3 的整数")
        self.account_config_retries = retries
        if not any((self.signer.key,self.signer.secret,self.signer.passphrase)):
            self.signer.key = keys.get("key", "")
            self.signer.secret = keys.get("secret", "").encode()
            self.signer.passphrase = keys.get("passphrase", "")

    def _request(self, method, path, params, body, private, timeout):
        req = Request(method, path, params, body, {"x-simulated-trading":"1"})
        if private:
            if not (self.signer.key and self.signer.secret and self.signer.passphrase):
                raise ValueError("请在本机设置 OKX_DEMO_KEY、OKX_DEMO_SECRET、OKX_DEMO_PASSPHRASE")
            self.signer.sign(req)
        return requests.request(method, DEMO_REST_HOST+path, params=params, data=req.data,
                                headers=req.headers, timeout=timeout, allow_redirects=False)

    def api(self, route, params=None, body=None, private=True):
        method = "POST" if body is not None else "GET"
        path = "/api/v5/" + route
        retries = self.account_config_retries if method == "GET" and route == "account/config" else 0
        deadline = time.monotonic() + REQUEST_TIMEOUT
        timeout = REQUEST_TIMEOUT
        for attempt in range(retries + 1):
            try:
                response = self._request(method, path, params, body, private, timeout)
                break
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt == retries:
                    raise
                if isinstance(exc, requests.exceptions.SSLError):
                    # Retry a dropped TLS stream, but surface certificate/protocol errors immediately.
                    reason = str(exc).lower()
                    if not any(s in reason for s in ("unexpected_eof", "eof occurred", "interrupted system call")):
                        raise
                delay = random.uniform(0.25, 0.5) * 2**attempt
                if time.monotonic() + delay >= deadline:
                    raise
                time.sleep(delay)
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise
                get_logger().info("OKX GET account/config retry %d/%d (%s)",
                                  attempt + 1, retries, type(exc).__name__)
        try:
            payload = response.json()
        except ValueError:
            response.raise_for_status()
            raise
        if payload["code"] != "0":
            details = (payload.get("data") or [{}])[0]
            raise DemoError(details.get("sCode") or payload["code"], details.get("sMsg") or payload["msg"])
        response.raise_for_status()
        return payload["data"]

    def instruments(self):
        rows = self.api("public/instruments", {"instType":"FUTURES"}, private=False)
        return [r for r in rows if DATE_CONTRACT.fullmatch(r["instId"]) and r["ctType"]=="linear"
                and r["settleCcy"] in ("USD","USDC") and r["ctValCcy"]=="BTC" and r["state"]=="live"
                and int(r["expTime"]) > now_ms()]

    def book(self, inst):
        return self.api("market/books", {"instId":inst, "sz":"20"}, private=False)[0]

    def books(self, spot, contract):
        with ThreadPoolExecutor(max_workers=2) as pool:
            return tuple(pool.map(self.book, (spot, contract)))

    def snapshot(self, config, private=False):
        rows = self.instruments()
        requested = config.get("contract")
        if requested:
            rows = [r for r in rows if r["instId"] == requested]
        if not rows:
            raise ValueError("没有匹配的挂牌线性合约")
        now = now_ms()
        future = min(rows, key=lambda r:abs(int(r["expTime"])-now-30*DAY))
        route = "account/instruments" if private else "public/instruments"
        spots = self.api(route, {"instType":"SPOT"}, private=private)
        spot = next((s for s in spots if s["instId"] in SPOT_IDS and s["state"]=="live"
                     and "USDC" in s["tradeQuoteCcyList"]), None)
        if spot is None:
            raise ValueError("未找到支持 USDC 结算的 BTC 现货")
        if private:
            eligible = self.api(route, {"instType":"FUTURES","instId":future["instId"]})
            if not any(all(r.get(k)==future.get(k) for k in ("instId","ctVal","ctMult","lotSz","minSz","state"))
                       for r in eligible):
                raise ValueError("账户未返回所选到期合约或交易规格不一致")
        mult = positive(future["ctVal"]) * positive(future.get("ctMult") or 1)
        spot_step = positive(spot["lotSz"])
        future_step = positive(future["lotSz"]) * mult
        digits = max(0, -spot_step.as_tuple().exponent, -future_step.as_tuple().exponent)
        scale = 10**digits
        increment = dec(math.lcm(int(spot_step*scale),int(future_step*scale))) / scale
        minimum = max(positive(spot["minSz"]), positive(future["minSz"])*mult)
        qty = (minimum/increment).to_integral_value(rounding=ROUND_CEILING)*increment
        plan = dict(config, spot=spot["instId"], currency="USDC", contract=future["instId"], qty=number(qty), expiry=int(future["expTime"]),
                    btc_per_contract=number(mult), contract_min=future["minSz"], contract_step=future["lotSz"],
                    spot_step=spot["lotSz"], spot_min=spot["minSz"], rule_snapshot=dict(future=future, spot=spot),
                    rules_asof=now, rules_source="OKX V5 public/instruments")
        return plan

    def account(self, spot, contract):
        cfg = self.api("account/config")[0]
        if cfg["posMode"] != "net_mode":
            raise ValueError("模拟账户需设为单向持仓")
        if cfg.get("settleCcy") != "USDC" or cfg.get("acctLv") not in ("2","3"):
            raise ValueError("需要支持逐仓的账户模式和 USDC 合约结算设置")
        self.spot_mode = "cross" if cfg["acctLv"] == "3" else "cash"
        balance = self.api("account/balance", {"ccy":"BTC,USDC"})[0]["details"]
        pending = []
        for inst in (spot,contract):
            pending.extend(self.api("trade/orders-pending", {"instId":inst}))
        positions = [p for p in self.api("account/positions", {"instId":contract}) if dec(p["pos"])]
        if any(p["mgnMode"]!="isolated" or p["posSide"]!="net" for p in positions):
            raise ValueError("账户返回非逐仓或非单向持仓")
        return dict(uid=cfg["uid"], spot_mode=self.spot_mode, fee_type=cfg.get("feeType"), balance={r["ccy"]:r for r in balance},
                    pending=pending,positions=positions)

    def order(self, inst, side, qty, price, oid, *, order_type="ioc"):
        if inst not in SPOT_IDS and not DATE_CONTRACT.fullmatch(inst):
            raise ValueError("只允许 BTC 现货与 USD 线性定期合约")
        if order_type not in ("ioc", "fok", "market") or side not in ("buy", "sell"):
            raise ValueError("不支持的委托类型")
        if order_type == "market" and side != ("sell" if inst in SPOT_IDS else "buy"):
            raise ValueError("市价单仅用于平掉敞口")
        data = dict(instId=inst, tdMode=self.spot_mode if inst in SPOT_IDS else "isolated",
                    side=side, ordType=order_type, sz=number(positive(qty)), clOrdId=oid)
        if order_type != "market":
            data["px"] = number(positive(price))
        if order_type == "market" and inst in SPOT_IDS:
            data["tgtCcy"] = "base_ccy"
        if inst in SPOT_IDS:
            data["tradeQuoteCcy"] = "USDC"
        else:
            data["posSide"] = "net"
            data["reduceOnly"] = side == "buy"
        result = self.api("trade/order", body=data)[0]
        if result["sCode"] != "0":
            raise DemoError(result["sCode"],result["sMsg"])
        return result

    def announce(self, trade):
        self.engine.put(Event(EVENT_BASIS, trade))
