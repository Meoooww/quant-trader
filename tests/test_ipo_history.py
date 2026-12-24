from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json

from support import Case, notice_service
from quant_trader.data.ipo_history import History, supply
from quant_trader.notifications import ipo_watch2 as watch
from quant_trader.notifications.models import Notification, DeliveryError
from quant_trader.notifications.channels.pushover import PushoverChannel
from quant_trader.notifications.digest_delivery import split_notice


AT = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)


def prospectus():
    return dict(name="测试新股", stock_code="00001", prospectus_date="2026-12-08",
                listing_date="2026-12-18", has_cornerstone=True,
                details=dict(offer_period_start="2026-12-09", offer_period_end="2026-12-15",
                             price_upper=10, global_shares=10000000),
                cornerstone=[dict(investment_currency="HKD", investment_amount=20000000,
                                  lockup_months=6, has_lockup_exception=0,
                                  shares_subscribed=3000000, extraction_source="cornerstone_llm")])


def prediction(value=100000000):
    return {"data": {"margin_dynamics": {
        "observed_at": AT.isoformat(), "broker_count": 1,
        "series": [{"observed_at": AT.isoformat(), "realtime_funds_hkd": value, "realtime_multiple": 10}],
        "broker_series": [{"name": "券商甲", "points": [{"observed_at": AT.isoformat(), "funds_hkd": value}]}],
        "forecast_series": [{"observed_at": AT.isoformat(), "predicted_multiple": 12}]}}}


class HistoryTest(Case):
    def setUp(self):
        super().setUp()
        self.store = History(self.root / "history.sqlite3")

    def test_latest_cibo_curve_replaces_previous_local_curve(self):
        uid, errors = self.store.record("00001", prospectus(), prediction(), AT)
        self.assertEqual(errors, [])
        self.store.record("00001", prospectus(), prediction(), AT + timedelta(hours=1))
        revised = prediction(80000000)
        self.store.record("00001", prospectus(), revised, AT + timedelta(hours=2))
        after = self.store.export(uid, AT + timedelta(hours=3))
        self.assertEqual(len(after["revisions"]), 3)
        total = next(p for p in after["points"] if p["kind"] == "total")
        self.assertEqual(total["payload"]["realtime_funds_hkd"], 80000000)
        self.assertEqual(total["first_seen"], (AT + timedelta(hours=2)).isoformat())

    def test_empty_cibo_margin_response_keeps_last_complete_curve(self):
        uid, _ = self.store.record("00001", prospectus(), prediction(), AT)
        self.store.record("00001", prospectus(), {"data": {"margin_dynamics": {"series": []}}},
                          AT + timedelta(hours=1))
        total = next(p for p in self.store.export(uid)["points"] if p["kind"] == "total")
        self.assertEqual(total["payload"]["realtime_funds_hkd"], 100000000)

    def test_postponement_stays_in_round_and_asof_preserves_old_terms(self):
        uid, _ = self.store.record("00001", prospectus(), prediction(), AT)
        changed = prospectus()
        changed["details"].update(offer_period_start="2026-12-10", offer_period_end="2026-12-16")
        uid2, _ = self.store.record("00001", changed, prediction(), AT + timedelta(days=1))
        self.assertEqual(uid, uid2)
        self.assertEqual(self.store.export(uid, AT)["issue"]["end"], "2026-12-15")
        changed["prospectus_date"] = "2027-01-01"
        uid3, _ = self.store.record("00001", changed, prediction(), AT + timedelta(days=2))
        self.assertNotEqual(uid, uid3)

    def test_compact_source_dates_use_same_round_and_do_not_disable_cadence(self):
        p = prospectus()
        p["prospectus_date"] = "20261208"
        p["listing_date"] = "20261218"
        uid, _ = self.store.record("00001", p, prediction(), AT)
        uid2, _ = self.store.record("00001", prospectus(), prediction(), AT + timedelta(hours=1))
        self.assertEqual(uid, uid2)
        self.assertEqual(self.store.resolve(identifier=uid)["listing"], "2026-12-18")

    def test_legacy_backup_is_readonly_idempotent_and_imports_are_marked(self):
        from quant_trader.storage import database
        from hashlib import sha256
        source = self.root / "old.sqlite3"
        with database(source) as db:
            db.execute("CREATE TABLE reports(id TEXT, created_at REAL, raw TEXT)")
            p = prospectus()
            payload = {"cibo": {"/api/stocks/00001/prospectus": p,
                                "/api/stocks/00001/predict": prediction()}}
            db.execute("INSERT INTO reports VALUES(?,?,?)", ("old", AT.timestamp(), json.dumps(payload)))
        before = sha256(source.read_bytes()).hexdigest()
        watch.seed(self.store, source)
        watch.seed(self.store, source)
        self.assertEqual(sha256(source.read_bytes()).hexdigest(), before)
        uid = self.store.issues()[0]["id"]
        result = self.store.export(uid)
        self.assertEqual(len(result["points"]), 3)
        self.assertTrue(all(p["origin"] == "legacy:old" for p in result["points"]))
        with self.assertRaisesRegex(ValueError, "尚未取得"):
            self.store.export(uid, AT)

    def test_missing_unknown_fx_and_lockup_never_become_zero(self):
        p = prospectus()
        value = supply(p)
        # Tentative shares at another price must not change committed amount.
        self.assertEqual(value["non_cornerstone_hkd"], Decimal(80000000))
        p["cornerstone"][0]["investment_currency"] = "USD"
        self.assertIsNone(supply(p)["locked_ratio"])
        p["cornerstone"][0]["investment_amount"] = 2000000
        self.assertEqual(supply(p, {"USD": {"rate": "7.8"}})["locked_hkd"], Decimal(15600000))
        p["cornerstone"][0]["has_lockup_exception"] = 1
        self.assertIsNone(supply(p, {"USD": {"rate": "7.8"}})["locked_ratio"])
        p["cornerstone"] = []
        self.assertIsNone(supply(p)["locked_ratio"])
        p["has_cornerstone"] = False
        self.assertEqual(supply(p)["locked_hkd"], 0)

    def test_sampling_slot_is_daily_and_anchored_to_push_time(self):
        settings = SimpleNamespace(timezone=watch.HK, send_time=watch.time(11, 0))
        before_push = datetime(2026, 12, 10, 2, 59, tzinfo=timezone.utc)
        after_push = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
        evening = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
        self.assertEqual(watch.sample_slot(before_push, settings).isoformat(), "2026-12-09T11:00:00+08:00")
        self.assertEqual(watch.sample_slot(after_push, settings).isoformat(), "2026-12-10T11:00:00+08:00")
        self.assertEqual(watch.sample_slot(evening, settings).isoformat(), "2026-12-10T11:00:00+08:00")

    def test_cibo_discovery_runs_once_per_day_and_refreshes_next_day(self):
        client = Mock()
        client.candidates.return_value = []
        settings = SimpleNamespace(proxy=None, days_ahead=31, codes=(), timezone=watch.HK,
                                   send_time=watch.time(11, 0), poll_seconds=60)
        morning = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
        watch.collect(self.store, settings, morning, client_factory=lambda **_: client, clock=lambda: morning)
        watch.collect(self.store, settings, morning + timedelta(minutes=1),
                      client_factory=lambda **_: client, clock=lambda: morning + timedelta(minutes=1))
        watch.collect(self.store, settings, morning + timedelta(hours=4),
                      client_factory=lambda **_: client, clock=lambda: morning + timedelta(hours=4))
        evening = morning + timedelta(hours=12)
        watch.collect(self.store, settings, evening, client_factory=lambda **_: client, clock=lambda: evening)
        self.assertEqual(client.candidates.call_count, 1)
        next_day = morning + timedelta(days=1)
        watch.collect(self.store, settings, next_day, client_factory=lambda **_: client, clock=lambda: next_day)
        self.assertEqual(client.candidates.call_count, 2)

    def test_forced_collection_refreshes_same_daily_slot(self):
        client = Mock()
        client.candidates.return_value = []
        settings = SimpleNamespace(proxy=None, days_ahead=31, codes=(), timezone=watch.HK,
                                   send_time=watch.time(11, 0), poll_seconds=60)
        morning = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
        watch.collect(self.store, settings, morning, client_factory=lambda **_: client, clock=lambda: morning)
        watch.collect(self.store, settings, morning + timedelta(minutes=1), force=True,
                      client_factory=lambda **_: client, clock=lambda: morning + timedelta(minutes=1))
        self.assertEqual(client.candidates.call_count, 2)

    def test_stale_slot_marker_requires_a_fresh_candidate_discovery(self):
        settings = SimpleNamespace(proxy=None, days_ahead=31, codes=(), timezone=watch.HK,
                                   send_time=watch.time(11, 0), poll_seconds=60)
        morning = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
        (self.root / "collection.json").write_text(json.dumps(dict(
            sample_slot=watch.stamp(watch.sample_slot(morning, settings)),
            discovery_at="2026-12-09T21:44:00+00:00", discovery_ok=True,
            candidate_codes=["06800"], at="2026-12-10T02:00:00+00:00", collected=0, errors=[])))
        client = Mock()
        client.candidates.return_value = []
        late = morning + timedelta(minutes=10)

        watch.collect(self.store, settings, late, client_factory=lambda **_: client, clock=lambda: late)

        self.assertEqual(client.candidates.call_count, 1)
        self.assertEqual(watch.collection_state(self.store)["discovery_at"], watch.stamp(late))
        watch.collect(self.store, settings, late + timedelta(minutes=1),
                      client_factory=lambda **_: client, clock=lambda: late + timedelta(minutes=1))
        self.assertEqual(client.candidates.call_count, 1)

    def test_watch_refreshes_even_when_daily_notice_is_already_queued(self):
        settings = SimpleNamespace(timezone=watch.HK, send_time=watch.time(11, 0))
        service = SimpleNamespace(store=Mock())
        service.store.contains.return_value = True
        args = SimpleNamespace(action="watch")
        with patch.object(watch, "history", return_value=self.store), \
             patch.object(watch, "seed"), patch.object(watch, "collect") as collect, \
             patch.object(watch, "queue", return_value=("already_queued", None)):
            watch.perform(settings, service, args)
        collect.assert_called_once()
        self.assertEqual(json.loads((self.root / "status.json").read_text())["state"], "collecting")

    def test_manual_send_forces_collection_before_queuing(self):
        settings = SimpleNamespace()
        args = SimpleNamespace(action="send")
        with patch.object(watch, "history", return_value=self.store), \
             patch.object(watch, "seed"), patch.object(watch, "collect") as collect, \
             patch.object(watch, "queue", return_value=("queued", None)):
            watch.perform(settings, Mock(), args)
        self.assertTrue(collect.call_args.kwargs["force"])

    def test_collection_does_not_read_history_to_fetch_missing_candidates(self):
        self.store.record("00001", prospectus(), prediction(), AT)
        client = Mock()
        client.candidates.return_value = []
        settings = SimpleNamespace(proxy=None, days_ahead=31, codes=(), timezone=watch.HK,
                                   send_time=watch.time(11, 0), poll_seconds=60)
        tail = datetime(2026, 12, 16, 3, tzinfo=timezone.utc)
        with patch.object(self.store, "issues", side_effect=AssertionError("collector must use fresh candidates")), \
             patch.object(self.store, "meta", side_effect=AssertionError("scheduler state is separate from history")):
            state = watch.collect(self.store, settings, tail, client_factory=lambda **_: client,
                                  fx_reader=lambda *_: {}, clock=lambda: tail)
        self.assertEqual(client.prospectus.call_count, 0)
        self.assertEqual(state["collected"], 0)

    def test_shared_schedule_and_independent_enable_flag(self):
        path = self.root / "ipo.toml"
        path.write_text('[ipo.watch]\nenabled=false\nsend_time="18:07"\ntimezone="Asia/Hong_Kong"\n'
                        '[ipo_history]\nenabled=true\n')
        setting = watch.load_settings(path)
        self.assertTrue(setting.enabled)
        self.assertEqual(str(setting.send_time), "18:07:00")
        self.assertEqual(setting.timezone.key, "Asia/Hong_Kong")

    def test_single_stock_failure_preserves_other_history(self):
        client = Mock()
        client.candidates.return_value = [SimpleNamespace(code="00001"), SimpleNamespace(code="00002")]
        client.prospectus.side_effect = [prospectus(), RuntimeError("failed")]
        client.predict.return_value = prediction()
        settings = SimpleNamespace(proxy=None, days_ahead=31, codes=(), timezone=watch.HK,
                                   send_time=watch.time(12, 0), poll_seconds=60)
        state = watch.collect(self.store, settings, AT, client_factory=lambda **_: client,
                              fx_reader=lambda *_: {}, clock=lambda: AT)
        self.assertEqual(state["collected"], 1)
        self.assertTrue(state["errors"])
        self.assertEqual(len(self.store.issues()), 1)
        self.assertEqual(len(state["issue_ids"]), 1)
        self.assertEqual(len(self.store.export(self.store.issues()[0]["id"], AT)["points"]), 3)

    def test_durable_daily_image_and_distinct_original_identity(self):
        self.store.record("00001", prospectus(), prediction(), AT)
        service = notice_service(self.root / "notifications.sqlite3")
        settings = SimpleNamespace(timezone=timezone.utc, send_time=datetime.min.time(), codes=())
        state, notice = watch.queue(self.store, settings, service, AT)
        self.assertEqual((state, notice), ("data_unavailable", None))
        (self.root / "collection.json").write_text(json.dumps(dict(
            at=watch.stamp(AT), sample_slot=watch.stamp(watch.sample_slot(AT, settings)),
            discovery_at=watch.stamp(AT), discovery_ok=True, issue_ids=[self.store.issues()[0]["id"]],
            errors=[])))
        fake_chart = Mock(side_effect=lambda records, path: path.parent.mkdir(parents=True, exist_ok=True))
        with patch.object(watch, "directory", return_value=self.root), patch.object(watch, "chart", fake_chart):
            state, notice = watch.queue(self.store, settings, service, AT)
            again, _ = watch.queue(self.store, settings, service, AT)
        self.assertEqual((state, again), ("queued", "already_queued"))
        self.assertEqual(fake_chart.call_count, 1)
        self.assertNotEqual(notice.event_id, Notification.create(["ipo-watch", AT.date().isoformat()], "港股IPO", "").event_id)
        from quant_trader.notifications.store import Store
        payload, _ = Store(service.store.path).claim("test", AT.timestamp(), 5)
        self.assertEqual(payload.attachment_path, notice.attachment_path)
        parts = split_notice(replace_body(notice, "a" * 2049))
        self.assertEqual([p.attachment_path for p in parts], [notice.attachment_path, None, None])

    def test_manual_send_rejects_failed_fresh_collection(self):
        service = notice_service(self.root / "notifications.sqlite3")
        settings = SimpleNamespace(timezone=timezone.utc, send_time=datetime.min.time(), codes=())
        (self.root / "collection.json").write_text(json.dumps(dict(discovery_ok=True, errors=["00001 孖展失败"])))
        state, notice = watch.queue(self.store, settings, service, AT, manual="manual")
        self.assertEqual((state, notice), ("data_unavailable", None))

    def test_chart_is_png_and_does_not_change_archived_data(self):
        uid, _ = self.store.record("00001", prospectus(), prediction(), AT)
        record = self.store.export(uid, AT)
        before = deepcopy(record)
        with patch.object(watch, "directory", return_value=self.root):
            path = watch.chart([record], self.root / "sample.png")
        self.assertTrue(path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertLess(path.stat().st_size, 5242880)
        self.assertEqual(record, before)


def replace_body(notice, body):
    from dataclasses import replace
    return replace(notice, body=body)


class AttachmentTest(Case):
    def test_text_transport_is_unchanged_and_png_file_reopens_for_retry(self):
        from dataclasses import replace
        transport = Mock()
        transport.post.return_value = SimpleNamespace(status_code=200, json=lambda: dict(status=1, request="ok"))
        channel = PushoverChannel("token", "user", "device", transport=transport)
        notice = Notification.create(["text"], "标题", "正文")
        channel.send(notice)
        self.assertNotIn("files", transport.post.call_args.kwargs)
        self.assertEqual(transport.post.call_args.kwargs["timeout"], 3)
        path = self.root / "image.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        seen = []
        def post(*_, **kwargs):
            seen.append(kwargs["files"]["attachment"][1].read())
            return SimpleNamespace(status_code=200, json=lambda: dict(status=1, request="ok"))
        transport.post.side_effect = post
        notice = replace(notice, attachment_path=str(path))
        channel.send(notice)
        channel.send(notice)
        self.assertEqual(seen, [path.read_bytes(), path.read_bytes()])
        path.unlink()
        with self.assertRaises(DeliveryError):
            channel.send(notice)
