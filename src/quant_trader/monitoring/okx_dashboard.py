"""Serve the current OKX monitor page on this Mac."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from quant_trader.runtime_paths import PATHS

ADDRESS = ("127.0.0.1", 18765)
PAGE = PATHS.basis_watch / "dashboard.html"


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_error(404)
            return
        try:
            body = PAGE.read_bytes()
        except OSError:
            self.send_error(503, "Dashboard unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve_until_stopped(stop, log):
    while not stop.is_set():
        try:
            with ThreadingHTTPServer(ADDRESS, Dashboard) as server:
                server.timeout = 0.5
                while not stop.is_set():
                    server.handle_request()
        except OSError as exc:
            log.warning("期现看板无法监听 %s:%d，30 秒后重试：%s", *ADDRESS, exc)
            stop.wait(30)
