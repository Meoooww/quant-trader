"""Daily IPO collection, deterministic evaluation, archive and durable delivery."""
from contextlib import ExitStack, closing
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from uuid import uuid4

from quant_trader.data.cibo import Cibo, IpoCandidate, source_date
from quant_trader.data.ipo_calendar import PublicIpos
from quant_trader.data.ipo_valuation import ValuationData
from quant_trader.runtime_paths import PATHS
from quant_trader.storage import database as connect_database
from quant_trader.strategies.ipo_config import load_ipo as load_settings
from quant_trader.strategies.ipo_hk import evaluate, RULE_VERSION
from quant_trader.validation import reject_if
from .jobs import run_job
from . import digest_delivery


IPO = digest_delivery.DailyNotice("ipo-watch", "港股IPO", "ipo")


def encode(value):
    if isinstance(value, (datetime, date)): return value.isoformat()
    if isinstance(value, Decimal): return str(value)
    raise TypeError(type(value).__name__)


def dumps(value): return json.dumps(value, ensure_ascii=False, default=encode, allow_nan=False)


def directory(): return PATHS.service(IPO.name, "main")


def database(): return PATHS.notices(IPO.name)


class Reports:
    def __init__(self, path=None):
        self.path = Path(path or directory() / "evaluations.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY, created_at REAL NOT NULL, day TEXT NOT NULL,
                kind TEXT NOT NULL, report TEXT NOT NULL, raw TEXT)""")

    def connect(self): return connect_database(self.path, timeout=10)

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
        reject_if(row is None, "找不到评估编号")
        Path(destination).write_text(dumps({"report": json.loads(row[0]), "raw": json.loads(row[1]) if row[1] else None}) + "\n")


def latest_report(path=None):
    path = Path(path or directory() / "evaluations.sqlite3")
    if not path.exists(): return None
    with connect_database(path, readonly=True) as db:
        row = db.execute("SELECT report FROM reports ORDER BY created_at DESC,rowid DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row else None


def money_range(values):
    return "～".join(f"{v.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):+.2f}" for v in dict.fromkeys(values))


def render(results, errors=(), *, valuation=None):
    blocks = []
    for result in results:
        if result["market"] != "HK" or result["status"] == "closed": continue
        end = source_date(result.get("schedule", {}).get("end"))
        deadline = f"{end:%m-%d}截止" if end else "截止日期待确认"
        allocation = result.get("allocation")
        rate = f"{allocation['a_average_rate'] * 100:.3f}%" if allocation else "None"
        profits = []
        for value in result["valuations"]:
            modes = [f"{'现金' if key == 'cash' else '融资'} {money_range(amount)}" for key, amount in value["profits"].items()]
            if modes: profits.append(value["method"].upper() + " " + "；".join(modes))
        insufficient = result["plans"] and not any(result["plans"].values())
        profit = " / ".join(profits) + " 港元" if profits else ("预算不足以申请最小档位" if insufficient else "None")
        peer_line = ""
        if result.get("rule", {}).get("valuation_mode") == "peer_median":
            values = {v["method"]: f"{v['inputs']['multiple_low']:.2f}" for v in result["valuations"] if v["method"] in ("pe", "ps") and v["inputs"]}
            peer_line = f"\nPE = {values.get('pe')}, PS = {values.get('ps')}"
        blocks.append(f"{result['size']}：HK-{result['name']}（{deadline}）\n" f"甲组平均中签概率：{rate}\n一手净利润：{profit}" + peer_line)
    if not blocks:
        blocks.append("暂无可评估的港股申购事项" if not errors else "港股IPO数据获取失败，待重试")
    if errors: blocks.append("数据异常：" + "；".join(errors))
    if valuation and valuation.get("mode") == "peer_median":
        blocks.append("(一手净利润，采用非A+H，PE,PS取同规模中位数)")
    elif valuation:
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
        if region == "HK": continue
        if replay or calendar is None:
            errors.append(region + " 未获取日历（离线回放）")
            continue
        response = calendar.read(region, today, today + timedelta(days=settings.days_ahead))
        raw["calendar"][region] = asdict(response)
        if response.status != "ok": errors.append(region + " 日历 " + response.status)
        seen = set()
        for event in response.events:
            if event.symbol in seen: continue
            seen.add(event.symbol)
            candidate = IpoCandidate(region, event.symbol, event.name, event.day)
            result = evaluate(candidate, {}, {}, settings, market, now)
            result["schedule"] = [{"kind": e.kind, "date": e.day} for e in response.events if e.symbol == event.symbol]
            results.append(result)
    raw["cibo"].update(cibo.responses if cibo else {})
    raw["market"] = market.evidence
    # Store normalized assumptions, never proxy usernames/passwords.
    config = {**settings.raw, "watch": {k: v for k, v in settings.raw.get("watch", {}).items() if k != "proxy"}}
    if settings.valuation: config["valuation"] = dict(settings.valuation)
    report = {"day": today.isoformat(), "collected_at": now, "rule_version": RULE_VERSION,
              "settings": config, "results": results, "errors": errors,
              "valuation_sources": market.evidence, "body": render(results, errors, valuation=settings.valuation)}
    return report, raw


def queue_report(settings, service, reports, collect_fn, now, manual_id=None, clock=None):
    local = now.astimezone(settings.timezone)
    if manual_id is None:
        if not settings.enabled:
            return "disabled", None
        if local.time() < settings.send_time:
            return "not_due", None
    notice = IPO.create(local, manual_id, ttl=digest_delivery.until_midnight(local, minimum=1))
    if service.store.contains(notice.event_id):
        return "already_queued", notice
    report, raw = collect_fn()
    finished = clock() if clock else now
    report.update(notification_id=notice.event_id, finished_at=finished)
    kind = "attempt" if report["errors"] else "send" if manual_id else "scheduled"
    report = reports.save(report, raw, kind, now)
    end = finished.astimezone(settings.timezone)
    if end.date() != local.date():
        return "date_changed", None
    # Never turn a transport outage into a successful daily evaluation. Retry
    # the same day; valid peers can still be previewed in the archived report.
    if report["errors"]:
        return "data_error", None
    notice = IPO.create(end, manual_id, ttl=digest_delivery.until_midnight(end, minimum=1))
    return digest_delivery.enqueue(service, replace(notice, body=report["body"]))


def status():
    path = directory() / "status.json"
    if path.exists(): print(path.read_text().strip())
    report = latest_report()
    if report:
        print(report["body"], f"评估 #{report['id']}，采集 {report['collected_at']}", sep="\n")
        print(f"详细记录：{directory() / 'evaluations.sqlite3'}")
    else:
        print("尚无 IPO 评估记录。")
    if database().exists():
        with connect_database(database(), readonly=True) as db:
            rows = db.execute("SELECT event_id,status,error FROM deliveries ORDER BY rowid DESC LIMIT 10").fetchall()
        print(dumps(rows))


def perform(settings, service, args):
    with ExitStack() as stack:
        now = datetime.fromisoformat(args.as_of) if args.as_of else datetime.now(timezone.utc)
        reject_if(now.tzinfo is None, "--as-of 必须包含时区")
        def fetch():
            client = None if args.replay else stack.enter_context(closing(Cibo(proxy=settings.proxy)))
            market = stack.enter_context(closing(ValuationData(settings, now, offline=bool(args.replay))))
            calendar = None
            if not args.replay and set(settings.markets) - {"HK"}:
                calendar = stack.enter_context(closing(PublicIpos(config=settings.api_config, proxy=settings.proxy)))
            return collect(settings, client, market, now, calendar, args.replay)
        reports = Reports()
        if args.action == "preview":
            report = reports.save(*fetch(), "preview", now)
            print(report["body"])
            if args.output: reports.export(report["id"], args.output)
            return int(bool(report["errors"]))
        return queue_report(settings, service, reports, fetch, now,
                            uuid4().hex if args.action == "send" else None,
                            clock=lambda: datetime.now(timezone.utc))


def run(args):
    if args.action == "status":
        status()
        return 0
    if args.action == "export":
        Reports().export(args.report_id, args.output)
        return 0
    return run_job(IPO.name, args, load_settings, perform, 60)
