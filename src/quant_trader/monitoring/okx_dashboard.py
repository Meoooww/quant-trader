"""Serve the current OKX monitor page on this Mac."""
from .http import serve
import json

from quant_trader.runtime_paths import PATHS

ADDRESS = ("127.0.0.1", 18765)
PAGE = PATHS.basis_watch / "dashboard.html"


def render(dynamic=False):
    if dynamic:
        from quant_trader.monitoring.okx_page import render_page
        state = json.loads((PATHS.basis_watch / "status.json").read_text())
        return render_page(state)
    return PAGE.read_bytes()


def serve_until_stopped(stop, log):
    while not stop.is_set():
        try:
            serve(render, ADDRESS, stop)
        except OSError as exc:
            log.warning("期现看板无法监听 %s:%d，30 秒后重试：%s", *ADDRESS, exc)
            stop.wait(30)
