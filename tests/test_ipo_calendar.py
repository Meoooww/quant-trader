from datetime import date
import unittest
from unittest.mock import Mock


from quant_trader.data.ipo_calendar import IpoResult, PublicIpos


START, END = date(2026, 12, 1), date(2026, 12, 22)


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
