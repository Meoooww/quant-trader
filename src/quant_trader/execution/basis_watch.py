"""Supervised, bounded OKX demo monitor; state survives restarts."""
import argparse
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import signal
import threading
import time

from vnpy.event import EventEngine

from quant_trader.execution.okx_demo import ledger_for, load_benchmark, opening, prepare, reconcile
from quant_trader.execution.watch_equity import snapshot
from quant_trader.execution.basis_recovery import ESCALATION_MS
from quant_trader.gateways.okx.basis_demo import DemoGateway, now_ms
from quant_trader.monitoring.runtime_log import setup
from quant_trader.monitoring.okx_dashboard import serve_until_stopped
from quant_trader.monitoring.okx_page import render
from quant_trader.monitoring.watch_memory import WatchMemory
from quant_trader.runtime_paths import PATHS
from quant_trader.notifications.config import build_service, load_settings
from quant_trader.notifications.models import Notification

DIRECTORY = PATHS.basis_watch
STATUS = DIRECTORY / "status.json"


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    tmp.replace(path)


def pending_notifications(ledger, service):
    with ledger.connection() as db:
        rows = db.execute("SELECT DISTINCT trade FROM events WHERE published=0 AND notice IS NOT NULL").fetchall()
    for row in rows:
        ledger.publish(service, row["trade"])


class Watch:
    def __init__(self, gateway, service, state, until, contract):
        self.gateway = gateway
        self.service = service
        self.state = state
        self.until = until
        self.contract = contract
        self.rates = None
        self.refresh_at = 0

    def tick(self):
        uid = self.gateway.api("account/config")[0]["uid"]
        if uid != self.state.setdefault("uid", uid):
            raise ValueError("模拟账户发生变化，请核对配置")
        ledger = ledger_for(uid)
        scope = "OKX_DEMO/" + uid
        current = now_ms()
        trade = ledger.active(scope)
        if (not trade or self.state.get("mode") in ("holding","holding_tail")) and current >= self.state.get("next_equity",0):
            eq = snapshot(self.gateway,ledger,self.until//1000)
            self.state.update(initial_usd=eq["initial_usd"], latest_usd=eq["usd"],
                              delta_usd=eq["delta"],review_at=eq["initial_ts"]+3*86400000,
                              next_equity=current+3600000)
        pending_notifications(ledger, self.service)
        if trade:
            report = reconcile(self.gateway, ledger, trade, manage=True)
        elif now_ms() >= self.until:
            return "finished", "开仓期已结束，账户账本没有待核对交易"
        elif self.state.get("pause"):
            return "paused", self.state["pause"]
        else:
            plan, acct = prepare(self.gateway, self.contract)
            if acct["uid"] != uid:
                raise ValueError("模拟账户不一致")
            if now_ms() >= self.refresh_at:
                self.rates = load_benchmark(None, plan["expiry"])
                self.refresh_at = now_ms() + 3600000
            report = opening(self.gateway,plan,acct,ledger,None,benchmark_rates=self.rates,deadline=self.until)
        pending_notifications(ledger, self.service)
        self.state["trade"] = report["id"]
        self.state["edge_usd"] = report["decision"].get("edge_usd")
        reason = report["decision"]["reason"]
        if reason:
            return ("unfunded" if "模拟账户可用" in reason else "scanning"), reason
        position = report["position"]
        checks = [e["data"] for e in report["events"] if e["kind"]=="reconcile" and "matches" in e["data"]]
        if checks and checks[-1].get("residual_accepted"):
            if not position["short_btc"]:
                return "residual", f"本笔已结束，留存现货尾差 {position['exposure_btc']} BTC，可继续开仓"
            return "holding_tail", f"持有配对仓位，尾差 {checks[-1]['residual_usd']} USD，低于配置限额"
        if position["pending"] or position["exposure_btc"] or (checks and (not checks[-1]["matches"] or checks[-1]["pending"])):
            risk = next((e["data"]["message"] for e in reversed(report["events"]) if e["kind"] == "risk"), "正在核对交易所敞口")
            return "attention", f"{risk} · {report['id']}"
        if position["settlement"]:
            return "closed", f"交易 {report['id']} 已结清"
        return "holding", f"持有 {position['short_btc']} BTC 配对仓位"


def risk_alarm(ledger, uid, service, current):
    # This timer runs separately from potentially slow REST requests.
    with ledger.connection() as db:
        trade = db.execute("SELECT id,start FROM trades WHERE scope=? AND active=1", ("OKX_DEMO/"+uid,)).fetchone()
        if not trade:
            return
        last = db.execute("SELECT data FROM events WHERE trade=? AND kind='reconcile' AND json_type(data,'$.matches') IS NOT NULL ORDER BY seq DESC LIMIT 1", (trade["id"],)).fetchone()
        start = trade["start"]
        if last:
            check = json.loads(last["data"])
            if check.get("verified_pair") or check.get("fee_tail") or check.get("residual_accepted"):
                return
            # Start a new alarm interval if a previously balanced account diverges.
            previous = db.execute("""SELECT seq FROM events WHERE trade=? AND kind='reconcile'
                AND (json_extract(data,'$.verified_pair')=1 OR json_extract(data,'$.fee_tail')=1
                     OR json_extract(data,'$.residual_accepted')=1) ORDER BY seq DESC LIMIT 1""", (trade["id"],)).fetchone()
            if previous:
                first = db.execute("SELECT ts FROM events WHERE trade=? AND seq>? AND kind='reconcile' AND json_type(data,'$.matches') IS NOT NULL ORDER BY seq LIMIT 1", (trade["id"],previous["seq"])).fetchone()
                start = first[0] if first else current
            detail = f"最近账户核对：现货变化 {check['spot_btc']} BTC，期货空头 {check['short_btc']} BTC"
        else:
            detail = "尚无此次开仓后的账户快照"
    elapsed = current - start
    if elapsed >= ESCALATION_MS:
        bucket = (elapsed - ESCALATION_MS) // 60000
        key = ["OKX-risk",trade["id"],start,bucket]
        n = Notification.create(key, "模拟 BTC · 敞口未解除", f"{trade['id']} 已有 {elapsed//1000} 秒未确认配平或退出。{detail}",
                                ttl=90, priority=1, category="alert")
        if not service.store.rows(n.event_id):
            service.publish(n)


def monitor_risk(watch, stop, log):
    while not stop.wait(1):
        try:
            uid = watch.state.get("uid")
            if uid:
                ledger = ledger_for(uid)
                pending_notifications(ledger, watch.service)
                risk_alarm(ledger, uid, watch.service, now_ms())
        except Exception:
            log.exception("裸仓告警检查失败")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--until",type=int,required=True,help="UTC epoch seconds")
    parser.add_argument("--contract",required=True)
    parser.add_argument("--interval",type=int,default=60)
    args = parser.parse_args()
    if not 15 <= args.interval <= 3600:
        parser.error("interval must be 15–3600 seconds")
    DIRECTORY.mkdir(parents=True,exist_ok=True)
    lock = (DIRECTORY/"worker.lock").open("a")
    try:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    log = setup()
    settings = load_settings()
    if not settings:
        raise ValueError("请先启用 Pushover")
    service = build_service(replace(settings,database=PATHS.notices("basis-watch")))
    service.start()
    stop = threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,lambda *_: stop.set())
    state = json.loads(STATUS.read_text()) if STATUS.exists() else {}
    if state.get("until") != args.until or state.get("contract") != args.contract:
        state = dict(until=args.until,contract=args.contract,cycles=0,errors=0)
    request = DIRECTORY/"resume.json"
    if request.exists():
        expected = json.loads(request.read_text())
        if (state.get("pause") and all(expected.get(k) == state.get(k) for k in ("uid","trade","until","pause"))
                and not ledger_for(state["uid"]).active("OKX_DEMO/"+state["uid"])):
            state.pop("pause")
            save(STATUS,state)
        request.unlink()
    watch = Watch(DemoGateway(EventEngine()),service,state,args.until*1000,args.contract)
    alarm = threading.Thread(target=monitor_risk, args=(watch, stop, log), daemon=True)
    dashboard = threading.Thread(target=serve_until_stopped, args=(stop, log), daemon=True)
    dashboard.start()
    alarm.start()
    memory = WatchMemory("basis-watch")
    memory.record("start", state)
    try:
        while not stop.is_set():
            try:
                mode, detail = watch.tick()
                state["errors"] = 0
                state["last_success"] = int(time.time())
                state["cycles"] += 1
            except Exception as exc:
                state["errors"] += 1
                mode,detail = "error", f"{type(exc).__name__}: {exc}"
                log.warning("OKX_DEMO_WATCH %s", detail)
            state.update(mode=mode,detail=detail,pid=os.getpid(),heartbeat=int(time.time()))
            save(STATUS,state)
            memory.record("sample", state)
            try:
                render(DIRECTORY,state)
            except Exception:
                log.exception("OKX 模拟盘监控页更新失败")
            if mode=="finished":
                # Give the background sender time to deliver the final notice.
                for _ in range(15):
                    if not any(r["status"]=="pending" for r in service.store.rows()):
                        break
                    stop.wait(1)
                break
            active = state.get("uid") and ledger_for(state["uid"]).active("OKX_DEMO/"+state["uid"])
            stop.wait(0.25 if active and mode in ("attention","error") else min(300,args.interval*2**min(state["errors"],3)))
    finally:
        stop.set()
        memory.record("exit", state)
        dashboard.join(timeout=2)
        alarm.join(timeout=3)
        service.close()
        lock.close()


if __name__ == "__main__":
    main()
