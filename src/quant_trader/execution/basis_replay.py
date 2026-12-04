"""Offline acceptance scenarios. Prices and risk thresholds are fixture inputs."""
from quant_trader.execution.basis_ledger import Ledger, client_id
from quant_trader.strategies.btc_basis import DAY, dec, number

START = 1796212800000
SCENARIOS = ("normal", "low", "zero", "stale", "thin", "partial", "liquidation")


def sample():
    plan = dict(contract="BTC-USDT-FIXTURE", expiry=START+30*DAY, qty="0.10",
                btc_per_contract="0.01", spot_step="0.00001", contract_step="1",
                spot_min="0.00001", contract_min="1", capital="8000", margin="1500",
                reserve="500", cost="12", rate="0.0365", fx="1", warn_ratio="1.5",
                max_age_ms=3000, max_skew_ms=500, maintenance_rate="0.01",
                rules_source="TRD §2 offline linear cash fixture", rules_asof=START)
    spot = dict(ts=START, asks=[["59990","0.05"],["60010","0.05"]])
    future = dict(ts=START, bids=[["60610","5"],["60590","5"]])
    return plan, spot, future


def replay(ledger, scenario, trade=None):
    trade = trade or "sample-" + scenario
    plan, spot, future = sample()
    if scenario in ("low", "zero"):
        future["bids"] = [["60200" if scenario == "low" else "60360", "10"]]
    elif scenario == "thin":
        future["bids"] = [["60600", "9"]]
    elif scenario == "stale":
        future["ts"] -= 501
    elif scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    decision = ledger.decide(trade, "REPLAY/"+trade, plan, spot, future, START)
    if decision["reason"]:
        return ledger.inspect(trade)
    spot_id, future_id = (client_id(trade, leg) for leg in ("spot","future"))

    def fill(oid, key, qty, price, fee, ts):
        ledger.record(trade, key, "fill", ts, oid=oid, qty=qty, px=price,
                      fee=fee, fee_ccy="USDT", exchange_trade_id=key)

    fill(spot_id, "spot-1", "0.10", "60000", "3", START)
    if scenario == "partial":
        fill(future_id, "future-1", "6", "60600", "1.8", START+20)
        ledger.record(trade, "reject", "status", START+50, oid=future_id, status="rejected",
                      reason="样例：剩余4张被拒")
        ledger = Ledger(ledger.path)  # Resume with no in-memory execution state.
        fill(future_id, "future-1", "6", "60600", "1.8", START+20)
        ledger.record(trade, "checked", "reconcile", START+200, pending=[],
                      spot_btc="0.10", short_contracts="6", source="paper")
        oid = client_id(trade, "manual")
        ledger.record(trade, "manual", "order", START+250, oid=oid, leg="spot",
                      side="sell", qty="0.04", source="manual", reason="核对余单后减仓")
        fill(oid, "spot-2", "0.04", "59950", "1.2", START+400)
    else:
        fill(future_id, "future-1", "10", "60600", "3", START)
        if scenario == "liquidation":
            # Paper-only isolated margin: entry collateral plus floating short PnL.
            for index, px in enumerate(("74900","74950","75200"), 1):
                state = ledger.state(trade)
                if not state.short:  # deterministic on repeated replay
                    break
                mark = dec(px)
                equity = state.margin + state.short_cost - state.short * mark
                maintenance = state.short * mark * dec(plan["maintenance_rate"])
                ledger.record(trade, "mark"+px, "mark", START+index*1000,
                              px=px, spot_px=px, equity=number(equity), maintenance=number(maintenance),
                              warning_gap=number(max(dec(0), maintenance*dec(plan["warn_ratio"])-equity)),
                              maintenance_gap=number(max(dec(0),maintenance-equity)))
                if equity <= maintenance:
                    ledger.record(trade, "forced", "liquidation", START+index*1000,
                                  px=px, fee="4", source="fixture: mark-price close")
                    break
        else:
            end = plan["expiry"]
            ledger.record(trade, "delivery", "delivery", end, px="62500", fee="2")
            oid = client_id(trade, "expiry-sale")
            ledger.record(trade, "sale", "order", end, oid=oid, leg="spot", side="sell",
                          qty="0.10", source="settlement")
            fill(oid, "spot-sale", "0.10", "62480", "4", end)
            ledger.record(trade, "closed", "close", end, fx="1", fx_source="fixture")
    return ledger.inspect(trade)
