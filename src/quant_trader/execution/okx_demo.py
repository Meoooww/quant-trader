"""One-shot OKX demo decisions. A restart only queries the existing client order IDs."""
from contextlib import contextmanager
import fcntl
from datetime import date, datetime, timezone
from pathlib import Path
import tomllib
from uuid import uuid4

import requests

from quant_trader.execution.basis_ledger import Ledger, client_id
from quant_trader.execution.basis_accounting import cross_spot_changes
from quant_trader.execution.basis_recovery import ENTRY_MS, act, next_action, submit
from quant_trader.execution.basis_sizing import size_pair
from quant_trader.execution.arbitrage_thresholds import residual_tolerance, within_tolerance
from quant_trader.gateways.okx.basis_demo import DemoError, now_ms
from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.strategies.btc_basis import DAY, dec, number, positive


DEMO_BUDGET_USD = dec("1000")


def public_quote(gateway, contract=None):
    plan = gateway.snapshot({"contract": contract})
    spot, future = gateway.books(plan["spot"], plan["contract"])
    fx = gateway.api("market/index-tickers", {"instId":"USDC-USD"}, private=False)[0]
    return dict(spot=plan["spot"], contract=plan["contract"], expiry=plan["expiry"],
                btc_per_contract=plan["btc_per_contract"], min_pair_btc=plan["qty"],
                spot_asks=spot["asks"], future_bids=future["bids"], spot_ts=spot["ts"],
                future_ts=future["ts"], fx=fx["idxPx"], fx_ts=fx["ts"])


def account_fees(gateway, plan):
    result = {}
    for leg, inst_type in (("spot", "SPOT"), ("future", "FUTURES")):
        group = plan["rule_snapshot"][leg]["groupId"]
        params = {"instType": inst_type, "groupId": group}
        row = gateway.api("account/trade-fee", params)[0]
        matches = [g for g in row["feeGroup"] if g["groupId"] == group]
        if len(matches) != 1:
            raise ValueError("无法确认该品种的手续费组")
        result[leg+"_rate"] = number(abs(dec(matches[0]["taker"])))
        if leg == "future":
            result["delivery_rate"] = number(abs(dec(row["delivery"])))
    return result


def load_benchmark(path, expiry):
    today = datetime.now(timezone.utc).date()
    weeks = min((4,6,8,13,17,26,52), key=lambda w:abs(w*7-(expiry-now_ms())/DAY))
    if path:
        with Path(path).open("rb") as source:
            data = tomllib.load(source)
    else:
        url = "https://www.treasurydirect.gov/TA_WS/securities/auctioned"
        response = requests.get(url, params={"format":"json", "days":35}, timeout=15)
        response.raise_for_status()
        bills = [r for r in response.json() if r["securityType"]=="Bill" and
                 r["securityTerm"]==f"{weeks}-Week" and r.get("investmentRate")]
        if not bills:
            raise ValueError("无法取得同期国库券结果，请用 --benchmark 提供公开报价")
        row = max(bills, key=lambda r:r["competitiveAuctionCloseDate"])
        data = dict(rate=number(dec(row["investmentRate"])/100),rate_weeks=weeks,
                    rate_date=row["competitiveAuctionCloseDate"][:10],rate_source=url+" #"+row["cusip"])
    age = (today - date.fromisoformat(data["rate_date"])).days
    if not 0 <= age <= (35 if weeks==52 else 10) or data["rate_weeks"] != weeks or not data["rate_source"]:
        raise ValueError(f"请填写已公布的近期 {weeks} 周短债投资收益率及来源")
    rate = dec(data["rate"])
    if not 0 <= rate < 1:
        raise ValueError("rate 使用年化小数")
    return {k:data[k] for k in ("rate","rate_date","rate_weeks","rate_source")}


def prepare(gateway, contract=None):
    plan = gateway.snapshot({"contract":contract}, private=True)
    acct = gateway.account(plan["spot"],plan["contract"])
    plan["spot_mode"] = acct.get("spot_mode", "cash")
    plan.update(account_fees(gateway,plan))
    leverage = gateway.api("account/leverage-info", {"instId":plan["contract"],"mgnMode":"isolated"})
    values = [r["lever"] for r in leverage if r["instId"]==plan["contract"] and r["mgnMode"]=="isolated"]
    if len(values)!=1:
        raise ValueError("无法确认合约逐仓杠杆")
    plan["leverage"] = number(positive(values[0]))
    plan["spot_baseline"] = acct["balance"].get("BTC",{}).get("cashBal") or "0"
    return plan, acct


def ledger_for(uid):
    if not str(uid).isdigit():
        raise ValueError("OKX 未返回有效账户编号")
    return Ledger(PATHS.basis_demo(uid))


def opening(gateway, plan, acct, ledger, benchmark, *, benchmark_rates=None, deadline=None):
    scope = "OKX_DEMO/" + acct["uid"]
    active = ledger.active(scope)
    if active:
        raise ValueError(f"已有交易 {active}，请先用 sync 核对")
    if acct["pending"] or acct["positions"]:
        raise ValueError("该组合已有委托或合约持仓")
    plan.update(benchmark_rates if benchmark_rates is not None else load_benchmark(benchmark,plan["expiry"]))
    fx = gateway.api("market/index-tickers", {"instId":"USDC-USD"}, private=False)[0]
    if not 0 <= now_ms()-int(fx["ts"]) < 60000:
        raise ValueError("USDC/USD 指数过期")
    spot, future = gateway.books(plan["spot"],plan["contract"])
    at = now_ms()
    if deadline is not None and at >= deadline:
        raise ValueError("本轮开仓时间已结束")
    if not spot["asks"] or not future["bids"]:
        raise ValueError("缺少可用盘口")
    available = dec(acct["balance"].get("USDC",{}).get("availBal") or 0)
    budget = min(available, DEMO_BUDGET_USD / positive(fx["idxPx"]))
    plan.update(size_pair(plan, spot, future, budget, acct.get("fee_type")))
    plan["budget_usd"] = number(DEMO_BUDGET_USD)
    plan.update(execution="spot-first", available_cash=number(available),
                fx=number(positive(fx["idxPx"])),fx_source="OKX USDC-USD index",fx_ts=fx["ts"],
                max_age_ms=3000,max_skew_ms=500,warn_ratio="1.5")
    trade = "demo-" + uuid4().hex
    with execution_lock(ledger):
        result = ledger.decide(trade, scope, plan, spot, future, at)
        if result["reason"]:
            return ledger.inspect(trade)
        oid = client_id(trade, "spot")
        if now_ms() < min(at + ENTRY_MS, deadline or plan["expiry"]):
            submit(gateway, ledger, trade, oid, "spot", "buy", plan["spot_order_qty"], result["ask_limit"], "fok")
        return _reconcile(gateway, ledger, trade, manage=True)


@contextmanager
def execution_lock(ledger):
    # Both CLI and watch may reconcile the same trade. Serialize snapshot -> action.
    with ledger.path.with_suffix(".execution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def reconcile(gateway, ledger, trade, *, manage=False):
    with execution_lock(ledger):
        return _reconcile(gateway, ledger, trade, manage=manage)


def order_detail(gateway, inst, oid, leg, exchange_id):
    params = {"instId": inst, **({"ordId": exchange_id} if exchange_id else {"clOrdId": oid})}
    try:
        return gateway.api("trade/order", params)[0]
    except DemoError as exc:
        # Independent history route for the incident in which trade/order was busy.
        rows = gateway.api("trade/orders-history", {"instType": "SPOT" if leg == "spot" else "FUTURES", "instId": inst})
        for row in rows:
            if row["clOrdId"] == oid and (not exchange_id or row["ordId"] == exchange_id):
                return row
        raise exc


def _reconcile(gateway, ledger, trade, *, manage):
    state = ledger.state(trade)
    plan = state.plan
    events = ledger.inspect(trade)["events"]
    acks = {e["data"]["oid"]: e["data"]["exchange_order_id"] for e in events if "exchange_order_id" in e["data"]}
    claims = {e["key"] for e in events if e["key"].startswith("dispatch:")}
    for oid, order in state.orders.items():
        inst = plan["spot" if order["leg"]=="spot" else "contract"]
        if order["status"] in ("filled","cancelled","rejected"):
            continue
        if (plan.get("execution") == "spot-first" or order.get("source") == "recovery") and "dispatch:"+oid not in claims:
            ledger.record(trade,"unsent:"+oid,"status",now_ms(),oid=oid,status="rejected",reason="发送前中断，未提交")
            continue
        try:
            row = order_detail(gateway, inst, oid, order["leg"], acks.get(oid))
        except (DemoError, requests.RequestException, TimeoutError) as exc:
            code = exc.code if isinstance(exc, DemoError) else type(exc).__name__
            ledger.record(trade,"lookup-v2:"+oid+":"+code,"status",now_ms(),oid=oid,
                          status="unknown",reason=code)
            continue
        if (row["instId"]!=inst or row["clOrdId"]!=oid or row["side"]!=order["side"]
            or dec(row["sz"])!=dec(order["qty"]) or row["tdMode"]!=(plan.get("spot_mode","cash") if order["leg"]=="spot" else "isolated")):
            raise ValueError("交易所订单与本地意图不符")
        try:
            fills = gateway.api("trade/fills-history", {"instType":"SPOT" if order["leg"]=="spot" else "FUTURES",
                                                   "instId":inst,"ordId":row["ordId"]})
        except (DemoError, requests.RequestException, TimeoutError):
            continue
        for fill in sorted(fills,key=lambda f:int(f["ts"])):
            if fill["ordId"]!=row["ordId"] or fill["instId"]!=inst or fill["side"]!=row["side"]:
                raise ValueError("成交不属于本地委托")
            ledger.record(trade,"fill:"+inst+":"+fill["tradeId"],"fill",max(state.start,int(fill["ts"])),oid=oid,
                          px=fill["fillPx"],qty=fill["fillSz"],fee=number(-dec(fill["fee"])),
                          fee_ccy=fill["feeCcy"],exchange_trade_id=fill["tradeId"],exchange_ts=int(fill["ts"]))
        status = {"filled":"filled","canceled":"cancelled","mmp_canceled":"cancelled",
                  "live":"pending","partially_filled":"pending"}[row["state"]]
        if ledger.state(trade).orders[oid]["filled"] != dec(row["accFillSz"]):
            status = "unknown"
        ledger.record(trade,f"order:{oid}:{row['uTime']}:{status}","status",max(now_ms(),state.start),
                      oid=oid,status=status,reason=row.get("cancelSourceReason") or "")
    account_at = now_ms()
    acct = gateway.account(plan["spot"],plan["contract"])
    state = ledger.state(trade)
    raw_spot = dec(acct["balance"].get("BTC",{}).get("cashBal") or 0)-dec(plan["spot_baseline"])
    uid = ledger.inspect(trade)["scope"].removeprefix("OKX_DEMO/")
    if acct.get("uid") != uid:
        raise ValueError("无法确认跨策略账单所属账户")
    # Attribute known strategy flows even when unrelated changes happen to cancel out.
    external, bills = cross_spot_changes(gateway, uid, state.start, account_at)
    actual_spot = raw_spot - external
    actual_short = -sum((dec(p["pos"]) for p in acct["positions"]),dec(0))*dec(plan["btc_per_contract"])
    ts = now_ms()
    matches = state.spot == actual_spot and state.short == actual_short
    exposure = actual_spot - actual_short
    uncertain = bool(state.pending or acct["pending"] or not matches)
    tolerance = residual_tolerance("basis")
    reference_px = abs(state.spot_flow) / state.spot if state.spot > 0 else dec(0)
    reference_px = max([reference_px] + [dec(p.get("markPx") or 0) for p in acct["positions"]])
    price_usd = reference_px * positive(plan["fx"])
    residual_usd = abs(exposure) * price_usd
    if not uncertain and price_usd > 0:
        state.plan.update(residual_tolerance_usd=number(tolerance), residual_price_usd=number(price_usd))
    accepted = bool(not uncertain and state.spot > 0 and state.short >= 0 and exposure
                    and price_usd > 0 and within_tolerance(residual_usd, tolerance))
    ledger.record(trade,f"checked:{uuid4().hex}", "reconcile",ts, spot_btc=number(actual_spot),
                  short_btc=number(actual_short),pending=[o["ordId"] for o in acct["pending"]],
                  account_spot_change=number(raw_spot), cross_spot_change=number(external), cross_spot_bills=bills,
                  matches=matches, residual_accepted=accepted, fee_tail=bool(accepted and actual_short),
                  residual_usd=number(residual_usd), residual_price_usd=number(price_usd),
                  residual_tolerance_usd=number(tolerance),
                  verified_pair=bool(not uncertain and not exposure))
    if accepted and not actual_short:
        ledger.record(trade, "residual", "residual", ts, spot_btc=number(actual_spot),
                      residual_usd=number(residual_usd), tolerance_usd=number(tolerance))
        return ledger.inspect(trade)
    if uncertain or (exposure and not accepted):
        action = None
        observed = (f"账户现货变化 {number(actual_spot)} BTC，期货空头 {number(actual_short)} BTC，"
                    f"净敞口 {number(exposure)} BTC")
        ledger.record(trade,f"observed:{actual_spot}:{actual_short}:{len(state.orders)}","risk",ts,
                      message=observed+"，正在核对并处置")
        detail = "正在核实原单，已暂停新开仓"
        if not uncertain and manage:
            action, detail = next_action(gateway, state, state.start + ENTRY_MS)
        message = (f"账户现货变化 {number(actual_spot)} BTC，期货空头 {number(actual_short)} BTC，"
                   f"净敞口 {number(exposure)} BTC。{detail}")
        key = f"risk:{actual_spot}:{actual_short}:{len(state.orders)}:{detail}"
        ledger.record(trade, key, "risk", ts, message=message)
        if action:
            act(gateway, ledger, trade, state, action, detail)
    if not uncertain and not exposure and actual_spot > 0:
        ledger.record(trade, f"paired:{len(state.orders)}:{number(actual_spot)}", "paired", ts,
                      qty_btc=number(actual_spot))
    if not uncertain and (not exposure or accepted) and state.short and actual_short == state.short and len(acct["positions"]) == 1:
        pos = acct["positions"][0]
        spot_book = gateway.book(plan["spot"])
        if spot_book["bids"] and all(pos.get(k) for k in ("margin","upl","mmr","markPx")):
            ledger.record(trade,"margin:"+uuid4().hex,"mark",ts, px=pos["markPx"],
                          spot_px=spot_book["bids"][0][0], equity=number(dec(pos["margin"])+dec(pos["upl"])),
                          maintenance=pos["mmr"],source="OKX isolated position",exchange_ts=pos["uTime"])
    if not state.pending and not acct["pending"] and not any((state.spot,state.short,actual_spot,actual_short)):
        fx = gateway.api("market/index-tickers", {"instId":"USDC-USD"}, private=False)[0]
        ledger.record(trade,"closed","close",now_ms(),fx=fx["idxPx"],fx_source="OKX USDC-USD index")
    return ledger.inspect(trade)
