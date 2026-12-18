from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from quant_trader.data.cibo import IpoCandidate
from quant_trader.notifications.ipo_watch import Reports, collect, latest_report, queue_report, render
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store
from quant_trader.strategies.ipo_config import load_ipo
from quant_trader.strategies.ipo_hk import annual_financials, evaluate, funded_plans, sale_prices, subscription_tiers


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/ipo_cibo"
NOW = datetime(2026, 12, 11, 6, 30, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.settings = replace(load_ipo(ROOT / "configs/examples/ipo.toml"), enabled=True, valuation={})
        self.p = json.loads((FIXTURE / "prospectus.json").read_text())
        self.pred = json.loads((FIXTURE / "predict.json").read_text())
        self.candidate = IpoCandidate("HK", "06800", "晶存科技")
        self.market = Mock(evidence={})
        self.market.fx.return_value = D("1.1")

    def evaluate(self, rule=None):
        settings = replace(self.settings, rules={"06800": rule or {}})
        return evaluate(self.candidate, self.p, self.pred, settings, self.market, NOW)


class ModelTest(Base):
    def test_automatic_peer_multiples_override_fixed_rules_and_expose_missing_data(self):
        settings = replace(self.settings, valuation={"mode": "peer_median"},
                           rules={"06800": {"pe_range": [999, 999], "ps_range": [999, 999]}})
        self.market.peer_multiple.return_value = (D(10), {"valid_count": 8, "multiple_source": "同行同规模中位数"})
        result = evaluate(self.candidate, self.p, self.pred, settings, self.market, NOW)
        self.assertEqual(result["valuations"][0]["inputs"]["multiple_low"], D(10))
        self.market.peer_multiple.assert_any_call("HK.06800", D(24564000000), "pe", industry=None)
        text = render([result], valuation=settings.valuation)
        self.assertIn("同规模中位数", text)
        self.assertIn("PE = 10.00, PS = 10.00", text)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("大票：HK-"))
        self.assertTrue(lines[1].startswith("甲组平均中签概率："))
        self.assertTrue(lines[2].startswith("一手净利润："))
        self.assertEqual(lines[3], "PE = 10.00, PS = 10.00")
        self.assertEqual(lines[-1], "(一手净利润，采用非A+H，PE,PS取同规模中位数)")
        self.assertNotIn("预设", text)
        second = {**result, "name": "第二家公司"}
        combined = render([result, second], valuation=settings.valuation)
        self.assertEqual(combined.count("PE = 10.00, PS = 10.00"), 2)
        self.assertEqual(combined.count("(一手净利润，采用非A+H，PE,PS取同规模中位数)"), 1)
        self.assertEqual(len(combined.split("\n\n")[1].splitlines()), 4)
        self.market.peer_multiple.side_effect = ValueError("待补行业：富途未提供新股行业板块")
        result = evaluate(self.candidate, self.p, self.pred, settings, self.market, NOW)
        self.assertEqual(result["valuations"], [])
        self.assertTrue(any("待补行业" in issue for issue in result["issues"]))
        self.assertIn("PE = None, PS = None", render([result], valuation=settings.valuation))
        self.assertIn("一手净利润：None", render([result], valuation=settings.valuation))

    def test_shared_valuation_applies_to_all_codes_and_overrides_stock_multiples(self):
        overrides = {"methods": ["ah"], "pe_range": [99, 100], "pe_peers": ["HK.00001"]}
        settings = replace(self.settings, valuation={"pe": D(12), "ps": D(1)},
                           rules={"06800": overrides})
        for code in ("06800", "01234"):
            with self.subTest(code=code):
                prospectus, prediction = deepcopy(self.p), deepcopy(self.pred)
                prospectus["stock_code"] = prediction["data"]["stock_code"] = code
                result = evaluate(IpoCandidate("HK", code, "示例公司"), prospectus,
                                  prediction, settings, self.market, NOW)
                self.assertEqual(result["status"], "ok")
                self.assertEqual([v["method"] for v in result["valuations"]], ["pe", "ps"])
                for value, multiple in zip(result["valuations"], (D(12), D(1))):
                    self.assertEqual(value["inputs"]["multiple_low"], multiple)
                    self.assertEqual(value["inputs"]["multiple_high"], multiple)
                    self.assertEqual(value["inputs"]["multiple_source"], "全局统一假设")
                    self.assertEqual(value["sale_price_low"], value["inputs"]["per_share_hkd"] * multiple)
                self.assertNotIn("待配置估值同行", render([result]))
        self.market.pe.assert_not_called()
        self.assertEqual(overrides["pe_range"], [99, 100])

    def test_annual_attributable_profit_units_and_half_year(self):
        financial = annual_financials(self.p, {})
        self.assertEqual(financial["year"], "2025")
        self.assertEqual(financial["net_profit_attributable"], D("878840000"))
        self.assertEqual(financial["revenue"], D("5919483000"))
        self.assertEqual(financial["currency"], "CNY")
        with self.assertRaises(ValueError):
            annual_financials(self.p, {"financial_year": 2026})

    def test_pe_converts_cny_to_hkd_and_preserves_cash_financing_costs(self):
        result = self.evaluate({"methods": ["pe"], "pe_range": [10, 12]})
        self.assertEqual(result["status"], "ok")
        val = result["valuations"][0]
        low = D("878840000") * D("1.1") / D("106800000") * 10
        self.assertEqual(val["sale_price_low"], low)
        expected = (low - 230) * 50 - 230 * 50 * D("0.011") - low * 50 * D("0.0015") - 20 - 5
        self.assertEqual(val["profits"]["cash"][0], expected)
        self.assertEqual(val["profits"]["cash"][0] - val["profits"]["financing"][0], D(95))
        self.market.pe.return_value = D(10)
        peer = self.evaluate({"methods": ["pe"], "pe_peers": ["HK.00001"]})
        self.assertEqual(peer["valuations"][0]["sale_price_low"], low)

    def test_missing_or_stale_margin_does_not_become_zero_probability(self):
        original = deepcopy(self.pred)
        for change in ({"forecast_final_multiple": 0}, {"observed_at": "2026-12-01 14:00"},
                       {"observed_at": "2026-12-12 14:00"}):
            with self.subTest(change=change):
                self.pred = deepcopy(original)
                self.pred["data"]["margin_dynamics"].update(change)
                result = self.evaluate({"methods": ["pe"], "pe_range": [10, 12]})
                self.assertIsNone(result["allocation"])
                self.assertTrue(result["valuations"])
                self.assertIn("甲组平均中签概率：None", render([result]))

    def test_mismatching_ipo_terms_do_not_use_forecast(self):
        self.pred["data"]["hk_public_shares"] = 1
        self.assertIsNone(self.evaluate()["allocation"])

    def test_a_h_formula_and_live_peer_discount(self):
        self.market.price.side_effect = lambda code: {"SH.600000": D(9), "SH.600001": D(10), "HK.00001": D("5.5")}[code]
        self.market.fx.return_value = D(1) / D("0.9")
        low, high, _ = sale_prices("ah", self.p, {"a_symbol": "SH.600000", "ah_discount_range": [0.45, 0.53]}, self.market, D(1))
        self.assertAlmostEqual(low, D("4.7"))
        self.assertAlmostEqual(high, D("5.5"))
        low, high, _ = sale_prices("ah", self.p, {"a_symbol": "SH.600000", "ah_peers": [{"a": "SH.600001", "h": "HK.00001"}]}, self.market, D(1))
        self.assertAlmostEqual(low, D("4.95"))
        self.assertEqual(low, high)

    def test_ps_and_independent_valuation_failure(self):
        result = self.evaluate({"methods": ["pe", "ps"], "ps_range": [2, 3]})
        self.assertEqual(len(result["valuations"]), 1)
        self.assertEqual(result["valuations"][0]["method"], "ps")
        self.assertTrue(any("PE" in msg for msg in result["issues"]))

    def test_legal_tiers_come_from_prospectus_not_generated_list(self):
        self.p["all_tiers"] = [{"shares": 22500}]
        self.assertNotIn(D(22500), subscription_tiers(self.p, D(50)))
        self.p["details"]["subscription_tiers"] = None
        with self.assertRaises(ValueError):
            subscription_tiers(self.p, D(50))

    def test_financing_interest_budget_and_loan_limit(self):
        raw = deepcopy(self.settings.raw)
        raw["financing"].update(annual_interest_rate=0.1, max_loan_hkd=100000)
        plans = funded_plans(self.p, D(230), D(50), raw)
        self.assertGreater(plans["financing"]["interest"], 0)
        self.assertLessEqual(plans["financing"]["loan"], D(100000))
        self.assertLessEqual(plans["financing"]["own_cash"], D(200000))


class DeliveryTest(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.reports = Reports(root / "reports.sqlite3")
        self.channel = Mock()
        self.service = NotificationService(Store(root / "notices.sqlite3"), {"test": self.channel})
        self.service.logger = Mock()
        self.report, self.raw = collect(self.settings, None, self.market, NOW, replay=FIXTURE)
        self.fetch = Mock(return_value=(self.report, self.raw))

    def test_fetch_failure_not_marked_sent_and_can_recover(self):
        self.report["errors"] = ["network"]
        self.assertEqual(queue_report(self.settings, self.service, self.reports, self.fetch, NOW)[0], "data_error")
        self.assertFalse(self.service.store.rows())
        self.report["errors"] = []
        self.assertEqual(queue_report(self.settings, self.service, self.reports, self.fetch, NOW)[0], "queued")

    def test_crossing_midnight_archives_without_consuming_the_next_day(self):
        local = NOW.astimezone(self.settings.timezone).replace(hour=23, minute=59, second=59)
        state, _ = queue_report(self.settings, self.service, self.reports, self.fetch, local,
                                clock=lambda: local + timedelta(seconds=2))
        self.assertEqual(state, "date_changed")
        self.assertFalse(self.service.store.rows())
        archived = latest_report(self.reports.path)
        state, notice = queue_report(self.settings, self.service, self.reports, self.fetch, NOW + timedelta(days=1))
        self.assertEqual(state, "queued")
        self.assertNotEqual(archived["notification_id"], notice.event_id)
        self.assertEqual(latest_report(self.reports.path)["notification_id"], notice.event_id)

    def test_raw_retention_and_summary_survives(self):
        original = self.reports.save(self.report, self.raw, "scheduled", NOW - timedelta(days=8))
        self.reports.save(self.report, self.raw, "preview", NOW)
        with self.reports.connect() as db:
            row = db.execute("SELECT report,raw FROM reports WHERE id=?", (original["id"],)).fetchone()
        self.assertIsNone(row[1])
        self.assertIn("9.4", row[0])
        self.assertEqual(latest_report(self.reports.path)["day"], NOW.date().isoformat())


class ConfigTest(Base):
    def test_automatic_peer_config_validates_count_and_cap_range(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ipo.toml"
            base = (ROOT / "configs/examples/ipo.toml").read_text().split("[ipo.valuation]")[0]
            prefix = base + '[ipo.valuation]\nmode = "peer_median"\n'
            path.write_text(prefix)
            self.assertEqual(load_ipo(path).valuation,
                             {"mode": "peer_median", "peer_count": 10, "cap_ratio": D(2), "min_peers": 3})
            for invalid in ('peer_count = 2', 'cap_ratio = 1', 'min_peers = 11', 'pe = 12', 'peer_count = true'):
                path.write_text(prefix + invalid + '\n')
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    load_ipo(path)

    def test_shared_valuation_reload_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ipo.toml"
            base = (ROOT / "configs/examples/ipo.toml").read_text().split("[ipo.valuation]")[0]
            for pe in (12, 15):
                path.write_text(base + f"[ipo.valuation]\npe = {pe}\nps = 1.0\n")
                self.assertEqual(load_ipo(path).valuation, {"pe": D(pe), "ps": D(1)})
            for invalid in ('pe = 0\nps = 1', 'pe = -1\nps = 1', 'pe = true\nps = 1',
                            'pe = nan\nps = 1', 'pe = 12', 'pe = 12\nps = 1\nother = 2'):
                with self.subTest(invalid=invalid):
                    path.write_text(base + "[ipo.valuation]\n" + invalid)
                    with self.assertRaises(ValueError):
                        load_ipo(path)
