"""Per-session HTTP routing. Discovery never sends or retries a business request."""
import re
import subprocess
from threading import Lock
from time import monotonic
from urllib import request
from urllib.parse import urlsplit

import requests

from quant_trader.settings import API_CONFIG, section, table


def _validate(proxy):
    if not isinstance(proxy, str):
        raise ValueError
    url = urlsplit(proxy)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.path not in {"", "/"}
            or url.query or url.fragment or url.port == 0):
        raise ValueError
    return proxy


def load_proxy(name, config=API_CONFIG):
    defaults = table(section("network", config), {"proxy"}, "api.toml network")
    settings = section(name, config)
    if "proxy" not in settings:
        name, settings = "network", defaults
    if "proxy" not in settings:
        return None  # Legacy configurations without either setting.
    proxy = settings["proxy"]
    if proxy in ("auto", ""):
        return proxy
    try:
        return _validate(proxy)
    except ValueError:
        raise ValueError(f"api.toml {name}.proxy 必须是 auto、HTTP 代理地址或空字符串") from None


def _system_proxies():
    # urllib.getproxies() prefers shell variables over macOS SystemConfiguration.
    read = getattr(request, "getproxies_macosx_sysconf", None) or getattr(request, "getproxies_registry", None)
    if read:
        for scheme, value in sorted(read().items(), key=lambda item: item[0] != "https"):
            if scheme in ("https", "http"):
                try:
                    yield _validate(value)
                except ValueError:
                    continue


def _local_proxies():
    # Only loopback listeners of known clients, never arbitrary open ports.
    clients = ("MacPacketTunnel", "Shadowrocket", "clash", "Clash", "mihomo", "ikuu", "iKuuu")
    cmd = ["lsof", "-nP", "-l", "+c", "0", "-a", "-iTCP", "-sTCP:LISTEN"]
    for client in clients:
        cmd.extend(["-c", client])
    try:
        # lsof can return 1 when only some of the specified clients are running.
        result = subprocess.run([*cmd, "-Fpcn"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"n(127\.0\.0\.1|\[::1\]|\*):(\d+)", line)
        if match:
            host, port = match.groups()
            yield f"http://{'127.0.0.1' if host == '*' else host}:{port}"


def _usable(proxy, host):
    # A verified HTTPS connection distinguishes a proxy from a client's control port.
    # No path, query, credentials, cookies or headers from the original request.
    with http_session(proxy) as probe:
        try:
            probe.head(f"https://{host}/", timeout=2, allow_redirects=False)
            return True
        except requests.RequestException:
            return False


class _AutoProxy:
    def __init__(self):
        self.lock = Lock()
        self.current = None
        self.refresh_at = 0

    def resolve(self, host):
        with self.lock:
            if monotonic() >= self.refresh_at:
                seen = set()
                for source in (_system_proxies, _local_proxies):
                    for proxy in source():
                        if proxy in seen:
                            continue
                        seen.add(proxy)
                        if proxy == self.current or _usable(proxy, host):
                            self.current = proxy
                            self.refresh_at = monotonic() + 60
                            return proxy
                self.current = None
                self.refresh_at = monotonic() + 2
            if not self.current:
                raise requests.exceptions.ProxyError("未找到可用代理，请检查系统代理或本机代理客户端")
            return self.current

    def invalidate(self, proxy):
        with self.lock:
            if proxy == self.current:
                self.current = None
                self.refresh_at = 0


_auto = _AutoProxy()


class _AutoAdapter(requests.adapters.BaseAdapter):
    """Keep the original SDK adapter, connection pool and retry policy."""
    def __init__(self, adapter):
        self.adapter = adapter

    def send(self, request, **kwargs):
        host = urlsplit(request.url).hostname
        if host in {"localhost", "127.0.0.1", "::1"}:
            return self.adapter.send(request, **{**kwargs, "proxies": {}})
        proxy = _auto.resolve(host)
        kwargs["proxies"] = {"http": proxy, "https": proxy}
        try:
            return self.adapter.send(request, **kwargs)
        except (requests.ConnectionError, requests.Timeout):
            _auto.invalidate(proxy)
            raise  # Only the next independent request may use a different route.

    def close(self):
        self.adapter.close()


def configure_proxy(session, proxy):
    if proxy is not None:
        session.trust_env = False
        session.proxies.clear()
        if proxy == "auto":
            for scheme in ("http://", "https://"):
                session.mount(scheme, _AutoAdapter(session.get_adapter(scheme)))
        elif proxy:
            session.proxies.update({"http": proxy, "https": proxy})
    return session


def http_session(proxy):
    return configure_proxy(requests.Session(), proxy)
