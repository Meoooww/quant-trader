"""Shared offline fixtures; each test owns a fresh directory and independent data."""
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch


class Case(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def patched(self, target, **kwargs):
        return self.enterContext(patch(target, **kwargs))


def order(oid, qty, quote, *, ccy="USDT", fee="0", terminal=True, fills=True):
    return dict(order=oid, qty=qty, quote=quote, terminal=terminal, fee=fee, fee_ccy=ccy,
                fills=[(str(oid)+"fill", qty, quote, ccy, fee)] if fills and D(qty) else [])


def trade(*, buy="okx", sell="binance", orders=None, **kwargs):
    return dict(id="a"*24, mode="open", source="watch", asset="BTC", state="attention",
                accounts={"okx":"o", "binance":"b"},
                plan=dict(buy=buy, sell=sell, qty=D(1), buy_limit=D(10), sell_limit=D(11), rebalance=D(0)),
                before={buy:{"USDT":10}, sell:{"BTC":1}},
                attempted=list(orders or {}), orders=orders or {},
                rates={v:{"buy":"0.001", "sell":"0.001"} for v in (buy, sell)},
                residual_tolerance_usdt="0.02", **kwargs)


def notice_service(path, names=("test",), **kwargs):
    from quant_trader.notifications.service import NotificationService
    from quant_trader.notifications.store import Store
    channels = {name: Mock() for name in names}
    for channel in channels.values():
        channel.send.return_value = "receipt"
    service = NotificationService(Store(path), channels, **kwargs)
    service.logger = Mock()
    service.report = Mock()
    return service
