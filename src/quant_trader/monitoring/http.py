"""Common local HTTP transport; history reads never start a trading service."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit

from .performance import PerformanceService
from .performance_page import render as render_performance


def serve(render, address, stop=None, collector=None):
    """Serve a read-only page; only an explicit collector starts background work."""
    stop = stop or Event()
    class Handler(DashboardHandler):
        page = staticmethod(render)
    with ThreadingHTTPServer(address, Handler) as server:
        server.timeout = 0.5
        worker = Thread(target=collector, args=(stop,), daemon=True) if collector else None
        if worker:
            worker.start()
        try:
            while not stop.is_set():
                server.handle_request()
        finally:
            if worker:
                stop.set()
                worker.join(timeout=10)


class DashboardHandler(BaseHTTPRequestHandler):
    def page(self):
        raise NotImplementedError

    def do_GET(self):
        route = urlsplit(self.path)
        params = parse_qs(route.query)
        try:
            content_type = "text/html; charset=utf-8"
            strategy = params.get("strategy", [None])[0]
            if route.path == "/":
                body = self.page()
                if body is None:
                    raise ValueError("尚无看板数据")
            elif route.path == "/performance":
                body = render_performance(strategy)
            elif route.path in ("/api/strategies", "/api/performance"):
                service = PerformanceService()
                if route.path == "/api/strategies":
                    data = service.strategies()
                else:
                    if not strategy:
                        self.send_error(400, "strategy is required")
                        return
                    try:
                        bounds = {key: int(params[key][0]) for key in ("start", "end") if key in params}
                        if any(v < 0 for v in bounds.values()) or bounds.get("start", 0) > bounds.get("end", float("inf")):
                            raise ValueError
                    except ValueError:
                        self.send_error(400, "invalid time range")
                        return
                    data = service.history(strategy, **bounds)
                body = json.dumps(data, ensure_ascii=False)
                content_type = "application/json; charset=utf-8"
            else:
                self.send_error(404)
                return
            body = body.encode("utf-8") if isinstance(body, str) else body
        except KeyError:
            self.send_error(404, "Strategy or data not found")
            return
        except (OSError, ValueError, sqlite3.Error):
            self.send_error(503, "Dashboard data unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        if str(code) != "200":
            super().log_request(code, size)
