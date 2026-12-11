from dataclasses import replace
from datetime import date, datetime, time, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests

from quant_trader.data.ipo_calendar import IpoEvent, IpoResult, OfflineIpos, PublicIpos, months, parse_hk
from quant_trader.notifications.daily_digest import OfflineQuotes, queue_daily, render_message
from quant_trader.notifications.digest_config import DigestSettings, IpoCalendarSettings, Item, load_digest
from quant_trader.notifications.ipo_digest import collect, render
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


NOW = datetime(2026, 12, 8, 3, tzinfo=timezone.utc)
START, END = date(2026, 12, 1), date(2026, 12, 22)
SETTINGS = DigestSettings(True, time(11), ZoneInfo("Asia/Shanghai"), (), IpoCalendarSettings())


def html(rows, next_page=None):
    headings = ("序号", "股票代码", "股票名称", "招股价", "招股日期", "上市日期")
    header = "".join(f"<td>{h}</td>" for h in headings)
    body = "".join("<tr>" + "".join(f"<td><span>{c}</span></td>" for c in row) + "</tr>" for row in rows)
    link = f'<a href="ipolist_{next_page}.html?code=">下一页</a>' if next_page else ""
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>{link}"


def cn_row(**kwargs):
    return dict(SECURITY_CODE="920123", SECURITY_NAME="测试北交所公司", APPLY_DATE="2026-12-09 00:00:00",
                BALLOT_PAY_DATE=None, LISTING_DATE=None, **kwargs)


def cn_payload(rows, pages=1):
    return dict(success=True, result=dict(data=rows, pages=pages))


def us_payload(month=12):
    return dict(status={"rCode": 200}, data={"year": 2026, "month": month,
        "upcoming": {"upcomingTable": {"rows": None}},
        "priced": {"rows": None}, "filed": {"rows": None}, "withdrawn": {"rows": None}})


class IpoSourcesTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.source = PublicIpos(self.transport)
        self.addCleanup(self.source.close)

    def test_hk_dates_and_html_entities(self):
        text = html([(1, "01234", "Company &amp; Sons", "10.00", "2026-12-02", "2026-12-10")])
        rows, next_page = parse_hk(text)
        self.assertEqual(rows[0], ("01234", "Company & Sons", date(2026, 12, 2), date(2026, 12, 10)))
        self.assertIsNone(next_page)
        self.transport.get.return_value.text = text
        result = self.source.read("HK", START, END)
        self.assertEqual([e.kind for e in result.events], ["招股日期", "上市日期"])
        self.assertEqual(result.status, "ok")

    def test_hk_follows_pages_until_verified_older_listing_date(self):
        first = Mock(text=html([(1, "01234", "First", "-", "2026-12-01", "2026-12-10")], 2))
        second = Mock(text=html([(2, "02345", "Second", "-", "2026-11-01", "2026-11-10")], 3))
        self.transport.get.side_effect = [first, second]
        result = self.source.read("HK", START, END)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 2)
        self.assertEqual(self.transport.get.call_count, 2)
        self.assertIn("ipolist_2.html", self.transport.get.call_args.args[0])

    def test_hk_antibot_page_is_unavailable_not_no_ipos(self):
        self.transport.get.return_value.text = "<html>Access denied</html>"
        self.assertEqual(self.source.read("HK", START, END).status, "unavailable")
        self.transport.get.return_value.text = html([])
        self.assertEqual(self.source.read("HK", START, END), IpoResult("HK"))

    def test_hk_partial_page_failure_retains_earlier_results(self):
        self.transport.get.side_effect = [Mock(text=html([(1, "01234", "First", "-", "2026-12-01", "2026-12-10")], 2)),
                                          requests.Timeout()]
        result = self.source.read("HK", START, END)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.events), 2)

    def test_hk_missing_dates_not_invented(self):
        self.transport.get.return_value.text = html([(1, "01234", "Company", "-", "-", "-")])
        result = self.source.read("HK", START, END)
        self.assertEqual(result.events, (IpoEvent("01234", "Company", "日程待确认", None),))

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

    def test_us_keeps_expected_priced_filed_and_withdrawn_semantics(self):
        payload = us_payload()
        row = dict(companyName="Test Corp", proposedTickerSymbol="TEST")
        payload["data"]["upcoming"]["upcomingTable"]["rows"] = [dict(row, expectedPriceDate="12/20/2026")]
        payload["data"]["priced"]["rows"] = [dict(row, pricedDate="12/08/2026")]
        payload["data"]["filed"]["rows"] = [dict(row, filedDate="12/01/2026")]
        payload["data"]["withdrawn"]["rows"] = [dict(row, proposedTickerSymbol=None, withdrawDate="12/05/2026")]
        self.transport.get.return_value.json.return_value = payload
        result = self.source.read("US", START, END)
        self.assertEqual([e.kind for e in result.events], ["申报", "撤回", "定价", "预计IPO"])
        self.assertNotIn("上市", " ".join(e.kind for e in result.events))

    def test_us_calendar_crosses_months_and_deduplicates(self):
        first, second = us_payload(11), us_payload(12)
        row = dict(companyName="Test Corp", proposedTickerSymbol="TEST", expectedPriceDate="12/10/2026")
        for payload in (first, second):
            payload["data"]["upcoming"]["upcomingTable"]["rows"] = [row]
        self.transport.get.side_effect = [Mock(json=Mock(return_value=first)), Mock(json=Mock(return_value=second))]
        result = self.source.read("US", date(2026, 11, 28), END)
        self.assertEqual(len(result.events), 1)
        self.assertEqual([c.kwargs["params"]["date"] for c in self.transport.get.call_args_list], ["2026-11", "2026-12"])
        self.assertEqual(list(months(date(2026, 12, 30), date(2027, 1, 2))), ["2026-12", "2027-01"])

    def test_us_empty_missing_and_wrong_month_are_distinct(self):
        response = self.transport.get.return_value
        response.json.return_value = us_payload()
        self.assertEqual(self.source.read("US", START, END), IpoResult("US"))
        response.json.return_value = us_payload(11)
        self.assertEqual(self.source.read("US", START, END).status, "unavailable")
        response.json.return_value = dict(status={"rCode": 200}, data=None)
        self.assertEqual(self.source.read("US", START, END).status, "unavailable")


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
        self.assertTrue(body.startswith("NVDA：暂无数据\nIPO申购："))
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
