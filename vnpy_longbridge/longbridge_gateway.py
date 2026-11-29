"""
LongBridge (LongPort OpenAPI) gateway for VeighNa 4.x.

Derived from BrokerQL/vnpy_longbridge (Apache-2.0), ported to longport SDK >= 5.0.

Main changes vs. upstream:
* Config built with ``Config.from_apikey`` (the old ``Config(...)`` constructor was removed in SDK 5).
* Credentials come from the connect dialog, falling back to vt_setting.json and LONGPORT_* env vars.
* Paper trading switch (``enable_papertrading``): the server rejects real-money tokens in paper mode.
* ``send_order`` follows the VeighNa contract: pushes ``OrderData`` and returns ``vt_orderid``.
* Order/trade updates via the private push topic instead of polling every second.
* Depth is taken from the depth push instead of a blocking REST call per quote.
* No global monkeypatching of VeighNa UI widgets.
"""
import os
from copy import copy
from datetime import date, datetime
from decimal import Decimal
from threading import Lock
from typing import Any

from longport.openapi import (
    AdjustType,
    Candlestick,
    Config,
    OrderSide,
    OrderType as LbOrderType,
    OutsideRTH,
    Period,
    PushDepth,
    PushOrderChanged,
    PushQuote,
    QuoteContext,
    SubType,
    TimeInForceType,
    TopicType,
    TradeContext,
)

from vnpy.event import EVENT_TIMER, Event, EventEngine
from vnpy.trader.constant import Direction, Exchange, Interval, OrderType, Product, Status
from vnpy.trader.gateway import BaseGateway
from vnpy.trader.object import (
    AccountData,
    BarData,
    CancelRequest,
    ContractData,
    HistoryRequest,
    OrderData,
    OrderRequest,
    PositionData,
    SubscribeRequest,
    TickData,
    TradeData,
)
from vnpy.trader.setting import SETTINGS


# VeighNa exchange <-> LongPort market suffix
MARKET_VT2LB: dict[Exchange, str] = {
    Exchange.SMART: "US",
    Exchange.SEHK: "HK",
    Exchange.SSE: "SH",
    Exchange.SZSE: "SZ",
}
MARKET_LB2VT: dict[str, Exchange] = {v: k for k, v in MARKET_VT2LB.items()}

# Minimum price tick per market. HK uses a price-dependent tick table, 0.001 is the finest step.
PRICETICK: dict[str, float] = {"US": 0.01, "HK": 0.001, "SH": 0.01, "SZ": 0.01}

INTERVAL_VT2LB: dict[Interval, Any] = {
    Interval.MINUTE: Period.Min_1,
    Interval.HOUR: Period.Min_60,
    Interval.DAILY: Period.Day,
    Interval.WEEKLY: Period.Week,
}

# SDK enums are unhashable, so maps are keyed by member name.
STATUS_LB2VT: dict[str, Status] = {
    "NotReported": Status.SUBMITTING,
    "ReplacedNotReported": Status.SUBMITTING,
    "ProtectedNotReported": Status.SUBMITTING,
    "VarietiesNotReported": Status.SUBMITTING,
    "DelayedNotReported": Status.SUBMITTING,
    "WaitToNew": Status.SUBMITTING,
    "New": Status.NOTTRADED,
    "WaitToReplace": Status.NOTTRADED,
    "PendingReplace": Status.NOTTRADED,
    "Replaced": Status.NOTTRADED,
    "PartialFilled": Status.PARTTRADED,
    "Filled": Status.ALLTRADED,
    "WaitToCancel": Status.NOTTRADED,
    "PendingCancel": Status.NOTTRADED,
    "Rejected": Status.REJECTED,
    "Canceled": Status.CANCELLED,
    "Expired": Status.CANCELLED,
    "PartialWithdrawal": Status.CANCELLED,
}

ORDER_TYPE_LB2VT: dict[str, OrderType] = {
    "LO": OrderType.LIMIT,
    "ELO": OrderType.LIMIT,
    "AO": OrderType.LIMIT,
    "ALO": OrderType.LIMIT,
    "ODD": OrderType.LIMIT,
    "SLO": OrderType.LIMIT,
    "MO": OrderType.MARKET,
    "LIT": OrderType.STOP,
    "MIT": OrderType.STOP,
    "TSLPAMT": OrderType.STOP,
    "TSLPPCT": OrderType.STOP,
    "TSMAMT": OrderType.STOP,
    "TSMPCT": OrderType.STOP,
}

ORDER_TYPE_VT2LB: dict[OrderType, Any] = {
    OrderType.LIMIT: LbOrderType.LO,
    OrderType.MARKET: LbOrderType.MO,
    OrderType.STOP: LbOrderType.MIT,     # market-if-touched, req.price is the trigger price
}

YES_VALUES = {"1", "true", "yes", "y", "是"}


class _SharedContext:
    """Quote context shared between gateway and datafeed (one websocket is enough)."""

    quote_ctx: QuoteContext | None = None


SHARED_CONTEXT = _SharedContext()


def enum_name(value: Any) -> str:
    """'OrderStatus.Filled' -> 'Filled'"""
    return str(value).rsplit(".", 1)[-1]


def to_aware(dt: datetime | None) -> datetime:
    """SDK returns naive local datetimes, VeighNa works with tz-aware ones."""
    if dt is None:
        return datetime.now().astimezone()
    if dt.tzinfo is None:
        return dt.astimezone()
    return dt


def to_decimal_qty(volume: float) -> Decimal:
    if float(volume).is_integer():
        return Decimal(int(volume))
    return Decimal(str(volume))


def convert_symbol_lb2vt(code: str) -> tuple[str, Exchange]:
    symbol, _, market = code.rpartition(".")
    return symbol, MARKET_LB2VT[market]


def convert_symbol_vt2lb(symbol: str, exchange: Exchange) -> str:
    return f"{symbol}.{MARKET_VT2LB[exchange]}"


def build_config(setting: dict | None = None) -> tuple[Config, bool]:
    """
    Build SDK config. Lookup order for each field:
    connect dialog setting -> vt_setting.json (longbridge.*) -> environment variable (LONGPORT_*).
    """
    setting = setting or {}

    def pick(field: str, settings_key: str, env_key: str) -> str:
        for value in (setting.get(field), SETTINGS.get(f"longbridge.{settings_key}"), os.environ.get(env_key)):
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    app_key: str = pick("App Key", "app_key", "LONGPORT_APP_KEY")
    app_secret: str = pick("App Secret", "app_secret", "LONGPORT_APP_SECRET")
    access_token: str = pick("Access Token", "access_token", "LONGPORT_ACCESS_TOKEN")
    paper: bool = pick("模拟盘", "papertrading", "LONGPORT_PAPERTRADING").lower() in YES_VALUES

    if not (app_key and app_secret and access_token):
        raise ValueError("缺少长桥 App Key / App Secret / Access Token")

    urls: dict[str, str] = {}
    for key in ("http_url", "quote_ws_url", "trade_ws_url"):
        value = pick("", key, f"LONGPORT_{key.upper()}")
        if value:
            urls[key] = value

    config = Config.from_apikey(
        app_key,
        app_secret,
        access_token,
        enable_print_quote_packages=False,
        enable_papertrading=paper,
        **urls,
    )
    return config, paper


def convert_candlestick_bar(candle: Candlestick, req: HistoryRequest, gateway_name: str) -> BarData:
    return BarData(
        symbol=req.symbol,
        exchange=req.exchange,
        datetime=to_aware(candle.timestamp),
        interval=req.interval,
        open_price=float(candle.open),
        high_price=float(candle.high),
        low_price=float(candle.low),
        close_price=float(candle.close),
        volume=float(candle.volume),
        turnover=float(candle.turnover),
        gateway_name=gateway_name,
    )


def query_bars(quote_ctx: QuoteContext, req: HistoryRequest, gateway_name: str) -> list[BarData]:
    """Forward-adjusted history bars within [req.start, req.end]."""
    period = INTERVAL_VT2LB.get(req.interval) if req.interval else None
    if period is None:
        return []

    start: datetime = to_aware(req.start)
    end: datetime = to_aware(req.end) if req.end else datetime.now().astimezone()

    candles = quote_ctx.history_candlesticks_by_date(
        convert_symbol_vt2lb(req.symbol, req.exchange),
        period,
        AdjustType.ForwardAdjust,
        start.date(),
        end.date(),
    )

    bars: list[BarData] = []
    for candle in candles:
        bar = convert_candlestick_bar(candle, req, gateway_name)
        if start <= bar.datetime <= end:
            bars.append(bar)
    return bars


class LongBridgeGateway(BaseGateway):
    """VeighNa gateway for LongBridge securities (US / HK / A-share via Stock Connect)."""

    default_name: str = "LONGBRIDGE"

    default_setting: dict = {
        "App Key": "",
        "App Secret": "",
        "Access Token": "",
        "模拟盘": ["是", "否"],
        "账户币种": ["USD", "HKD"],
    }

    exchanges: list[Exchange] = list(MARKET_VT2LB)

    query_interval: int = 5     # seconds between account/position polls

    def __init__(self, event_engine: EventEngine, gateway_name: str) -> None:
        super().__init__(event_engine, gateway_name)

        self.quote_ctx: QuoteContext | None = None
        self.trade_ctx: TradeContext | None = None
        self.paper: bool = True
        self.currency: str = "USD"

        self.lock: Lock = Lock()
        self.contracts: dict[str, ContractData] = {}    # key: LongPort symbol, e.g. AAPL.US
        self.subscribed: set[str] = set()
        self.ticks: dict[str, TickData] = {}
        self.orders: dict[str, OrderData] = {}
        self.order_traded: dict[str, float] = {}        # orderid -> executed quantity already reported
        self.positions: dict[str, PositionData] = {}

        self.reject_count: int = 0
        self.timer_count: int = 0
        self.query_funcs: list = [self.query_account, self.query_position]

    # ------------------------------------------------------------------ connection

    def connect(self, setting: dict) -> None:
        if self.trade_ctx is not None:
            self.write_log("长桥接口已连接，忽略重复连接")
            return

        currency = setting.get("账户币种", "USD")
        self.currency = currency if isinstance(currency, str) and currency else "USD"

        try:
            config, self.paper = build_config(setting)
            self.quote_ctx = QuoteContext(config)
            self.trade_ctx = TradeContext(config)
        except Exception as ex:
            self.quote_ctx = None
            self.trade_ctx = None
            self.write_log(f"长桥接口连接失败：{ex}")
            return

        SHARED_CONTEXT.quote_ctx = self.quote_ctx

        self.quote_ctx.set_on_quote(self.on_lb_quote)
        self.quote_ctx.set_on_depth(self.on_lb_depth)
        self.trade_ctx.set_on_order_changed(self.on_lb_order_changed)
        self.trade_ctx.subscribe([TopicType.Private])

        self.write_log(f"长桥接口连接成功（{'模拟盘' if self.paper else '实盘'}）")

        for func in (self.query_account, self.query_position, self.query_order, self.query_trade):
            self.safe_call(func)

        self.event_engine.register(EVENT_TIMER, self.process_timer_event)

    def close(self) -> None:
        if self.trade_ctx is None:
            return
        self.event_engine.unregister(EVENT_TIMER, self.process_timer_event)
        if SHARED_CONTEXT.quote_ctx is self.quote_ctx:
            SHARED_CONTEXT.quote_ctx = None
        self.quote_ctx = None
        self.trade_ctx = None

    def safe_call(self, func, *args: Any) -> Any:
        try:
            return func(*args)
        except Exception as ex:
            self.write_log(f"{getattr(func, '__name__', func)} 调用失败：{ex}")
            return None

    def process_timer_event(self, event: Event) -> None:
        self.timer_count += 1
        if self.timer_count < self.query_interval:
            return
        self.timer_count = 0

        func = self.query_funcs.pop(0)
        self.query_funcs.append(func)
        self.safe_call(func)

    # ------------------------------------------------------------------ market data

    def load_contracts(self, symbols: list[str]) -> None:
        """Query static info and push ContractData for LongPort symbols not loaded yet."""
        missing = [s for s in symbols if s not in self.contracts and s.rpartition(".")[2] in MARKET_LB2VT]
        if not missing or self.quote_ctx is None:
            return

        for info in self.quote_ctx.static_info(missing):
            symbol, exchange = convert_symbol_lb2vt(info.symbol)
            market = MARKET_VT2LB[exchange]
            contract = ContractData(
                symbol=symbol,
                exchange=exchange,
                name=info.name_cn or info.name_en,
                product=Product.EQUITY,
                size=1,
                pricetick=PRICETICK[market],
                min_volume=float(info.lot_size or 1),
                net_position=True,
                history_data=True,
                gateway_name=self.gateway_name,
            )
            self.contracts[info.symbol] = contract
            self.on_contract(contract)

    def subscribe(self, req: SubscribeRequest) -> None:
        if self.quote_ctx is None:
            self.write_log("订阅失败：长桥接口未连接")
            return
        if req.exchange not in MARKET_VT2LB:
            self.write_log(f"订阅失败：不支持的交易所 {req.exchange}")
            return

        symbol = convert_symbol_vt2lb(req.symbol, req.exchange)
        if symbol in self.subscribed:
            return

        try:
            self.load_contracts([symbol])
            self.quote_ctx.subscribe([symbol], [SubType.Quote, SubType.Depth])
        except Exception as ex:
            self.write_log(f"订阅 {symbol} 失败：{ex}")
            return
        self.subscribed.add(symbol)

    def subscribe_symbols(self, symbols: list[str]) -> None:
        """Convenience helper: subscribe with LongPort codes like ['AAPL.US', '700.HK']."""
        for code in symbols:
            symbol, exchange = convert_symbol_lb2vt(code)
            self.subscribe(SubscribeRequest(symbol=symbol, exchange=exchange))

    def get_tick(self, lb_symbol: str) -> TickData | None:
        tick = self.ticks.get(lb_symbol)
        if tick is None:
            try:
                symbol, exchange = convert_symbol_lb2vt(lb_symbol)
            except KeyError:
                return None
            contract = self.contracts.get(lb_symbol)
            tick = TickData(
                symbol=symbol,
                exchange=exchange,
                name=contract.name if contract else "",
                datetime=datetime.now().astimezone(),
                gateway_name=self.gateway_name,
            )
            self.ticks[lb_symbol] = tick
        return tick

    def on_lb_quote(self, symbol: str, quote: PushQuote) -> None:
        if quote.last_done is None or quote.last_done <= 0:
            return
        with self.lock:
            tick = self.get_tick(symbol)
            if tick is None:
                return
            tick.datetime = to_aware(quote.timestamp)
            tick.last_price = float(quote.last_done)
            tick.last_volume = float(quote.current_volume)
            tick.open_price = float(quote.open)
            tick.high_price = float(quote.high)
            tick.low_price = float(quote.low)
            tick.volume = float(quote.volume)
            tick.turnover = float(quote.turnover)
            snapshot = copy(tick)
        self.on_tick(snapshot)

    def on_lb_depth(self, symbol: str, depth: PushDepth) -> None:
        with self.lock:
            tick = self.get_tick(symbol)
            if tick is None:
                return
            for side, levels in (("bid", depth.bids), ("ask", depth.asks)):
                for level in levels:
                    if 1 <= level.position <= 5:
                        setattr(tick, f"{side}_price_{level.position}", float(level.price or 0))
                        setattr(tick, f"{side}_volume_{level.position}", float(level.volume))
            if not tick.last_price:
                return
            snapshot = copy(tick)
        self.on_tick(snapshot)

    def query_history(self, req: HistoryRequest) -> list[BarData]:
        if self.quote_ctx is None:
            return []
        try:
            return query_bars(self.quote_ctx, req, self.gateway_name)
        except Exception as ex:
            self.write_log(f"查询历史数据失败：{ex}")
            return []

    # ------------------------------------------------------------------ trading

    def reject_order(self, req: OrderRequest, reason: str) -> str:
        self.reject_count += 1
        order = req.create_order_data(f"REJECT{self.reject_count}", self.gateway_name)
        order.status = Status.REJECTED
        order.datetime = datetime.now().astimezone()
        self.on_order(order)
        self.write_log(f"委托被拒绝 {req.vt_symbol}：{reason}")
        return order.vt_orderid

    def send_order(self, req: OrderRequest) -> str:
        if self.trade_ctx is None:
            return self.reject_order(req, "长桥接口未连接")
        if req.exchange not in MARKET_VT2LB:
            return self.reject_order(req, f"不支持的交易所 {req.exchange}")
        lb_type = ORDER_TYPE_VT2LB.get(req.type)
        if lb_type is None:
            return self.reject_order(req, f"不支持的委托类型 {req.type.value}")

        symbol = convert_symbol_vt2lb(req.symbol, req.exchange)
        kwargs: dict[str, Any] = {
            "symbol": symbol,
            "order_type": lb_type,
            "side": OrderSide.Buy if req.direction == Direction.LONG else OrderSide.Sell,
            "submitted_quantity": to_decimal_qty(req.volume),
            "time_in_force": TimeInForceType.Day,
        }
        if req.type == OrderType.LIMIT:
            kwargs["submitted_price"] = Decimal(str(req.price))
        elif req.type == OrderType.STOP:
            kwargs["trigger_price"] = Decimal(str(req.price))
        if req.exchange == Exchange.SMART:
            kwargs["outside_rth"] = OutsideRTH.RTHOnly
        if req.reference:
            kwargs["remark"] = req.reference[:64]

        try:
            resp = self.trade_ctx.submit_order(**kwargs)
        except Exception as ex:
            return self.reject_order(req, str(ex))

        order = req.create_order_data(resp.order_id, self.gateway_name)
        order.status = Status.SUBMITTING
        order.datetime = datetime.now().astimezone()

        with self.lock:
            # The order push may arrive before submit_order returns; never overwrite a newer state.
            already_pushed = order.orderid in self.orders
            if not already_pushed:
                self.orders[order.orderid] = order
        if not already_pushed:
            self.on_order(copy(order))

        return order.vt_orderid

    def cancel_order(self, req: CancelRequest) -> None:
        if self.trade_ctx is None or req.orderid.startswith("REJECT"):
            return
        try:
            self.trade_ctx.cancel_order(req.orderid)
        except Exception as ex:
            self.write_log(f"撤单失败 {req.orderid}：{ex}")

    def on_lb_order_changed(self, push: PushOrderChanged) -> None:
        try:
            symbol, exchange = convert_symbol_lb2vt(push.symbol)
        except KeyError:
            return

        status = STATUS_LB2VT.get(enum_name(push.status), Status.SUBMITTING)
        direction = Direction.LONG if enum_name(push.side) == "Buy" else Direction.SHORT
        executed = float(push.executed_quantity or 0)
        dt = to_aware(push.updated_at or push.submitted_at)

        with self.lock:
            prev_order = self.orders.get(push.order_id)
            order = OrderData(
                symbol=symbol,
                exchange=exchange,
                orderid=push.order_id,
                type=ORDER_TYPE_LB2VT.get(enum_name(push.order_type), OrderType.LIMIT),
                direction=direction,
                price=float(push.submitted_price or 0),
                volume=float(push.submitted_quantity),
                traded=executed,
                status=status,
                datetime=dt,
                reference=prev_order.reference if prev_order else "",
                gateway_name=self.gateway_name,
            )
            self.orders[push.order_id] = order

            prev_traded = self.order_traded.get(push.order_id, 0.0)
            delta = executed - prev_traded
            if delta > 0:
                self.order_traded[push.order_id] = executed

        self.on_order(copy(order))

        if delta > 0:
            price = push.last_price if push.last_price is not None else push.executed_price
            trade = TradeData(
                symbol=symbol,
                exchange=exchange,
                orderid=push.order_id,
                tradeid=f"{push.order_id}-{executed:g}",
                direction=direction,
                price=float(price or 0),
                volume=delta,
                datetime=dt,
                gateway_name=self.gateway_name,
            )
            self.on_trade(trade)

        if status == Status.REJECTED and push.msg:
            self.write_log(f"委托 {push.order_id} 被拒绝：{push.msg}")

    # ------------------------------------------------------------------ queries

    def query_account(self) -> None:
        if self.trade_ctx is None:
            return
        for balance in self.trade_ctx.account_balance(self.currency):
            frozen = sum(
                (ci.frozen_cash for ci in balance.cash_infos if ci.currency == balance.currency),
                Decimal(0),
            )
            account = AccountData(
                accountid=balance.currency,
                balance=float(balance.net_assets),
                frozen=float(frozen),
                gateway_name=self.gateway_name,
            )
            self.on_account(account)

    def query_position(self) -> None:
        if self.trade_ctx is None:
            return

        seen: set[str] = set()
        for channel in self.trade_ctx.stock_positions().channels:
            for stock in channel.positions:
                if stock.symbol.rpartition(".")[2] not in MARKET_LB2VT:
                    continue
                symbol, exchange = convert_symbol_lb2vt(stock.symbol)
                volume = float(stock.quantity)
                cost = float(stock.cost_price)

                tick = self.ticks.get(stock.symbol)
                pnl = (tick.last_price - cost) * volume if tick and tick.last_price else 0.0

                position = PositionData(
                    symbol=symbol,
                    exchange=exchange,
                    direction=Direction.NET,
                    volume=volume,
                    frozen=volume - float(stock.available_quantity),
                    price=cost,
                    pnl=round(pnl, 2),
                    yd_volume=float(stock.init_quantity) if stock.init_quantity is not None else 0.0,
                    gateway_name=self.gateway_name,
                )
                self.positions[position.vt_positionid] = position
                seen.add(position.vt_positionid)
                self.on_position(position)

        # Positions closed since last query: push them with zero volume.
        for vt_positionid in list(self.positions):
            if vt_positionid not in seen:
                position = self.positions.pop(vt_positionid)
                position.volume = 0
                position.frozen = 0
                position.pnl = 0
                self.on_position(position)

    def query_order(self) -> None:
        if self.trade_ctx is None:
            return
        for lb_order in self.trade_ctx.today_orders():
            try:
                symbol, exchange = convert_symbol_lb2vt(lb_order.symbol)
            except KeyError:
                continue
            order = OrderData(
                symbol=symbol,
                exchange=exchange,
                orderid=lb_order.order_id,
                type=ORDER_TYPE_LB2VT.get(enum_name(lb_order.order_type), OrderType.LIMIT),
                direction=Direction.LONG if enum_name(lb_order.side) == "Buy" else Direction.SHORT,
                price=float(lb_order.price or 0),
                volume=float(lb_order.quantity),
                traded=float(lb_order.executed_quantity or 0),
                status=STATUS_LB2VT.get(enum_name(lb_order.status), Status.SUBMITTING),
                datetime=to_aware(lb_order.submitted_at),
                gateway_name=self.gateway_name,
            )
            with self.lock:
                self.orders[order.orderid] = order
                self.order_traded[order.orderid] = order.traded
            self.on_order(copy(order))

    def query_trade(self) -> None:
        if self.trade_ctx is None:
            return
        for execution in self.trade_ctx.today_executions():
            try:
                symbol, exchange = convert_symbol_lb2vt(execution.symbol)
            except KeyError:
                continue

            side = enum_name(execution.side)
            if side == "Buy":
                direction = Direction.LONG
            elif side == "Sell":
                direction = Direction.SHORT
            else:   # US accounts may return Unknown, fall back to the order
                order = self.orders.get(execution.order_id)
                direction = order.direction if order else Direction.NET

            trade = TradeData(
                symbol=symbol,
                exchange=exchange,
                orderid=execution.order_id,
                tradeid=execution.trade_id,
                direction=direction,
                price=float(execution.price),
                volume=float(execution.quantity),
                datetime=to_aware(execution.trade_done_at),
                gateway_name=self.gateway_name,
            )
            self.on_trade(trade)


__all__ = [
    "LongBridgeGateway",
    "build_config",
    "query_bars",
    "convert_symbol_lb2vt",
    "convert_symbol_vt2lb",
    "SHARED_CONTEXT",
    "date",
]
