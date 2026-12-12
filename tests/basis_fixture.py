"""Offline acceptance scenarios. Prices and risk thresholds are fixture inputs."""
from quant_trader.execution.basis_ledger import client_id
from quant_trader.strategies.btc_basis import DAY

START = 1796212800000


def sample():
    plan = dict(contract="BTC-USDT-FIXTURE", expiry=START+30*DAY, qty="0.10",
                btc_per_contract="0.01", spot_step="0.00001", contract_step="1", spot="BTC-USDT", budget_usd="8000",
                spot_min="0.00001", contract_min="1", capital="8000", margin="1500",
                reserve="500", cost="12", rate="0.0365", fx="1", warn_ratio="1.5",
                max_age_ms=3000, max_skew_ms=500, maintenance_rate="0.01",
                rules_source="TRD §2 offline linear cash fixture", rules_asof=START)
    spot = dict(ts=START, asks=[["59990","0.05"],["60010","0.05"]])
    future = dict(ts=START, bids=[["60610","5"],["60590","5"]])
    return plan, spot, future


def replay(ledger, scenario="normal"):
    """A settled pair with actual fees; repeated calls must be idempotent."""
    trade = "sample-" + scenario
    plan, spot, future = sample()
    ledger.decide(trade, "REPLAY/" + trade, plan, spot, future, START)
    for leg, qty, price in (("spot", "0.10", "60000"), ("future", "10", "60600")):
        ledger.record(trade, leg + "-1", "fill", START, oid=client_id(trade, leg),
                      qty=qty, px=price, fee="3", fee_ccy="USDT")
    end = plan["expiry"]
    ledger.record(trade, "delivery", "delivery", end, px="62500", fee="2")
    oid = client_id(trade, "expiry-sale")
    ledger.record(trade, "sale", "order", end, oid=oid, leg="spot", side="sell",
                  qty="0.10", source="settlement")
    ledger.record(trade, "spot-sale", "fill", end, oid=oid, qty="0.10", px="62480",
                  fee="4", fee_ccy="USDT")
    ledger.record(trade, "closed", "close", end, fx="1", fx_source="fixture")
    return ledger.inspect(trade)
