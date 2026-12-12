"""Read-only OpenD access. No trade context, subscriptions or order methods."""
import os
from quant_trader.settings import API_CONFIG, section


class OpenDQueryError(RuntimeError):
    pass


class OpenD:
    def __init__(self, context_factory=None, config=API_CONFIG):
        self.context_factory = context_factory
        self.config = config
        self.context = None

    def _connect(self):
        if self.context is None:
            factory = self.context_factory
            if factory is None:
                # Lazy import keeps offline previews and tests independent of
                # the SDK's threads and per-user log files.
                from futu import OpenQuoteContext
                factory = OpenQuoteContext
            config = section("opend", self.config)
            context = factory(host=os.environ.get("FUTU_HOST", config.get("host", "127.0.0.1")),
                              port=int(os.environ.get("FUTU_PORT", config.get("port", 11111))),
                              is_async_connect=True)
            context.set_sync_query_connect_timeout(4)
            self.context = context
        return self.context

    def query(self, method, *args, **kwargs):
        # The SDK otherwise retries connection forever in its constructor.
        # Async connection + finite query-connect timeout bounds an offline OpenD.
        ret, data = getattr(self._connect(), method)(*args, **kwargs)
        if ret != 0:
            raise OpenDQueryError(f"{method}: {str(data)[:300]}")
        return data.to_dict("records") if hasattr(data, "to_dict") else data

    def ipos(self, market):
        return self.query("get_ipo_list", market)

    def snapshot(self, code):
        return self.query("get_market_snapshot", [code])

    def close(self):
        if self.context is not None:
            self.context.close()
            self.context = None
