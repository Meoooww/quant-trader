import argparse
from scripts.runtime_log import setup, attach
setup()

from vnpy.event import EventEngine
from vnpy.trader.constant import Currency
from vnpy.trader.engine import MainEngine
from vnpy.trader.ui import create_qapp, MainWindow

def add_longbridge(main_engine):
    from vnpy_longbridge import LongBridgeGateway

    gw = main_engine.add_gateway(LongBridgeGateway)
    if isinstance(gw, LongBridgeGateway):
        lb_gw: LongBridgeGateway = gw
        lb_gw.currency = Currency.USD
        lb_gw.main_engine = main_engine

        def subscribe():
            lb_gw.subscribe_symbols(["SPY.US", "QQQ.US", "NVDA.US"])
            lb_gw.load_contract(["NVDA.US", "ARM.US"])

        lb_gw.after_connect = subscribe

def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--nvda-paper", action="store_true", help="Load the NVDA paper gateway and CTA panel")
    modes.add_argument("--preview", action="store_true", help="Open the UI without broker gateways")
    args = parser.parse_args()

    if args.nvda_paper:
        from vnpy.trader.database import get_database
        try:
            get_database()
        except ModuleNotFoundError as exc:
            raise SystemExit("CTA 数据库依赖缺失，请按 scripts/readme.md 安装 vnpy_sqlite") from exc

    qapp = create_qapp()
    event_engine = EventEngine()
    attach(event_engine)
    main_engine = MainEngine(event_engine)
    if args.nvda_paper:
        from fcntl import LOCK_EX, LOCK_NB, flock
        from vnpy.trader.utility import get_file_path
        from vnpy_ctastrategy import CtaStrategyApp
        from scripts.nvda_paper_gateway import NvdaPaperGateway
        from strategies.nvda_opening_range import NvdaOpeningRangeStrategy

        # Keep the file descriptor open for the lifetime of this window.
        lock = get_file_path("nvda_orb.lock").open("a")
        try:
            flock(lock, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            main_engine.close()
            raise SystemExit("NVDA 模拟策略窗口已打开")
        main_engine.add_gateway(NvdaPaperGateway)
        cta = main_engine.add_app(CtaStrategyApp)
        cta.classes[NvdaOpeningRangeStrategy.__name__] = NvdaOpeningRangeStrategy
    elif not args.preview:
        add_longbridge(main_engine)

    main_window = MainWindow(main_engine, event_engine)
    main_window.showNormal()

    qapp.exec()


if __name__ == "__main__":
    main()
