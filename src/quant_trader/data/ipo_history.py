"""Append-only IPO evidence, independent of the original evaluation database."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from quant_trader.storage import database
from quant_trader.data.cibo import source_date

HK = ZoneInfo("Asia/Hong_Kong")


def day(value):
    parsed = source_date(value)
    return parsed.isoformat() if parsed else None


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str)


def stamp(value):
    at = datetime.fromisoformat(value) if isinstance(value, str) else value
    if at.tzinfo is None:
        raise ValueError("时间必须包含时区")
    return at.astimezone(timezone.utc).isoformat()


def number(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("缺少数值")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("数值无效") from None
    if not result.is_finite() or result < 0:
        raise ValueError("数值无效")
    return result


def supply(prospectus, fx=None):
    """Use committed amounts, never multiply tentative cornerstone shares by a new price."""
    result = dict(global_hkd=None, locked_hkd=None, locked_ratio=None, non_cornerstone_hkd=None,
                  basis="招股上限", errors=[], extraction_sources=[])
    detail = prospectus.get("details") or {}
    try:
        final = detail.get("offer_price")
        price = number(final if final is not None else detail.get("price_upper"))
        shares = number(detail.get("global_shares"))
        if price == 0 or shares == 0:
            raise ValueError("价格或发售股数为零")
        gross = price * shares
        result.update(global_hkd=gross, basis="最终定价" if final is not None else "招股上限")
        rows = prospectus.get("cornerstone") or []
        if not rows and prospectus.get("has_cornerstone") not in (False, 0):
            raise ValueError("基石资料未知")
        locked = Decimal(0)
        for row in rows:
            origin = row.get("extraction_source")
            if origin and origin not in result["extraction_sources"]:
                result["extraction_sources"].append(origin)
            if row.get("lockup_months") is None or row.get("has_lockup_exception") not in (False, 0):
                raise ValueError("基石锁定条件待核实")
            if number(row["lockup_months"]) == 0:
                continue
            currency = row.get("investment_currency")
            if currency != "HKD" and (fx or {}).get(currency, {}).get("rate") is None:
                raise ValueError(f"缺少 {currency or '未知币种'} 兑港元汇率")
            rate = Decimal(1) if currency == "HKD" else number((fx or {}).get(currency, {}).get("rate"))
            if rate == 0:
                raise ValueError("基石汇率无效")
            amount = number(row.get("investment_amount")) * rate
            if amount == 0:
                raise ValueError("基石认购额缺失或为零")
            locked += amount
        if locked > gross:
            raise ValueError("锁定基石金额超过全球发售货值")
        result.update(locked_hkd=locked, locked_ratio=locked / gross,
                      non_cornerstone_hkd=gross - locked)
    except (ValueError, TypeError, KeyError) as exc:
        result["errors"].append(str(exc))
    return result


class History:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS issues (
                    id TEXT PRIMARY KEY, code TEXT NOT NULL, name TEXT NOT NULL,
                    start TEXT, end TEXT, listing TEXT, first_seen TEXT NOT NULL,
                    last_attempt TEXT, last_success TEXT, error TEXT, tail_done INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY, issue_id TEXT NOT NULL REFERENCES issues(id),
                    kind TEXT NOT NULL, received_at TEXT NOT NULL, origin TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS snapshot_lookup ON snapshots(issue_id,kind,id);
                CREATE TABLE IF NOT EXISTS points (
                    id INTEGER PRIMARY KEY, issue_id TEXT NOT NULL REFERENCES issues(id),
                    kind TEXT NOT NULL, broker TEXT NOT NULL, source_at TEXT NOT NULL,
                    first_seen TEXT NOT NULL, origin TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS point_lookup ON points(issue_id,kind,broker,source_at,id);
                CREATE TABLE IF NOT EXISTS notes (
                    id TEXT PRIMARY KEY, issue_id TEXT NOT NULL REFERENCES issues(id), kind TEXT NOT NULL,
                    source TEXT NOT NULL, event_at TEXT, recorded_at TEXT NOT NULL,
                    text TEXT NOT NULL, supersedes TEXT REFERENCES notes(id));
            """)

    def connect(self):
        return database(self.path, rows=True)

    def meta(self, key, value=None):
        with self.connect() as db:
            if value is not None:
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, dumps(value)))
                return value
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def issues(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM issues ORDER BY start,code")]

    def resolve(self, code=None, identifier=None):
        matches = [r for r in self.issues() if (not code or r["code"] == code)
                   and (not identifier or r["id"] == identifier)]
        if len(matches) != 1:
            raise ValueError("请指定唯一的 --code 或 --issue-id（同代码可能有多轮发行）")
        return matches[0]

    def record(self, code, prospectus, prediction, received_at, *, fx=None, origin="live"):
        received = stamp(received_at)
        detail = prospectus.get("details") or {}
        start = day(detail.get("offer_period_start"))
        anchor = day(prospectus.get("prospectus_date")) or start
        if not anchor:
            raise ValueError("缺少招股开始日期，无法确认发行轮次")
        identifier = sha256(f"HK:{code}:{anchor}".encode()).hexdigest()[:20]
        errors = []
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO issues(id,code,name,start,end,listing,first_seen) VALUES(?,?,?,?,?,?,?)",
                       (identifier, code, prospectus.get("name") or code, start,
                        day(detail.get("offer_period_end")), day(prospectus.get("listing_date")), received))
            # Import terms chronologically so as-of exports retain the terms
            # known at that time, while the margin curve below stays latest-only.
            latest = db.execute("SELECT received_at FROM snapshots WHERE issue_id=? AND kind='prospectus' ORDER BY id DESC LIMIT 1",
                                (identifier,)).fetchone()
            if not latest or received >= latest[0]:
                db.execute("UPDATE issues SET name=?,start=?,end=?,listing=? WHERE id=?",
                           (prospectus.get("name") or code, start, day(detail.get("offer_period_end")),
                            day(prospectus.get("listing_date")), identifier))
            self._snapshot(db, identifier, "prospectus", prospectus, received, origin)
            if fx is not None:
                self._snapshot(db, identifier, "fx", fx, received, origin)
            margin = (prediction or {}).get("data", {}).get("margin_dynamics") or {}
            if margin:
                # Cibo returns the complete history in every successful
                # response. Keep only that latest curve locally; repeated
                # polls do not create a second local history.
                db.execute("DELETE FROM points WHERE issue_id=?", (identifier,))
                db.execute("DELETE FROM snapshots WHERE issue_id=? AND kind='margin'", (identifier,))
                self._snapshot(db, identifier, "margin", {k: v for k, v in margin.items()
                               if k not in {"series", "broker_series", "forecast_series", "brokers"}
                               and not k.endswith("_json")}, received, origin)
            groups = [("total", "", margin.get("series", [])),
                      ("forecast", "", margin.get("forecast_series", []))]
            groups += [("broker", b.get("name", ""), b.get("points", []))
                       for b in margin.get("broker_series", [])]
            for kind, broker, points in groups:
                for point in points:
                    try:
                        source = stamp(point["observed_at"])
                        if source > received:
                            raise ValueError("源时间晚于接收时间")
                        field = {"total": "realtime_funds_hkd", "broker": "funds_hkd", "forecast": "predicted_multiple"}[kind]
                        number(point.get(field))
                        if kind == "broker" and not broker:
                            raise ValueError("券商名称缺失")
                    except (ValueError, KeyError, TypeError) as exc:
                        errors.append(f"{kind}: {exc}")
                        continue
                    payload = dumps(point)
                    db.execute("INSERT INTO points(issue_id,kind,broker,source_at,first_seen,origin,payload) VALUES(?,?,?,?,?,?,?)",
                               (identifier, kind, broker, source, received, origin, payload))
        return identifier, sorted(set(errors))

    @staticmethod
    def _snapshot(db, identifier, kind, value, received, origin):
        payload = dumps(value)
        row = db.execute("SELECT payload FROM snapshots WHERE issue_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                         (identifier, kind)).fetchone()
        if not row or row[0] != payload:
            db.execute("INSERT INTO snapshots(issue_id,kind,received_at,origin,payload) VALUES(?,?,?,?,?)",
                       (identifier, kind, received, origin, payload))

    def attempt(self, identifier, at, error=None, tail=False):
        with self.connect() as db:
            db.execute("UPDATE issues SET last_attempt=?, error=? WHERE id=?", (stamp(at), error, identifier))
            if not error:
                db.execute("UPDATE issues SET last_success=?,tail_done=? WHERE id=?", (stamp(at), int(tail), identifier))

    def export(self, identifier, as_of=None):
        limit = stamp(as_of or datetime.now(timezone.utc))
        issue = self.resolve(identifier=identifier)
        with self.connect() as db:
            snapshots = [dict(r) for r in db.execute("SELECT * FROM snapshots WHERE issue_id=? AND received_at<=? ORDER BY id",
                                                    (identifier, limit))]
            points = [dict(r) for r in db.execute("SELECT * FROM points WHERE issue_id=? AND first_seen<=? AND source_at<=? ORDER BY source_at,id",
                                                 (identifier, limit, limit))]
            notes = [dict(r) for r in db.execute("SELECT * FROM notes WHERE issue_id=? AND recorded_at<=? ORDER BY recorded_at,id",
                                                (identifier, limit))]
        latest = {}
        for row in snapshots:
            row["payload"] = json.loads(row["payload"])
            latest[row["kind"]] = row["payload"]
        selected = {}
        for row in points:
            row["payload"] = json.loads(row["payload"])
            selected[(row["kind"], row["broker"], row["source_at"])] = row
        if "prospectus" not in latest:
            raise ValueError("该时点尚未取得此轮发行资料")
        terms = latest["prospectus"]
        detail = terms.get("details") or {}
        issue.update(name=terms.get("name") or issue["code"], start=day(detail.get("offer_period_start")),
                     end=day(detail.get("offer_period_end")), listing=day(terms.get("listing_date")))
        return dict(issue=issue, as_of=limit, snapshots=snapshots, revisions=points,
                    points=list(selected.values()), latest=latest, notes=notes)

    def note(self, identifier, kind, source, text, event_at=None, supersedes=None):
        if kind not in {"opinion", "outcome"} or not source.strip() or not text.strip():
            raise ValueError("请填写 opinion/outcome、来源及内容")
        uid = uuid4().hex
        with self.connect() as db:
            if supersedes and not db.execute("SELECT 1 FROM notes WHERE id=? AND issue_id=?", (supersedes, identifier)).fetchone():
                raise ValueError("被修订记录不属于本轮发行")
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)",
                       (uid, identifier, kind, source, stamp(event_at) if event_at else None,
                        stamp(datetime.now(timezone.utc)), text, supersedes))
        return uid


