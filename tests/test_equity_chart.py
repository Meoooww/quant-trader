from html.parser import HTMLParser
import unittest

from quant_trader.monitoring.equity_chart import equity_chart


class IDs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.ids.extend(v for k, v in attrs if k == "id")


class ChartTest(unittest.TestCase):
    def test_default_chart_matches_page_css(self):
        html = equity_chart([dict(ts=1000, value="1000", gap=False)], "1000")
        self.assertIn("equity-chart", IDs(html).ids)
        self.assertNotIn("CHART_ID", html)
        self.assertNotIn("CURRENCY", html)
        self.assertIn("资金额 · USD", html)

    def test_multiple_charts_have_independent_controls(self):
        points = [dict(ts=1000, value="1000", gap=False)]
        first = equity_chart(points, "1000", chart_id="btc", currency="USDT")
        second = equity_chart(points, "1000", chart_id="paxg", currency="USDT")
        ids = IDs(first + second).ids
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("document.querySelectorAll", first + second)
        self.assertIn("资金额 · USDT", first)


if __name__ == "__main__":
    unittest.main()
