from dataclasses import replace
from datetime import date, datetime, time, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests

from quant_trader.data.ipo_calendar import IpoEvent, IpoResult, OfflineIpos, PublicIpos
from quant_trader.notifications.daily_digest import OfflineQuotes, queue_daily, render_message
from quant_trader.notifications.digest_config import DigestSettings, IpoCalendarSettings, Item, load_digest
from quant_trader.notifications.ipo_digest import collect, render
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


NOW = datetime(2026, 12, 8, 3, tzinfo=timezone.utc)
START, END = date(2026, 12, 1), date(2026, 12, 22)
SETTINGS = DigestSettings(True, time(11), ZoneInfo("Asia/Shanghai"), (), IpoCalendarSettings())


def cn_row(**kwargs):
    return dict(SECURITY_CODE="920123", SECURITY_NAME="测试北交所公司", APPLY_DATE="2026-12-09 00:00:00",
                BALLOT_PAY_DATE=None, LISTING_DATE=None, **kwargs)


def cn_payload(rows, pages=1):
    return dict(success=True, result=dict(data=rows, pages=pages))


class IpoSourcesTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.opend = Mock()
        self.source = PublicIpos(self.transport, self.opend)
        self.addCleanup(self.source.close)

    def test_hk_uses_opend_and_keeps_broker_cutoff_semantics(self):
        self.opend.ipos.return_value = [dict(code="HK.01234", name="Company & Sons",
            list_time="2026-12-10", apply_end_time="2026-12-09", is_subscribe_status=True)]
        result = self.source.read("HK", START, END)
        self.assertEqual([e.kind for e in result.events], ["富途认购中（截止）", "上市日期"])
        self.assertEqual(result.events[0].day, date(2026, 12, 9))
        self.assertEqual(result.events[0].symbol, "01234")
        self.assertEqual(result.status, "ok")
        self.opend.ipos.assert_called_once_with("HK")
        self.transport.get.assert_not_called()
        self.assertIn("IPO申购：HKCompany & Sons", render(SETTINGS, (START, END, (result,)), NOW, compact=True))

    def test_hk_closed_subscriptions_are_not_advertised_as_open(self):
        self.opend.ipos.return_value = [dict(code="HK.01234", name="Company",
            list_time="2026-12-10", apply_end_time="2026-12-09", is_subscribe_status=False)]
        result = self.source.read("HK", START, END)
        self.assertEqual(result.events[0].kind, "富途认购截止")
        body = render(SETTINGS, (START, END, (result,)), NOW, compact=True)
        self.assertNotIn("申购", body)
        self.assertIn("上市", body)

    def test_hk_missing_dates_and_bad_status_are_not_invented(self):
        row = dict(code="HK.01234", name="Company", list_time="N/A", apply_end_time="N/A", is_subscribe_status=False)
        self.opend.ipos.return_value = [row]
        result = self.source.read("HK", START, END)
        self.assertEqual(result.events, (IpoEvent("01234", "Company", "日程待确认", None),))
        self.opend.ipos.return_value = [dict(row, is_subscribe_status="false")]
        self.assertEqual(self.source.read("HK", START, END).status, "unavailable")

    def test_opend_failure_empty_and_partial_are_distinct_without_web_fallback(self):
        from quant_trader.data.opend import OpenDQueryError
        self.opend.ipos.return_value = []
        self.assertEqual(self.source.read("HK", START, END), IpoResult("HK"))
        self.opend.ipos.side_effect = OpenDQueryError("Connect timeout")
        with self.assertLogs("quant-trader", level="WARNING") as logs:
            self.assertEqual(self.source.read("HK", START, END).status, "unavailable")
        self.assertIn("Connect timeout", logs.output[0])
        self.opend.ipos.side_effect = None
        self.opend.ipos.return_value = [dict(code="HK.01234", name="Good", list_time="2026-12-10",
            apply_end_time="N/A", is_subscribe_status=False), dict(code="US.BAD", name="Bad")]
        result = self.source.read("HK", START, END)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.events), 1)
        self.transport.get.assert_not_called()

    def test_cn_pagination_beijing_and_duplicate_rows(self):
        row = cn_row()
        other = dict(row, SECURITY_CODE="688123", SECURITY_NAME="沪市公司", LISTING_DATE="2026-12-15 00:00:00")
        self.transport.get.side_effect = [Mock(json=Mock(return_value=cn_payload([row], 2))),
                                          Mock(json=Mock(return_value=cn_payload([row, other], 2)))]
        result = self.source.read("CN", START, END)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 3)
        params = self.transport.get.call_args.kwargs["params"]
        self.assertEqual(params["pageNumber"], 2)
        self.assertIn("(|LISTING_DATE>=", params["filter"])
        self.assertIn("920123", [e.symbol for e in result.events])

    def test_cn_old_subscription_recent_listing_and_outside_window(self):
        row = dict(cn_row(), APPLY_DATE="2026-10-01 00:00:00", LISTING_DATE="2026-12-10 00:00:00")
        future = dict(cn_row(), APPLY_DATE="2027-01-01 00:00:00")
        self.transport.get.return_value.json.return_value = cn_payload([row, future])
        result = self.source.read("CN", START, END)
        self.assertEqual([(e.kind, e.day) for e in result.events], [("上市日期", date(2026, 12, 10))])

    def test_cn_api_error_and_known_empty_are_distinct(self):
        response = self.transport.get.return_value
        response.json.return_value = dict(success=False, code=9501, message="参数错误", result={"data": []})
        self.assertEqual(self.source.read("CN", START, END).status, "unavailable")
        response.json.return_value = dict(success=False, code=9201, message="返回数据为空", result=None)
        self.assertEqual(self.source.read("CN", START, END), IpoResult("CN"))

    def test_us_is_estimated_not_confirmed_and_filters_and_deduplicates(self):
        rows = [dict(code="US.TEST", name="Test Corp", list_time="2026-12-10"),
                dict(code="US.OLD", name="Old", list_time="2025-01-01"),
                dict(code="US.UNKNOWN", name="Unknown", list_time="N/A")]
        self.opend.ipos.return_value = rows + rows
        result = self.source.read("US", START, END)
        self.assertEqual([e.kind for e in result.events], ["预计IPO", "预计IPO"])
        self.assertEqual([e.symbol for e in result.events], ["TEST", "UNKNOWN"])
        self.assertEqual(result.status, "ok")
        self.opend.ipos.assert_called_once_with("US")
        self.transport.get.assert_not_called()
        body = render(SETTINGS, (START, END, (result,)), NOW, compact=True)
        self.assertEqual(body, "IPO：暂无申购或上市事项")
        full = render(SETTINGS, (START, END, (result,)), NOW)
        self.assertIn("不含完整历史", full)
        self.assertIn("预计日期", full)



class IpoDigestTest(unittest.TestCase):
    def test_config_defaults_and_only_ipo_is_valid_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "digest.toml"
            path.write_text('enabled=true\nsend_time="11:00"\ntimezone="Asia/Shanghai"\n[ipo_calendar]\n')
            settings = load_digest(path)
            self.assertEqual(settings.ipo_calendar.markets, ("HK", "CN", "US"))
            self.assertTrue(settings.has_content)
            path.write_text(path.read_text() + 'markets=[]\n')
            self.assertFalse(load_digest(path).has_content)

    def test_config_rejects_bad_markets_focus_and_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "digest.toml"
            for value in ('markets=["HK","HK"]', 'markets=["auto"]', 'days_back=-1', 'days_ahead=true',
                          'max_per_market=0', 'focus="HK:12345"', 'focus=["12345"]', 'score=true'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    path.write_text('send_time="11:00"\ntimezone="Asia/Shanghai"\n[ipo_calendar]\n' + value)
                    load_digest(path)

    def test_configured_window_order_and_focus_not_auto_changed(self):
        settings = replace(SETTINGS, ipo_calendar=IpoCalendarSettings(markets=("US", "HK"), focus=("HK:01234",)))
        reader = Mock()
        reader.read.side_effect = lambda market, start, end: IpoResult(market, (IpoEvent("01234", "Company", "上市日期", END),))
        snapshot = collect(settings, reader, NOW)
        self.assertEqual(snapshot[:2], (START, END))
        body = render(settings, snapshot, NOW)
        self.assertLess(body.index("美国IPO"), body.index("香港IPO"))
        self.assertEqual(body.count("* Company"), 1)
        self.assertIn("2026-12-22", body)
        compact = render(settings, snapshot, NOW, compact=True)
        self.assertEqual(compact, "IPO上市：* HKCompany，USCompany")

    def test_compact_subscription_first_market_order_and_no_codes(self):
        results = (
            IpoResult("CN", (IpoEvent("920123", "内地上市", "上市日期", START),
                              IpoEvent("920124", "内地申购", "申购", END))),
            IpoResult("US", (IpoEvent("TICK", "美国申购", "申购", END),
                              IpoEvent("BACK", "美国撤回", "撤回", START))),
            IpoResult("HK", (IpoEvent("01234", "香港上市", "上市日期", START),
                              IpoEvent("02345", "香港申购", "招股日期", END))),
        )
        body = render(SETTINGS, (START, END, results), NOW, compact=True)
        self.assertEqual(body, "IPO申购：HK香港申购，US美国申购，CN内地申购\n"
                              "IPO上市：HK香港上市，CN内地上市")

    def test_compact_excludes_other_events_and_does_not_relabel_expected_ipo(self):
        events = tuple(IpoEvent("CODE", "不应展示的公司", kind, START)
                       for kind in ("撤回", "定价", "缴款", "申报", "预计IPO", "日程待确认"))
        self.assertEqual(render(SETTINGS, (START, END, (IpoResult("US", events),)), NOW,
                                compact=True), "IPO：暂无申购或上市事项")
        mixed = events + (IpoEvent("920123", "申购公司", "申购", START),)
        self.assertEqual(render(SETTINGS, (START, END, (IpoResult("CN", mixed),)), NOW,
                                compact=True), "IPO申购：CN申购公司")

    def test_failure_empty_and_offline_not_conflated(self):
        snapshot = (START, END, (IpoResult("HK", status="unavailable"), IpoResult("CN"),
                                 IpoResult("US", status="offline")))
        body = render(SETTINGS, snapshot, NOW)
        self.assertIn("抓取失败", body)
        self.assertIn("该时段无记录", body)
        self.assertIn("离线预览", body)

    def test_upcoming_dates_first_then_recent_history_without_merit_ranking(self):
        events = (IpoEvent("a", "Older", "申报", START),
                  IpoEvent("b", "Next", "预计IPO", date(2026, 12, 9)),
                  IpoEvent("c", "Recent", "定价", date(2026, 12, 7)),
                  IpoEvent("d", "Later", "预计IPO", date(2026, 12, 10)),
                  IpoEvent("e", "Unknown", "预计IPO", None))
        reader = Mock(read=Mock(return_value=IpoResult("US", events)))
        settings = replace(SETTINGS, ipo_calendar=IpoCalendarSettings(markets=("US",)))
        snapshot = collect(settings, reader, NOW)
        self.assertEqual([e.name for e in snapshot[2][0].events], ["Next", "Later", "Recent", "Older", "Unknown"])

    def test_ipo_only_can_queue_and_offline_never_requests_network(self):
        with tempfile.TemporaryDirectory() as directory, patch("requests.Session.get") as network:
            service = NotificationService(Store(Path(directory) / "notices.sqlite3"), {"test": Mock()})
            self.assertEqual(queue_daily(SETTINGS, service, OfflineQuotes(), NOW, ipo_reader=OfflineIpos()), "queued")
            self.assertEqual(len(service.store.rows()), 1)
            network.assert_not_called()

    def test_all_ipos_follow_quotes_without_omissions(self):
        events = tuple(IpoEvent(str(i), "Long company name " * 10, "申购", START) for i in range(10))
        reader = Mock()
        reader.read.side_effect = lambda market, start, end: IpoResult(market, events)
        settings = replace(SETTINGS, items=(Item("stocks", "NVDA", symbol="NVDA", provider="yahoo", currency="USD"),))
        body = render_message(settings, OfflineQuotes(), NOW, reader)
        self.assertGreater(len(body), 1024)
        self.assertTrue(body.startswith("NVDA：None\nIPO申购："))
        self.assertNotIn("另有", body)
        self.assertEqual(body.count("Long company name"), 300)
        for hidden in ("https://", "Nasdaq", "东方财富", "2026-", "采集", "Asia/Shanghai"):
            self.assertNotIn(hidden, body)
        self.assertIn("HKLong company name", body)
        self.assertIn("USLong company name", body)
        self.assertEqual(reader.read.call_count, 3)
        full = render(settings, (START, END, (IpoResult("US", events),)), NOW, links=True)
        self.assertEqual(full.count("Long company name"), 100)
        self.assertNotIn("另有", full)

    def test_market_failure_does_not_suppress_other_market_or_quotes(self):
        reader = Mock()
        reader.read.side_effect = [IpoResult("HK", status="unavailable"),
                                  IpoResult("CN", (IpoEvent("920123", "公司", "申购", START),)), IpoResult("US")]
        body = render_message(SETTINGS, OfflineQuotes(), NOW, reader)
        self.assertIn("抓取失败", body)
        self.assertIn("CN公司", body)
        self.assertNotIn("920123", body)
        self.assertNotIn("US", body)


if __name__ == "__main__":
    unittest.main()
