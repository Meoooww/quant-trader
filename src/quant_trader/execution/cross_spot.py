"""One-shot paired spot orders on Binance Demo and OKX Demo."""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_CEILING, ROUND_FLOOR
from uuid import uuid4

import requests

from quant_trader.runtime_paths import PATHS
from quant_trader.gateways.binance.cross_spot import BinanceSpot
from quant_trader.gateways.binance.spot import read_depth
from quant_trader.gateways.okx.cross_spot import OKXSpot
from quant_trader.strategies.btc_basis import dec, number, positive
from quant_trader.strategies.cross_spot import evaluate, paper_fills

DIRECTORY = PATHS.cross_journal("demo")
PAPER_DIRECTORY = PATHS.cross_journal("paper")
VENUES = ("binance", "okx")


def write(path, record):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as fp:
        json.dump(record, fp, default=str, ensure_ascii=False, indent=2)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(tmp, path)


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


def account_plan(venues, asset, qty, rebalance, drill):
    profiles = parallel({k:v.prepare for k,v in venues.items()})
    books = capture({k:v.book for k,v in venues.items()})
    plans = evaluate(books, {k:p["fees"] for k,p in profiles.items()}, qty, rebalance)
    for p in plans:
        buyer, seller = profiles[p["buy"]], profiles[p["sell"]]
        # In an explicit demo drill, allow up to 10 bps movement per leg.
        if drill:
            for key, venue, factor, rounding in (
                ("buy_limit",buyer,dec("1.001"),ROUND_CEILING),
                ("sell_limit",seller,dec("0.999"),ROUND_FLOOR)):
                p[key] = (p[key]*factor/venue["tick"]).to_integral_value(rounding=rounding)*venue["tick"]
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
        if max_cost > (12 if drill else 1000):
            why.append("超过模拟单金额上限")
        if (not drill and p["limit_net"] <= 0) or (drill and p["limit_net"] < dec("-0.10")):
            why.append("限价计入费用后收益不足")
        p["blocked"] = why
    return profiles, books, plans


def confirmed(row):
    return (row["terminal"] and len({f[0] for f in row["fills"]}) == len(row["fills"])
            and sum((dec(f[1]) for f in row["fills"]), dec(0)) == dec(row["qty"]))


def reconcile(record, venues):
    for side in record["attempted"]:
        venue = record["plan"][side]
        record["orders"][side] = venues[venue].status(side, record["id"]+side)
    after = parallel({k:v.balances for k,v in venues.items()})
    settle(record, after)


def settle(record, after):
    plan, asset = record["plan"], record["asset"]
    delta = {k:{asset:dec(0),"USDT":dec(0)} for k in VENUES}
    state = "attention"
    rows = record["orders"]
    for side in record["attempted"]:
        venue = plan[side]
        row = rows[side]
        for _, qty, quote, ccy, fee in row["fills"]:
            qty, quote, fee = dec(qty), dec(quote), dec(fee)
            sign = 1 if side=="buy" else -1
            delta[venue][asset] += sign*qty
            delta[venue]["USDT"] -= sign*quote
            delta[venue][ccy] = delta[venue].get(ccy,dec(0))-fee
    matches = all(abs(dec(after[k].get(c,0))-dec(record["before"][k].get(c,0))-delta[k][c]) <= dec("0.00000001")
                  for k in VENUES for c in (asset,"USDT"))
    complete = all(confirmed(r) for r in rows.values())
    qty = positive(plan["qty"])
    bought = dec(rows["buy"]["qty"]) if "buy" in rows else dec(0)
    sold = dec(rows["sell"]["qty"]) if "sell" in rows else dec(0)
    base_change = sum(d[asset] for d in delta.values())
    quote_change = sum(d["USDT"] for d in delta.values())
    other_fee = any(d[c] for d in delta.values() for c in d if c not in (asset,"USDT"))
    if matches and complete:
        if not bought and not sold:
            state = "no_fill"
        elif bought == sold == qty and not other_fee:
            state = "paired"
    record.update(state=state, balances_match=matches, after=after, delta=delta,
                  gross_unhedged=bought-sold, inventory_change=base_change, quote_change=quote_change)
    if state == "paired":
        buy_cost = sum(dec(f[2]) for f in rows["buy"]["fills"])
        record["net_usdt_at_buy_price"] = quote_change + base_change*buy_cost/bought - dec(plan["rebalance"])


def execute(record, venues, path):
    plan = record["plan"]
    for side in ("buy", "sell"):
        venue = venues[plan[side]]
        record["attempted"].append(side)
        write(path,record)
        venue.place(side, number(plan["qty"]), number(plan[side+"_limit"]), record["id"]+side)
        if side == "buy":
            row = venue.status(side, record["id"]+side, include_fills=False)
            record["orders"][side] = row
            write(path,record)
            # A terminal exchange order already confirms cumulative execution.
            # The separate fill-history endpoint can lag behind the matching engine.
            if not row["terminal"] or dec(row["qty"]) != plan["qty"]:
                break
    reconcile(record, venues)
    write(path,record)


def public_paper(asset, qty, cost):
    def okx_book():
        response = requests.get("https://www.okx.com/api/v5/market/books",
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


def main(argv):
    parser = argparse.ArgumentParser(prog="quant-trader cross-spot")
    subs = parser.add_subparsers(dest="action",required=True)
    for name in ("paper","check","open","drill"):
        sub = subs.add_parser(name)
        sub.add_argument("asset",choices=("BTC","PAXG"))
        sub.add_argument("--qty",required=True,type=positive)
        sub.add_argument("--rebalance-usdt",required=True,type=dec)
        if name in ("open", "drill"):
            sub.add_argument("--buy", choices=VENUES, help="指定买入平台，默认选择可执行方向中限价净收益较高的一方")
    for name in ("sync","replay","hedge"):
        sub = subs.add_parser(name)
        sub.add_argument("id")
        if name == "hedge":
            sub.add_argument("--reprice-drill", action="store_true",help="演练按当前盘口补腿，沿用每笔 0.10 USDT 损失上限")
            sub.add_argument("--max-drill-loss",type=positive,default=dec("0.10"),
                             help="演练补腿允许的最大合计损失，单位为虚拟 USDT")
    args = parser.parse_args(argv)
    DIRECTORY.mkdir(parents=True,exist_ok=True)
    try:
        with (DIRECTORY/"lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = dispatch(args)
        print(json.dumps(result,default=str,ensure_ascii=False))
        if isinstance(result,dict) and result.get("state") == "attention":
            parser.exit(1, f"两腿尚未核对一致，请执行 cross-spot sync {result['id']}\n")
    except Exception as exc:
        # URLs from signed SDK exceptions may include signatures.
        from quant_trader.gateways.okx.basis_demo import DemoError
        msg = str(exc) if isinstance(exc,(ValueError,DemoError,FileNotFoundError)) else type(exc).__name__
        parser.exit(1, f"跨平台操作中止：{msg}\n")


def dispatch(args):
    if args.action in ("sync","replay","hedge"):
        if not re.fullmatch(r"[a-f0-9]{24}",args.id):
            raise ValueError("交易编号格式无效")
        path = DIRECTORY/(args.id+".json")
        if args.action == "replay" and not path.exists():
            path = PAPER_DIRECTORY/(args.id+".json")
        record = json.loads(path.read_text())
        if args.action == "replay":
            if record.get("mode") != "paper":
                if "after" not in record:
                    raise ValueError("缺少交易后余额快照，请先 sync")
                settle(record, record["after"])
                return record
            return replay_paper(record)
        if record.get("mode") == "paper" or record["state"] in ("paired","no_fill"):
            return record
        venues = adapters(record["asset"])
        profiles = parallel({k:v.prepare for k,v in venues.items()})
        if any(p["account"] != record["accounts"][k] for k,p in profiles.items()):
            raise ValueError("模拟账户与原交易不一致")
        reconcile(record, venues)
        write(path,record)
        if args.action == "hedge":
            plan = record["plan"]
            if (record["attempted"] != ["buy"] or not confirmed(record["orders"]["buy"])
                    or dec(record["orders"]["buy"]["qty"]) != positive(plan["qty"])
                    or not record["balances_match"]):
                raise ValueError("只能补齐已核实全额成交、账实一致且从未发出卖单的交易")
            seller = venues[plan["sell"]]
            qty, limit = positive(plan["qty"]), positive(plan["sell_limit"])
            if profiles[plan["sell"]]["balance"].get(record["asset"],0) < qty:
                raise ValueError("卖方库存不足")
            book = seller.book()
            if args.reprice_drill:
                if record["mode"] != "drill":
                    raise ValueError("仅演练允许按当前盘口重新定价")
                rule = profiles[plan["sell"]]
                tick = rule["tick"]
                limit = (dec(book["bids"][0][0])*dec("0.999")/tick).to_integral_value(rounding=ROUND_FLOOR)*tick
                buy_cost = sum(dec(f[2]) for f in record["orders"]["buy"]["fills"])
                buy_rate = profiles[plan["buy"]]["fees"]["buy"]
                worst = qty*limit*(1-rule["fees"]["sell"])-buy_cost*(1+buy_rate)-dec(plan["rebalance"])
                if worst < -args.max_drill_loss:
                    raise ValueError(f"当前补腿最坏估算 {number(worst)} USDT，超出演练损失上限")
            available = sum(dec(level[1]) for level in book["bids"] if dec(level[0]) >= limit)
            if available < qty:
                raise ValueError("原卖出限价内深度不足，保留原交易等待核对")
            record["attempted"].append("sell")
            record["hedge_sell_limit"] = limit
            if args.reprice_drill:
                record["hedge_max_drill_loss"] = args.max_drill_loss
            write(path,record)
            seller.place("sell",number(qty),number(limit),record["id"]+"sell")
            reconcile(record, venues)
        write(path,record)
        return record
    asset, qty, cost = args.asset, args.qty, args.rebalance_usdt
    if cost < 0:
        raise ValueError("调资费用不能为负")
    tid = uuid4().hex[:24]
    path = DIRECTORY/(tid+".json")
    if args.action == "paper":
        path = PAPER_DIRECTORY/(tid+".json")
        path.parent.mkdir(parents=True,exist_ok=True)
        record = dict(id=tid,**public_paper(asset,qty,cost))
        write(path,record)
        return dict(id=tid,mode="paper",plans=record["plans"])
    venues = adapters(asset)
    profiles, books, plans = account_plan(venues,asset,qty,cost,args.action=="drill")
    buyer = getattr(args, "buy", None)
    eligible = [p for p in plans if not p["blocked"] and buyer in (None,p["buy"])]
    if args.action == "check" or not eligible:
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
                  state="attention",attempted=[],orders={},directions=plans)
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
