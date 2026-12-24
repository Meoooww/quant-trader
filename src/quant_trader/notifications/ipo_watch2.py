"""Independent IPO history collector and supply/PNG digest; no trading or LLM calls."""
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from math import ceil
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import csv, json, re

from quant_trader.data.cibo import Cibo
from quant_trader.data.ipo_history import History, HK, day, dumps, stamp, supply
from quant_trader.network import load_proxy, http_session
from quant_trader.runtime_paths import PATHS
from quant_trader.settings import Schedule, IPO_CONFIG, section, table, boolean, integer, string_list, schedule
from quant_trader.storage import database, read_json, write_json
from .jobs import run_job
from . import digest_delivery


IPO2 = digest_delivery.DailyNotice("ipo-watch2", "港股IPO2", "ipo2")


def directory():
    return PATHS.service(IPO2.name, "main")


def history(): return History(directory() / "history.sqlite3")


def sample_slot(now, settings):
    """Return the latest daily collection slot, anchored to the push time."""
    local = now.astimezone(settings.timezone)
    push = datetime.combine(local.date(), settings.send_time, settings.timezone)
    return push if local >= push else push - timedelta(days=1)


def collection_state(store): return read_json(store.path.parent / "collection.json", {})


def discovery_matches_slot(state, settings, slot):
    """A slot is complete only when its candidate list was actually refreshed."""
    try:
        discovered_at = datetime.fromisoformat(state.get("discovery_at"))
    except (ValueError, TypeError):
        return False
    return discovered_at.tzinfo is not None and sample_slot(discovered_at, settings) == slot


@dataclass(frozen=True)
class Settings(Schedule):
    codes: tuple
    days_ahead: int
    proxy: str | None
    api_config: Path
    poll_seconds: int = 60


def load_settings(path=IPO_CONFIG):
    own = table(section("ipo_history", path), {"enabled"}, "ipo_history")
    watch = section("ipo.watch", path, required=True)
    api = Path(path).with_name("api.toml")
    return Settings(boolean(own.get("enabled", False), "ipo_history.enabled"), *schedule(watch),
                    string_list(watch.get("codes", []), "ipo.watch.codes", pattern=r"\d{5}", unique=True),
                    integer(watch.get("days_ahead", 31), "ipo.watch.days_ahead", 1, 90),
                    load_proxy("providers.cibo", api), api)


def seed(store, source=None):
    """Take a consistent read-only backup before importing still-available raw responses."""
    if store.meta("legacy_complete"): return
    source = Path(source or PATHS.service("ipo-watch", "main") / "evaluations.sqlite3")
    backup = store.path.parent / "legacy-evaluations.sqlite3"
    if not source.exists():
        store.meta("legacy_complete", "source_missing")
        return
    if not backup.exists():
        temporary = backup.with_suffix(".tmp")
        with database(source, readonly=True) as src, database(temporary) as dst:
            src.backup(dst)
        temporary.replace(backup)
    with database(backup, readonly=True) as db:
        rows = db.execute("SELECT id,created_at,raw FROM reports WHERE raw IS NOT NULL ORDER BY created_at,id").fetchall()
    for report_id, _, raw in rows:
        if store.meta("legacy:" + report_id): continue
        payloads = json.loads(raw).get("cibo", {})
        for key, prospectus in payloads.items():
            match = re.fullmatch(r"/api/stocks/(\d{5})/prospectus", key)
            if match and prospectus.get("details"):
                if not prospectus.get("prospectus_date") and not prospectus.get("prospectus_url"):
                    # Old offline previews can look like live IPOs. Keep them in
                    # the backup, but do not mix unverifiable fixtures into history.
                    continue
                code = match[1]
                # Import time is the first verified availability to this service;
                # the read-only backup retains the original report timestamp.
                at = datetime.now(timezone.utc)
                prediction = payloads.get(f"/api/stocks/{code}/predict", {})
                store.record(code, prospectus, prediction, at, origin="legacy:" + report_id)
        store.meta("legacy:" + report_id, True)
    store.meta("legacy_complete", True)


def fetch_fx(prospectus, settings, at):
    from quant_trader.data.digest_quotes import PublicQuotes
    currencies = {r.get("investment_currency") for r in prospectus.get("cornerstone", [])}
    values = {}
    currencies &= {"USD", "CNY"}
    if not currencies: return values
    reader = PublicQuotes(session=http_session(settings.proxy), config=settings.api_config)
    try:
        for currency in sorted(currencies):
            item = SimpleNamespace(provider="yahoo", symbol=currency + "HKD=X", category="fx", currency="HKD")
            quote = reader.read(item, at)
            if quote and -60 <= (at - quote.at).total_seconds() <= 120 * 3600:
                values[currency] = dict(rate=str(quote.price), at=stamp(quote.at), source=quote.source)
    finally:
        reader.close()
    return values


def collect(store, settings, now, *, client_factory=Cibo, fx_reader=fetch_fx, clock=None, force=False):
    """Sample once per daily slot; the daily slot is also the push snapshot."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    slot = sample_slot(now, settings)
    slot_id, previous = stamp(slot), collection_state(store)
    if not force and previous.get("sample_slot") == slot_id and discovery_matches_slot(previous, settings, slot):
        return previous
    path = store.path.parent / "collection.json"
    state = dict(at=stamp(now), collected=0, errors=[], issue_ids=[])
    write_json(path, dict(state, state="collecting"))
    client = client_factory(proxy=settings.proxy)
    try:
        candidates = client.candidates(now.astimezone(HK).date(), settings.days_ahead, settings.codes)
        state.update(discovery_at=stamp(clock()), discovery_ok=True, candidate_codes=[c.code for c in candidates])
        write_json(path, dict(state, state="collecting"))
        for candidate in candidates:
            code, failures, prediction = candidate.code, [], {}
            try:
                prospectus = client.prospectus(code)
                try:
                    prediction = client.predict(code)
                    if not prediction.get("data", {}).get("margin_dynamics", {}).get("series"):
                        failures.append("孖展历史为空")
                except Exception as exc:
                    failures.append("孖展：" + type(exc).__name__)
                fx = fx_reader(prospectus, settings, clock())
                identifier, invalid = store.record(code, prospectus, prediction, clock(), fx=fx)
                failures.extend(invalid)
                state["collected"] += 1
                state["issue_ids"].append(identifier)
            except Exception as exc:
                failures.append("发行资料：" + type(exc).__name__)
            else:
                end = day(prospectus.get("details", {}).get("offer_period_end"))
                tail = bool(end and now.astimezone(HK).date().isoformat() > end)
                store.attempt(identifier, clock(), "; ".join(failures) or None, tail)
            if failures:
                state["errors"].append(code + " " + "; ".join(failures))
            write_json(path, dict(state, state="collecting", code=code))
    except Exception as exc:
        state["errors"].append("新股列表：" + type(exc).__name__)
    finally:
        client.close()
    if state.get("discovery_ok"): state["sample_slot"] = slot_id
    write_json(path, state)
    return state


def active(store, settings, now, issue_ids=None):
    today = now.astimezone(HK).date().isoformat()
    allowed = set(issue_ids) if issue_ids is not None else None
    return [r for r in store.issues() if (allowed is None or r["id"] in allowed)
            and (not r["start"] or r["start"] <= today)
            and (not r["end"] or r["end"] >= today) and (not settings.codes or r["code"] in settings.codes)]


def money(value): return f"{value / Decimal(100000000):.4f}亿港元" if value is not None else "None"


def render(records):
    blocks = []
    for record in records:
        issue = record["issue"]
        values = supply(record["latest"].get("prospectus", {}), record["latest"].get("fx", {}))
        end = issue.get("end")
        ratio = f"{values['locked_ratio'] * 100:.2f}%" if values["locked_ratio"] is not None else "None"
        blocks.append(f"HK-{issue['name']} ({issue['code']}，{end[5:] + '截止' if end else '截止待确认'})\n"
                      f"全球发售货值：{money(values['global_hkd'])}\n"
                      f"锁定基石占比：{ratio}\n"
                      f"非基石发行货值：{money(values['non_cornerstone_hkd'])}\n"
                      f"口径：{values['basis']}；采集：{issue.get('last_success') or '历史补录'}"
                      + ("\n待补：" + "；".join(values["errors"]) if values["errors"] else "")
                      + ("\n采集异常：" + issue["error"] if issue.get("error") else ""))
    if not blocks: return "暂无在招港股；已保存的历史资料继续保留。"
    return "\n\n".join(blocks) + "\n\n供给按 Cibo 资料估算，非首日实际卖盘；基石资料可能由供应商模型抽取。"


def chart(records, destination):
    """Render source observations directly; no forecast, smoothing or generated points."""
    import os
    os.environ.setdefault("MPLCONFIGDIR", str(directory() / "matplotlib"))
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib import dates, font_manager
    font = next((str(p) for p in (Path("/System/Library/Fonts/PingFang.ttc"),
                                 Path("/System/Library/Fonts/STHeiti Light.ttc")) if p.exists()), None)
    prop = font_manager.FontProperties(fname=font)
    columns = 1 if len(records) <= 3 else 2
    rows = ceil(len(records) / columns)
    fig = Figure(figsize=(8 if columns == 1 else 12, max(3, rows * 2.7)), layout="constrained")
    FigureCanvasAgg(fig)
    axes = fig.subplots(rows, columns, squeeze=False)
    for ax, record in zip(axes.flat, records):
        points = sorted((p for p in record["points"] if p["kind"] == "total"), key=lambda p: p["source_at"])
        times = [datetime.fromisoformat(p["source_at"]).astimezone(HK) for p in points]
        amounts = [float(p["payload"]["realtime_funds_hkd"]) / 1e8 for p in points]
        if points:
            series = []
            for at, amount in zip(times, amounts):
                if series and at - series[-1][0] > timedelta(hours=12):
                    series.append((at, float("nan")))
                series.append((at, amount))
            ax.plot(*zip(*series), color="#2073b8", linewidth=1.6)
            ax.scatter(times[-1:], amounts[-1:], color="#2073b8", s=15)
            ax.text(0.02, 0.95, f"{amounts[-1]:.2f} 亿港元 · {times[-1]:%m-%d %H:%M} HKT",
                    transform=ax.transAxes, va="top", fontproperties=prop, fontsize=9)
            end = record["issue"].get("end")
            if end:
                # Cibo currently supplies the closing date only. Hong Kong
                # public offering lists close at noon; 11:30 is the White
                # Form eIPO submission cutoff, not the offering close.
                deadline = datetime.combine(datetime.fromisoformat(end).date(), time(12, 0), HK)
                # Keep the deadline visible to the right of the latest source
                # observation so the remaining subscription window is explicit.
                ax.set_xlim(right=max(deadline, times[-1]))
        else:
            ax.text(0.5, 0.5, "暂无有效孖展记录", ha="center", transform=ax.transAxes, fontproperties=prop)
        issue = record["issue"]
        ax.set_title(f"{issue['code']} {issue['name']}", fontproperties=prop)
        ax.set_ylabel("总孖展（亿港元）", fontproperties=prop)
        ax.set_xlabel("香港时间", fontproperties=prop)
        ax.xaxis.set_major_locator(dates.AutoDateLocator(minticks=3, maxticks=5, tz=HK))
        ax.xaxis.set_major_formatter(dates.DateFormatter("%m-%d\n%H:%M", tz=HK))
        ax.set_ylim(bottom=0)
        ax.grid(alpha=0.2)
    for ax in list(axes.flat)[len(records):]:
        ax.set_visible(False)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    for dpi in (120, 90, 60):
        fig.savefig(temporary, format="png", dpi=dpi, facecolor="white")
        if temporary.stat().st_size <= 5242880:
            temporary.replace(destination)
            return destination
    temporary.unlink(missing_ok=True)
    raise ValueError("孖展图超过 Pushover 5 MiB 限制")


def queue(store, settings, service, now, manual=None):
    local = now.astimezone(settings.timezone)
    if manual is None and local.time() < settings.send_time:
        return "not_due", None
    notice = IPO2.create(local, manual)
    if service.store.contains(notice.event_id): return "already_queued", notice
    collection = collection_state(store)
    if manual is None and collection.get("sample_slot") != stamp(sample_slot(now, settings)):
        return "data_unavailable", None
    if manual is not None and (not collection.get("discovery_ok") or collection.get("errors")):
        return "data_unavailable", None
    issue_ids = collection.get("issue_ids")
    records = [store.export(r["id"], now) for r in active(store, settings, now, issue_ids)]
    if not records and (not collection.get("discovery_ok") or collection.get("errors")):
        return "data_unavailable", None
    errors = "；".join(collection.get("errors") or ())
    notice = replace(notice, body=render(records) + ("\n采集异常：" + errors if errors else ""))
    if records:
        path = directory() / "charts" / (notice.event_id + ".png")
        chart(records, path)
        notice = replace(notice, attachment_path=str(path.resolve()))
    return digest_delivery.enqueue(service, notice)


def perform(settings, service, args):
    store = history()
    seed(store)
    now = datetime.now(timezone.utc)
    if args.action in {"watch", "once", "send"}:
        if args.action != "send":
            write_json(store.path.parent / "status.json", dict(at=stamp(now), state="collecting"))
        collect(store, settings, now, force=args.action == "send")
        now = datetime.now(timezone.utc)
    if args.action == "preview":
        records = [store.export(r["id"], now) for r in active(store, settings, now)]
        print(render(records))
        if args.output and records: print(chart(records, args.output))
        return 0
    return queue(store, settings, service, now, uuid4().hex if args.action == "send" else None)


def run(args):
    if args.action in {"preview", "once", "watch", "send"}:
        return run_job(IPO2.name, args, load_settings, perform, 60)
    store = history()
    if args.action == "status":
        for name in ("status.json", "collection.json"):
            path = directory() / name
            if path.exists(): print(path.read_text())
        print(dumps(dict(issues=len(store.issues()), path=str(store.path))))
        return 0
    if args.action in {"collect", "seed"}:
        seed(store)
        if args.action == "collect":
            result = collect(store, load_settings(args.config), datetime.now(timezone.utc))
            print(dumps(result))
            return int(bool(result["errors"]))
        print(dumps(dict(issues=len(store.issues()), backup=str(directory() / "legacy-evaluations.sqlite3"))))
        return 0
    if args.action in {"history", "export", "note"}:
        uid = store.resolve(args.code, args.issue_id)["id"]
        if args.action == "note":
            print(store.note(uid, args.kind, args.source, args.text, args.event_time, args.supersedes))
            return 0
        result = store.export(uid, args.as_of)
        if not args.output:
            print(dumps(result))
        elif Path(args.output).suffix.lower() == ".csv":
            with Path(args.output).open("w", newline="") as stream:
                fields = ("issue_id", "kind", "broker", "source_at", "first_seen", "origin", "payload")
                writer = csv.DictWriter(stream, fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(dict(r, payload=dumps(r["payload"])) for r in result["revisions"])
        else:
            Path(args.output).write_text(dumps(result) + "\n")
        return 0
