"""Canonical paths for strategy ledgers, venue accounts, services and logs."""
from dataclasses import dataclass
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
ENVS = {"live", "demo", "paper", "replay"}


def part(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("invalid runtime path component")
    return name


@dataclass(frozen=True)
class RuntimePaths:
    var: Path

    def strategy(self, name, env, instance):
        if env not in ENVS:
            raise ValueError("unknown trading environment")
        return self.var / "strategies" / part(name) / env / part(instance)

    def account(self, venue, env, alias):
        if env not in ENVS:
            raise ValueError("unknown trading environment")
        return self.var / "accounts" / part(venue) / env / part(alias)

    def service(self, name, instance):
        return self.var / "services" / part(name) / part(instance)

    @property
    def logs(self):
        return self.var / "logs"

    def cross_journal(self, env):
        return self.strategy("cross-spot", env, "binance-okx-main") / "trades"

    @property
    def cross_watch(self):
        return self.service("cross-watch", "main")

    @property
    def paper_wallet(self):
        return self.strategy("cross-spot", "paper", "binance-okx-main") / "paper.sqlite3"

    @property
    def basis_watch(self):
        return self.service("basis-watch", "main")

    def basis_demo(self, uid):
        return self.strategy("cash-and-carry", "demo", "okx-" + part(str(uid))) / "basis.sqlite3"

    @property
    def basis_replay(self):
        return self.strategy("cash-and-carry", "replay", "main") / "basis.sqlite3"

    def binance_orders(self, env):
        return self.account("binance", env, "main") / "orders"

    def notices(self, instance):
        return self.service("notifications", instance) / "notifications.sqlite3"

    def futu_notices(self, alias):
        return self.notices("futu-sim-" + alias.encode().hex())

    def scans(self, env):
        return self.strategy("cross-spot", env, "binance-okx-main") / "scans.sqlite3"


PATHS = RuntimePaths(ROOT / "var")
