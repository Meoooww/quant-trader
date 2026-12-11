"""One bounded recovery step for an unmatched demo spot purchase.

Call under the cross-spot execution lock. Intent is durable before submission;
unknown results must be reconciled by that intent's client ID before another
attempt. Original orders, partial fills and fees are never overwritten.
"""
from datetime import datetime, timezone
from decimal import ROUND_FLOOR
import time
import tomllib

from quant_trader.execution import cross_orders, cross_spot as spot
from quant_trader.execution.arbitrage_thresholds import CONFIG
from quant_trader.strategies.btc_basis import dec


def policy(path=CONFIG):
    data = tomllib.loads(path.read_text()).get("cross_spot", {}) if path.exists() else {}
    loss = dec(data.get("recovery_max_loss_usdt", "0.10"))
    attempts = data.get("recovery_max_attempts", 3)
    if not loss.is_finite() or loss < 0 or type(attempts) is not int or attempts < 1:
        raise ValueError("跨平台恢复限额配置无效")
    return loss, attempts


def blocked(record, path, code, message):
    record["attention_reason"] = code
    record["recovery_block"] = message
    spot.write(path, record)
    return record


def safe_error(exc):
    # Never copy SDK messages/URLs containing request signatures into a journal.
    code = getattr(exc, "code", None)
    suffix = f" {code}" if code is not None and str(code).lstrip("-").isdigit() else ""
    return type(exc).__name__ + suffix


def recover(record, venues, path, max_loss, *, automatic=False):
    if max_loss is not None or not automatic:
        max_loss = dec(max_loss)
        if not max_loss.is_finite() or max_loss < 0:
            raise ValueError("恢复亏损上限须为非负有限数")
    if record.get("mode") not in ("open", "drill"):
        raise ValueError("恢复只支持交易所模拟盘")
    try:
        # Reconcile first. Fee/rule endpoints must not block finding an already
        # submitted recovery, even if it filled before the process crashed.
        spot.sync_orders(record, venues, path)
        if record["state"] in ("paired", "no_fill"):
            return record
        orders = list(cross_orders.entries(record))
        if any(row is None or not spot.confirmed(row) for _, _, row in orders):
            return blocked(record, path, "order_pending", "原单或恢复单尚未终结；继续查原编号，禁止重复下单")
        configured_loss, max_attempts = policy()
        if max_loss is None:
            max_loss = configured_loss
        if automatic and len(record.get("recoveries", [])) >= max_attempts:
            return blocked(record, path, "recovery_attempt_limit", "自动恢复次数已用完；核实后可用 recover 手动恢复")
        if not record.get("fee_known"):
            return blocked(record, path, "fee_unknown", "缺少成交费用依据；等待补账后计算净敞口")
        remaining = dec(record["inventory_change"])
        if remaining <= 0:
            return blocked(record, path, "nonpositive_exposure", "净敞口为零但费用未确认，或已超卖；等待补账/人工核对，禁止继续卖出")
        profiles = spot.parallel({k:v.prepare for k,v in venues.items()})
        if any(str(p["account"]) != str(record["accounts"][k]) for k,p in profiles.items()):
            return blocked(record, path, "account_mismatch", "模拟账户与原交易不一致，禁止补卖")
        record.setdefault("rates", {k:p["fees"] for k,p in profiles.items()})
        seller = record["plan"]["sell"]
        rule = profiles[seller]
        qty = (remaining/rule["step"]).to_integral_value(rounding=ROUND_FLOOR)*rule["step"]
        if qty <= 0 or qty < rule["minimum"]:
            return blocked(record, path, "recovery_minimum", "剩余敞口超容差但低于卖方最小下单量；需人工处理零头")
        if rule["balance"].get(record["asset"], dec(0)) < qty:
            return blocked(record, path, "recovery_inventory", "卖方现货库存不足；保留敞口并等待库存恢复")
        started = time.monotonic()
        book = venues[seller].book()
        if time.monotonic()-started > 4 or (book.get("ts") and not -500 <= time.time()*1000-int(book["ts"]) <= 4000):
            return blocked(record, path, "recovery_stale_book", "恢复盘口已过期；下轮重取")
        bids = book.get("bids", [])
        if not bids:
            return blocked(record, path, "recovery_depth", "恢复盘口无买盘；下轮重取")
        limit = (dec(bids[0][0])*dec("0.999")/rule["tick"]).to_integral_value(rounding=ROUND_FLOOR)*rule["tick"]
        if limit <= 0 or qty*limit < rule["min_value"]:
            return blocked(record, path, "recovery_minimum", "剩余敞口不足卖方最低成交金额；需人工处理零头")
        if sum(dec(p[1]) for p in bids if dec(p[0]) >= limit) < qty:
            return blocked(record, path, "recovery_depth", "恢复限价内深度不足；下轮重取")
        # Includes previous recovery proceeds and all known fees. Unsold dust is
        # valued at zero for this loss gate, never as a fictitious sale.
        worst = dec(record["quote_change"]) + qty*limit*(1-rule["fees"]["sell"]) - dec(record["plan"]["rebalance"])
        if worst < -max_loss:
            return blocked(record, path, "recovery_loss_limit", f"恢复预计合计损益 {worst} USDT，超出允许亏损 {max_loss} USDT")
        attempts = record.setdefault("recoveries", [])
        cid = record["id"] + "r" + str(len(attempts)+1)
        attempts.append(dict(side="sell", client_order_id=cid, qty=qty, limit=limit,
                             max_loss=max_loss, automatic=automatic,
                             at=datetime.now(timezone.utc).isoformat()))
        record.pop("recovery_block", None)
        record["attention_reason"] = "recovery_submitted"
        spot.write(path, record)
        # A timeout or crash leaves this intent in the journal. Only a confirmed
        # terminal result permits a later, differently identified attempt.
        oid = venues[seller].place("sell", spot.number(qty), spot.number(limit), cid)
        attempts[-1]["order_id"] = oid
        spot.write(path, record)
        spot.reconcile(record, venues, path)
        spot.write(path, record)
        if record["state"] == "attention":
            return blocked(record, path, "recovery_pending", "恢复单尚未配平；下轮核对其终态和剩余数量")
        return record
    except Exception as exc:
        code = safe_error(exc)
        return blocked(record, path, "recovery_error_"+code.replace(" ", "_"),
                       "恢复核对失败："+code+"；保留所有订单编号，下轮先查单")
