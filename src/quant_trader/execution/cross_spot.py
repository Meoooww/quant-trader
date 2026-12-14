"""One-shot paired spot orders on Binance Demo and OKX Demo."""
from quant_trader.storage import locked
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from quant_trader.network import http_session, load_proxy
from quant_trader.storage import write_json as write

from quant_trader.execution import cross_orders
from quant_trader.execution.arbitrage_thresholds import residual_tolerance, within_tolerance
from quant_trader.runtime_paths import PATHS
from quant_trader.gateways.binance.cross_spot import BinanceSpot
from quant_trader.gateways.binance.spot import read_depth
from quant_trader.gateways.okx.cross_spot import OKXSpot
from quant_trader.strategies.btc_basis import dec, number, positive
from quant_trader.strategies.cross_spot import evaluate, paper_fills

DIRECTORY = PATHS.cross_journal("demo")
VENUES = ("binance", "okx")


def parallel(functions):
    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        jobs = {key:pool.submit(fn) for key, fn in functions.items()}
        return {key:job.result() for key, job in jobs.items()}


def capture(getters):
    start = time.time()
    books = parallel(getters)
    stop = time.time()
    # Binance REST depth provides a sequence number, but no exchange timestamp.
    # Bound its request window and separately check OKX's exchange clock.
    if stop-start > 4 or not -0.5 <= stop-int(books["okx"]["ts"])/1000 <= 4:
        raise ValueError("盘口时间超出 4 秒窗口，请重新查询")
    for book in books.values():
        if not book["asks"] or not book["bids"] or dec(book["bids"][0][0]) >= dec(book["asks"][0][0]):
            raise ValueError("盘口为空或交叉")
    return books


def account_plan(venues, asset, qty, rebalance):
    profiles = parallel({k:v.prepare for k,v in venues.items()})
    books = capture({k:v.book for k,v in venues.items()})
    plans = evaluate(books, {k:p["fees"] for k,p in profiles.items()}, qty, rebalance)
    for p in plans:
        buyer, seller = profiles[p["buy"]], profiles[p["sell"]]
        max_cost, proceeds = qty*p["buy_limit"], qty*p["sell_limit"]
        p["limit_net"] = proceeds*(1-seller["fees"]["sell"])-max_cost*(1+buyer["fees"]["buy"])-rebalance
        why = []
        for rule, value in ((buyer,max_cost),(seller,proceeds)):
            if qty < rule["minimum"] or qty % rule["step"] or value < rule["min_value"]:
                why.append("数量步长或最低成交额不符")
        if max_cost*(1+buyer["fees"]["buy"]) > buyer["balance"].get("USDT",0):
            why.append("买方 USDT 不足")
        if qty > seller["balance"].get(asset,0):
            why.append("卖方现货库存不足")
        if max_cost > 1000:
            why.append("超过模拟单金额上限")
        if p["limit_net"] <= 0:
            why.append("限价计入费用后收益不足")
        p["blocked"] = why
    return profiles, books, plans


def confirmed(row):
    """Order status, not the independently delayed trade-history endpoint."""
    return bool(row.get("terminal")) and dec(row["qty"]) >= 0


def fills_complete(row):
    fills = row.get("fills", [])
    return (confirmed(row) and len({str(f[0]) for f in fills}) == len(fills)
            and sum((dec(f[1]) for f in fills), dec(0)) == dec(row["qty"]))


def reconcile(record, venues, path=None):
    for key, side, old in list(cross_orders.entries(record)):
        if old and confirmed(old):
            continue
        venue = record["plan"][side]
        row = venues[venue].status(side, cross_orders.client_id(record, key), include_fills=False)
        if isinstance(key, int):
            expected = record["recoveries"][key].get("order_id")
            if expected is not None and str(row["order"]) != str(expected):
                raise ValueError("恢复单交易所订单编号不匹配")
        cross_orders.put(record, key, row)
        if path is not None:
            write(path, record)
    settle(record)


def sync_orders(record, venues, path):
    if any(row is None or not confirmed(row) for _, _, row in cross_orders.entries(record)):
        verify_accounts(record, venues)
    reconcile(record, venues, path)
    write(path, record)
    return record


def settle(record, after=None):
    """Settle execution from terminal orders; replace estimates with fills later."""
    plan, asset = record["plan"], record["asset"]
    orders = list(cross_orders.entries(record))
    delta = {k:{asset:dec(0), "USDT":dec(0)} for k in VENUES}
    complete = bool(orders) and all(row is not None and confirmed(row) for _, _, row in orders)
    accounting_complete = complete and all(fills_complete(row) for _, _, row in orders)
    fee_known, estimated, base_fee_reserve = True, False, dec(0)
    buy_cost = dec(0)
    for _, side, row in orders:
        if row is None:
            continue
        venue = plan[side]
        qty = dec(row["qty"])
        if fills_complete(row):
            entries = row["fills"]
        else:
            estimated = True
            quote = dec(row.get("quote", qty*positive(plan[side+"_limit"])))
            if quote < 0:  # Old Binance orders may have unavailable quote totals.
                quote = qty*positive(plan[side+"_limit"])
            fee, ccy = row.get("fee"), row.get("fee_ccy")
            if fee is None or not ccy:
                rate = record.get("rates", {}).get(venue, {}).get(side)
                if rate is None:
                    fee_known = False
                    rate = 0
                # Buy commission may be charged in base, quote, or a discount token.
                # Reserve base on buys and test both endpoints of that uncertainty.
                ccy = asset if side == "buy" else "USDT"
                fee = (qty if side == "buy" else quote)*abs(dec(rate))
                if side == "buy":
                    base_fee_reserve += fee
            entries = [(None, qty, quote, ccy, fee)]
        for currency, amount in cross_orders.movements(asset, side, entries).items():
            delta[venue][currency] = delta[venue].get(currency, dec(0)) + amount
        if side == "buy":
            buy_cost += sum((dec(fill[2]) for fill in entries), dec(0))
    bought = sum((dec(row["qty"]) for _, side, row in orders if row and side == "buy"), dec(0))
    sold = sum((dec(row["qty"]) for _, side, row in orders if row and side == "sell"), dec(0))
    base_change = sum(d[asset] for d in delta.values())
    quote_change = sum(d["USDT"] for d in delta.values())
    price = max(positive(plan["buy_limit"]), positive(plan["sell_limit"]))
    for _, _, row in orders:
        if row and dec(row["qty"]) > 0 and row.get("quote") is not None:
            price = max(price, dec(row["quote"])/dec(row["qty"]))
    residual = max(abs(base_change), abs(base_change+base_fee_reserve))*price
    tolerance = dec(record.get("residual_tolerance_usdt", 0))
    state = "attention"
    if complete:
        if not bought and not sold:
            state = "no_fill"
        elif bought > 0 and fee_known and base_change >= 0 and residual <= tolerance:
            # This trade may keep its small remaining spot inventory, including
            # an unhedged small buy. Historical leftovers are not part of this gate.
            state = "paired"
        elif bought > 0 and sold > 0 and fee_known and within_tolerance(residual, tolerance):
            state = "paired"
    record.update(state=state, delta=delta, gross_unhedged=bought-sold,
                  inventory_change=base_change, quote_change=quote_change,
                  residual_usdt=residual, accounting_pending=not accounting_complete,
                  pnl_estimated=estimated, fee_known=fee_known,
                  retained_spot=state == "paired" and base_change > 0)
    # Account snapshots are diagnostic only; later trades can legitimately change them.
    if after is not None:
        record.update(after=after, balances_match=all(
            abs(dec(after[k].get(c,0))-dec(record["before"][k].get(c,0))-delta[k][c]) <= dec("0.00000001")
            for k in VENUES for c in (asset,"USDT")))
    record.pop("net_usdt_at_buy_price", None)
    other_fee = any(d[c] for d in delta.values() for c in d if c not in (asset,"USDT"))
    if state in ("paired", "no_fill"):
        record.pop("recovery_block", None)
        record.pop("attention_reason", None)
    if state == "paired" and not other_fee:
        record["net_usdt_at_buy_price"] = quote_change + base_change*buy_cost/bought - dec(plan["rebalance"])


def execute(record, venues, path):
    plan = record["plan"]
    for side in ("buy", "sell"):
        venue = venues[plan[side]]
        record["attempted"].append(side)
        write(path,record)
        venue.place(side, number(plan["qty"]), number(plan[side+"_limit"]), record["id"]+side)
        row = venue.status(side, record["id"]+side, include_fills=False)
        record["orders"][side] = row
        write(path,record)
        if side == "buy" and confirmed(row):
            settle(record)
            if record["state"] in ("paired", "no_fill"):
                break
        if not confirmed(row) or dec(row["qty"]) != plan["qty"]:
            break
    settle(record)
    write(path,record)


def public_paper(asset, qty, cost):
    def okx_book():
        with http_session(load_proxy("okx.demo.network")) as session:
            response = session.get("https://www.okx.com/api/v5/market/books",
                                   params={"instId":asset+"-USDT","sz":"5"},timeout=4)
        response.raise_for_status()
        return response.json()["data"][0]
    books = capture({"okx":okx_book, "binance":lambda:read_depth(asset+"USDT")})
    fee = dec("0.001")
    rates = {k:dict(buy=fee,sell=fee) for k in VENUES}
    record = dict(mode="paper", asset=asset, qty=qty, books=books, rates=rates, rebalance=cost)
    record["plans"] = replay_paper(record)
    return record


def replay_paper(record):
    rates = {k:{side:dec(v) for side,v in fees.items()} for k,fees in record["rates"].items()}
    plans = evaluate(record["books"], rates, positive(record["qty"]), dec(record["rebalance"]))
    for plan in plans:
        plan["delta"] = paper_fills(plan, rates, record["asset"])
    return plans


def recover_command(args):
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    try:
        with locked(DIRECTORY / "lock"):
            result = dispatch(args)
        print(json.dumps(result, default=str, ensure_ascii=False))
        if result.get("state") == "attention":
            print(f"两腿尚未核对一致，请执行 cross-spot sync {result['id']}", file=sys.stderr)
            return 1
        return 0
    except Exception as exc:
        from quant_trader.execution.cross_recovery import safe_error
        message = str(exc) if type(exc) in (ValueError, FileNotFoundError) else safe_error(exc)
        print("跨平台操作中止：" + message, file=sys.stderr)
        return 1


def dispatch(args):
    if args.action in ("sync", "recover"):
        if not re.fullmatch(r"[a-f0-9]{24}", args.id):
            raise ValueError("交易编号格式无效")
        path = DIRECTORY / (args.id + ".json")
        record = json.loads(path.read_text())
        venues = adapters(record["asset"])
        record["residual_tolerance_usdt"] = residual_tolerance("cross_spot")
        if args.action == "sync":
            return sync_orders(record, venues, path)
        from quant_trader.execution.cross_recovery import recover
        return recover(record, venues, path, getattr(args, "max_loss", None),
                       automatic=getattr(args, "automatic", False))
    if args.action != "open":
        raise ValueError("仅支持现用自动开仓及既有交易恢复")
    asset, qty, cost = args.asset, args.qty, args.rebalance_usdt
    if cost < 0:
        raise ValueError("调资费用不能为负")
    tid = uuid4().hex[:24]
    path = DIRECTORY/(tid+".json")
    venues = adapters(asset)
    profiles, books, plans = account_plan(venues,asset,qty,cost)
    buyer = getattr(args, "buy", None)
    eligible = [p for p in plans if not p["blocked"] and buyer in (None,p["buy"])]
    if not eligible:
        result = dict(submitted=False,plans=plans)
        if getattr(args,"source",None) == "watch" and any(p["limit_net"] > 0 for p in plans):
            result["_evidence"] = {"books":books,"fees":{k:p["fees"] for k,p in profiles.items()},
                                   "balances":{k:p["balance"] for k,p in profiles.items()}}
        return result
    for old in DIRECTORY.glob("*.json"):
        previous = json.loads(old.read_text())
        if previous.get("state") == "attention":
            raise ValueError(f"先核对交易 cross-spot sync {old.stem}")
    record = dict(id=tid,mode=args.action,asset=asset,source=getattr(args,"source","manual"),
                  plan=max(eligible,key=lambda p:p["limit_net"]),
                  accounts={k:p["account"] for k,p in profiles.items()},
                  before={k:p["balance"] for k,p in profiles.items()},books=books,
                  state="attention",attempted=[],orders={},directions=plans,
                  rates={k:p["fees"] for k,p in profiles.items()},
                  residual_tolerance_usdt=residual_tolerance("cross_spot"))
    write(path,record)
    print(f"模拟交易编号 {tid}",file=sys.stderr,flush=True)
    try:
        execute(record,venues,path)
    except Exception as exc:
        record["error_type"] = type(exc).__name__
        write(path,record)
        raise ValueError(f"委托或回报需核对，请执行 cross-spot sync {tid}") from None
    return record


def adapters(asset):
    return {"binance":BinanceSpot(asset),"okx":OKXSpot(asset)}


def verify_accounts(record, venues):
    identities = parallel({k:v.account_id for k,v in venues.items()})
    if any(str(identities[k]) != str(record["accounts"][k]) for k in venues):
        raise ValueError("模拟账户与原交易不一致")
