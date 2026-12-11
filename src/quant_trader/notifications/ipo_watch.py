"""Daily IPO collection, deterministic evaluation, archive and durable delivery."""
from contextlib import contextmanager, closing, nullcontext
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import fcntl
import json
from pathlib import Path
import signal
import sqlite3
import threading
import time
from uuid import uuid4

from quant_trader.data.cibo import Cibo, IpoCandidate, source_date
from quant_trader.data.ipo_calendar import PublicIpos
from quant_trader.data.ipo_valuation import ValuationData
from quant_trader.monitoring.runtime_log import get_logger, setup
from quant_trader.runtime_paths import PATHS
from quant_trader.strategies.ipo_config import load_ipo
from quant_trader.strategies.ipo_hk import evaluate, RULE_VERSION
from .config import DEFAULT_CONFIG as NOTIFICATION_CONFIG, build_service, load_settings
from .models import Notification
from .service import WorkerAlreadyRunning
from . import digest_delivery


def encode(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, default=encode, allow_nan=False)


def directory():
    return PATHS.service("ipo-watch", "main")


def database():
    return PATHS.notices("ipo-watch")


class Reports:
    def __init__(self, path=None):
        self.path = Path(path or directory() / "evaluations.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY, created_at REAL NOT NULL, day TEXT NOT NULL,
                kind TEXT NOT NULL, report TEXT NOT NULL, raw TEXT)""")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            with db:
                yield db

    def save(self, report, raw, kind, now):
        identifier = uuid4().hex
        report = {**report, "id": identifier}
        with self.connect() as db:
            db.execute("INSERT INTO reports VALUES(?,?,?,?,?,?)",
                       (identifier, now.timestamp(), report["day"], kind, dumps(report), dumps(raw)))
            cutoff = now.timestamp() - 7 * 86400
            db.execute("UPDATE reports SET raw=NULL WHERE created_at<?", (cutoff,))
            # Daily/manual published evaluations remain independently reproducible
            # from normalized inputs and assumptions; bulky raw payloads keep 7 days.
            db.execute("DELETE FROM reports WHERE created_at<? AND kind IN ('preview','attempt')", (cutoff,))
        return report

    def export(self, identifier, destination):
        with self.connect() as db:
            row = db.execute("SELECT report,raw FROM reports WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("找不到评估编号")
        path = Path(destination)
        path.write_text(dumps({"report": json.loads(row[0]), "raw": json.loads(row[1]) if row[1] else None}) + "\n")


def latest_report(path=None):
    path = Path(path or directory() / "evaluations.sqlite3")
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT report FROM reports ORDER BY created_at DESC,rowid DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row else None


def money_range(values):
    if values[0] == values[1]:
        values = values[:1]
    return "～".join(f"{v.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):+.2f}" for v in values)


def render(results, errors=(), *, valuation=None):
    blocks = []
    for result in results:
        if result["market"] != "HK" or result["status"] == "closed":
            continue
        end = source_date(result.get("schedule", {}).get("end"))
        deadline = f"{end:%m-%d}截止" if end else "截止日期待确认"
        allocation = result.get("allocation")
        rate = f"{allocation['a_average_rate'] * 100:.3f}%" if allocation else "待补数据"
        profits = []
        for value in result["valuations"]:
            modes = [f"{'现金' if key == 'cash' else '融资'} {money_range(amount)}" for key, amount in value["profits"].items()]
            if modes:
                profits.append(value["method"].upper() + " " + "；".join(modes))
        if not profits:
            profit = "待配置估值同行" if not result.get("rule", {}).get("methods") else "待补数据"
            if result["plans"] and not any(result["plans"].values()):
                profit = "预算不足以申请最小档位"
        else:
            profit = " / ".join(profits) + " 港元"
        blocks.append(f"{result['size']}：HK-{result['name']}（{deadline}）\n"
                      f"甲组平均中签概率：{rate}\n一手净利润：{profit}")
    if not blocks:
        blocks.append("暂无可评估的港股申购事项" if not errors else "港股IPO数据获取失败，待重试")
    if errors:
        blocks.append("数据异常：" + "；".join(errors))
    if valuation:
        pe, ps = (format(Decimal(str(valuation[key])).normalize(), "f") for key in ("pe", "ps"))
        blocks.insert(0, f"PE = {pe}，PS = {ps}\n（一手净利润采用非A+H估值，PE、PS为预设值）")
    return "\n\n".join(blocks)


def collect(settings, cibo, market, now, calendar=None, replay=None):
    today = now.astimezone(settings.timezone).date()
    results, errors, raw = [], [], {"cibo": {}, "market": {}, "calendar": {}}
    if "HK" in settings.markets:
        try:
            if replay:
                p = json.loads((Path(replay) / "prospectus.json").read_text())
                candidates = [IpoCandidate("HK", p["stock_code"], p["name"], source_date(p.get("listing_date")))]
            else:
                candidates = cibo.candidates(today, settings.days_ahead, settings.codes)
        except Exception as exc:
            candidates = []
            errors.append("HK 新股列表：" + type(exc).__name__)
        for candidate in candidates:
            p, prediction = (p if replay else {}), {}
            failures = []
            try:
                p = p if replay else cibo.prospectus(candidate.code)
            except Exception as exc:
                failures.append("招股资料获取失败：" + type(exc).__name__)
            # Closed issues need no prediction fetch; a stale forecast would be misleading.
            try:
                end = source_date(p.get("details", {}).get("offer_period_end"))
                if not end or today <= end:
                    prediction = (json.loads((Path(replay) / "predict.json").read_text())
                                  if replay else cibo.predict(candidate.code))
            except Exception as exc:
                failures.append("孖展预测获取失败：" + type(exc).__name__)
            result = evaluate(candidate, p, prediction, settings, market, now)
            if failures:
                result["issues"].extend(failures)
                errors.append(candidate.code + " " + "；".join(failures))
            results.append(result)
            if replay:
                raw["cibo"] = {f"/api/stocks/{candidate.code}/prospectus": p,
                               f"/api/stocks/{candidate.code}/predict": prediction}
    for region in settings.markets:
        if region == "HK":
            continue
        if replay or calendar is None:
            errors.append(region + " 未获取日历（离线回放）")
            continue
        response = calendar.read(region, today, today + timedelta(days=settings.days_ahead))
        raw["calendar"][region] = asdict(response)
        if response.status != "ok":
            errors.append(region + " 日历 " + response.status)
        seen = set()
        for event in response.events:
            if event.symbol in seen:
                continue
            seen.add(event.symbol)
            candidate = IpoCandidate(region, event.symbol, event.name, event.day)
            result = evaluate(candidate, {}, {}, settings, market, now)
            result["schedule"] = [{"kind": e.kind, "date": e.day} for e in response.events if e.symbol == event.symbol]
            results.append(result)
    raw["cibo"].update(cibo.responses if cibo else {})
    raw["market"] = market.evidence
    # Store normalized assumptions, never proxy usernames/passwords.
    config = {**settings.raw, "watch": {k: v for k, v in settings.raw.get("watch", {}).items() if k != "proxy"}}
    if settings.valuation:
        config["valuation"] = dict(settings.valuation)
    report = {"day": today.isoformat(), "collected_at": now, "rule_version": RULE_VERSION,
              "settings": config, "results": results, "errors": errors,
              "valuation_sources": market.evidence, "body": render(results, errors, valuation=settings.valuation)}
    return report, raw


def make_notice(settings, body, now, manual_id=None):
    local = now.astimezone(settings.timezone)
    midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), settings.timezone)
    identity = ["ipo-watch", local.date().isoformat()] if manual_id is None else ["ipo-watch", "manual", manual_id]
    notice = Notification.create(identity, "港股IPO", "", ttl=min(3600, max(1, midnight.timestamp() - now.timestamp())), now=now.timestamp())
    return replace(notice, body=body)


def queue_report(settings, service, reports, collect_fn, now, manual_id=None, clock=None):
    if manual_id is None:
        if not settings.enabled:
            return "disabled", None
        if now.astimezone(settings.timezone).time() < settings.send_time:
            return "not_due", None
    notice = make_notice(settings, "", now, manual_id)
    if service.store.rows(notice.event_id):
        return "already_queued", notice
    report, raw = collect_fn()
    report["notification_id"] = notice.event_id
    finished = clock() if clock else now
    report["finished_at"] = finished
    kind = "attempt" if report["errors"] else "send" if manual_id else "scheduled"
    report = reports.save(report, raw, kind, now)
    if finished.astimezone(settings.timezone).date() != now.astimezone(settings.timezone).date():
        return "date_changed", None
    # Never turn a transport outage into a successful daily evaluation. Retry
    # the same day; valid peers can still be previewed in the archived report.
    if report["errors"]:
        return "data_error", None
    body = report["body"]
    notice = make_notice(settings, body, finished, manual_id)
    if not digest_delivery.publish(service, notice) and not service.store.rows(notice.event_id):
        raise RuntimeError("IPO 通知入队失败；未标记为已发送")
    return "queued", notice


@contextmanager
def watcher_lock():
    directory().mkdir(parents=True, exist_ok=True)
    with (directory() / "watch.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("另一个 IPO 盯盘进程正在运行") from None
        yield


def heartbeat(state, **extra):
    directory().mkdir(parents=True, exist_ok=True)
    path = directory() / "status.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(dumps({"at": datetime.now(timezone.utc), "state": state, **extra}) + "\n")
    tmp.replace(path)


def wait_delivery(service, notice, seconds):
    deadline = time.monotonic() + seconds
    while True:
        if service.lock_file is None:
            try:
                service.start()
            except WorkerAlreadyRunning:
                pass
        rows = digest_delivery.rows(service.store, notice.event_id)
        if rows and all(r["status"] != "pending" for r in rows):
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    for row in rows:
        print(f"{row['status']} error={row['error'] or '-'}")
    print("accepted 表示推送服务接受，设备提醒需另行核对。")
    return 0 if rows and all(r["status"] == "accepted" for r in rows) else 1


def status():
    path = directory() / "status.json"
    if path.exists():
        print(path.read_text().strip())
    report = latest_report()
    if report:
        print(report["body"])
        print(f"评估 #{report['id']}，采集 {report['collected_at']}")
        print(f"详细记录：{directory() / 'evaluations.sqlite3'}")
    else:
        print("尚无 IPO 评估记录。")
    if database().exists():
        with closing(sqlite3.connect(database().resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT event_id,status,error FROM deliveries ORDER BY rowid DESC LIMIT 10").fetchall()
        print(dumps(rows))


def run(args):
    setup()
    stop = threading.Event()
    service = None
    try:
        if args.action == "status":
            status()
            return 0
        if args.action == "export":
            Reports().export(args.report_id, args.output)
            print(args.output)
            return 0
        if args.action == "watch":
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
            signal.signal(signal.SIGINT, lambda *_: stop.set())
        # A preview/manual send may run beside the watcher; stable notification
        # IDs and the durable queue coordinate their deliveries.
        lock = watcher_lock() if args.action in {"watch", "once"} else nullcontext()
        with lock:
            while not stop.is_set():
                client = market = calendar = None
                try:
                    settings = load_ipo(args.config)
                    now = datetime.now(timezone.utc)
                    if args.as_of:
                        now = datetime.fromisoformat(args.as_of)
                        if now.tzinfo is None:
                            raise ValueError("--as-of 必须包含时区")
                    def fetch():
                        nonlocal client, market, calendar
                        client = Cibo(proxy=settings.proxy) if not args.replay else None
                        market = ValuationData(settings, now, offline=bool(args.replay))
                        calendar = PublicIpos() if not args.replay and any(m != "HK" for m in settings.markets) else None
                        return collect(settings, client, market, now, calendar, args.replay)
                    reports = Reports()
                    if args.action == "preview":
                        report, raw = fetch()
                        report = reports.save(report, raw, "preview", now)
                        print(report["body"])
                        print(f"\n评估 #{report['id']}；详细输入与公式已留档。")
                        if args.output:
                            reports.export(report["id"], args.output)
                            print(args.output)
                        return 1 if report["errors"] else 0
                    if not settings.enabled and args.action != "send":
                        if service:
                            service.close()
                            service = None
                        state, notice = "disabled", None
                    else:
                        if service is None:
                            channel = load_settings(args.notification_config or NOTIFICATION_CONFIG)
                            if channel is None:
                                raise ValueError("请配置并启用 notifications.toml 的 Pushover 通道")
                            service = build_service(replace(channel, database=database()))
                            try:
                                service.start()
                            except WorkerAlreadyRunning:
                                if args.action != "send":
                                    raise
                        state, notice = queue_report(settings, service, reports, fetch, now,
                                                     uuid4().hex if args.action == "send" else None,
                                                     clock=lambda: datetime.now(timezone.utc))
                    if args.action in {"watch", "once"}:
                        heartbeat(state)
                    if args.action != "watch":
                        print(state)
                        if state in {"queued", "already_queued"}:
                            return wait_delivery(service, notice, args.wait)
                        return 0 if state == "not_due" else 2
                except Exception as exc:
                    message = f"{type(exc).__name__}: {exc}" if isinstance(exc, (ValueError, RuntimeError, OSError, sqlite3.Error)) else type(exc).__name__
                    get_logger().error("IPO_WATCH %s", message)
                    if args.action != "watch":
                        print("IPO 盯盘失败：" + message)
                        return 2
                    heartbeat("error", error=message)
                    if service:
                        service.close()
                        service = None
                finally:
                    for reader in (client, market, calendar):
                        if reader:
                            reader.close()
                stop.wait(settings.poll_seconds if 'settings' in locals() else 60)
    except KeyboardInterrupt:
        return 0
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print("IPO 盯盘失败：" + str(exc))
        return 2
    finally:
        if service:
            service.close()
        if args.action == "watch" and stop.is_set():
            heartbeat("stopped")
    return 0


