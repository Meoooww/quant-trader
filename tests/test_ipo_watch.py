from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D, ROUND_HALF_UP
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from quant_trader.data.cibo import Cibo, CiboError, IpoCandidate
from quant_trader.data.ipo_calendar import IpoEvent, IpoResult
from quant_trader.data.ipo_valuation import ValuationData
from quant_trader.data.digest_quotes import Quote
from quant_trader.notifications import digest_delivery
from quant_trader.notifications.ipo_watch import Reports, collect, latest_report, money_range, queue_report, render
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store
from quant_trader.strategies.ipo_config import load_ipo
from quant_trader.strategies.ipo_hk import annual_financials, evaluate, funded_plans, sale_prices, subscription_tiers


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/ipo_cibo"
NOW = datetime(2026, 12, 11, 6, 30, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.settings = replace(load_ipo(ROOT / "configs/examples/ipo-hk.toml"), enabled=True)
        self.p = json.loads((FIXTURE / "prospectus.json").read_text())
        self.pred = json.loads((FIXTURE / "predict.json").read_text())
        self.candidate = IpoCandidate("HK", "06800", "晶存科技")
        self.market = Mock(evidence={})
        self.market.fx.return_value = D("1.1")

    def evaluate(self, rule=None):
        settings = replace(self.settings, rules={"06800": rule or {}})
        return evaluate(self.candidate, self.p, self.pred, settings, self.market, NOW)


class ModelTest(Base):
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

    def test_shared_valuation_keeps_ps_when_company_is_loss_making(self):
        self.settings = replace(self.settings, valuation={"pe": D(12), "ps": D(1)})
        income = next(s for s in self.p["financial_view"]["statements"] if s["type"] == "income")
        row = next(r for r in income["rows"] if r["key"] == "net_profit_attributable")
        row["cells"] = [-1] * len(income["periods"])
        result = self.evaluate()
        self.assertEqual([v["method"] for v in result["valuations"]], ["ps"])
        self.assertTrue(any(issue.startswith("PE：") for issue in result["issues"]))

    def test_message_uses_each_stock_name_size_and_actual_deadline(self):
        for name, end, cap, size in (("甲公司", "2026-12-15", 1_000_000, "小票"),
                                     ("乙公司", "2026-12-18", 1_000_000_000, "大票")):
            with self.subTest(name=name):
                self.candidate = IpoCandidate("HK", "06800", name)
                self.p["details"].update(offer_period_end=end, total_shares_post_ipo=cap)
                body = render([self.evaluate()])
                self.assertEqual(body.splitlines()[0], f"{size}：HK-{name}（{end[5:]}截止）")
                self.assertEqual(len(body.splitlines()), 3)

    def test_actual_cibo_uses_margin_forecast_not_220_model(self):
        result = self.evaluate()
        self.assertEqual(result["size"], "大票")
        self.assertEqual(result["allocation"]["forecast_multiple"], D("9.4"))
        self.assertAlmostEqual(result["allocation"]["a_average_rate"], D(1) / D("9.4") * D("2.25"))
        self.assertEqual(result["allocation"]["predicted_demand_hkd"], D("1003168000"))
        self.assertEqual(result["issues"], ["待配置估值同行"])
        self.market.fx.assert_not_called()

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
        self.assertIn("待人工复查风险", result["decision"])

    def test_missing_or_stale_margin_does_not_become_zero_probability(self):
        for change in ({"forecast_final_multiple": 0}, {"observed_at": "2026-12-01 14:00"},
                       {"observed_at": "2026-12-12 14:00"}):
            with self.subTest(change=change):
                self.pred["data"]["margin_dynamics"].update(change)
                result = self.evaluate({"methods": ["pe"], "pe_range": [10, 12]})
                self.assertIsNone(result["allocation"])
                self.assertTrue(result["valuations"])
                self.assertIn("甲组平均中签概率：待补数据", render([result]))

    def test_mismatching_ipo_terms_do_not_use_forecast(self):
        self.pred["data"]["hk_public_shares"] = 1
        self.assertIsNone(self.evaluate()["allocation"])

    def test_reallocation_scenario_and_personal_expected_shares(self):
        base = self.evaluate()["allocation"]["a_average_rate"]
        result = self.evaluate({"reallocated_shares": 232000, "application_shares": 1000})
        rate = result["allocation"]["a_average_rate"]
        self.assertEqual(rate, base * D("1.5"))
        self.assertEqual(result["allocation"]["personal_expected_shares"], rate * 1000)
        self.assertNotIn("winning_probability", result)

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

    def test_closed_subscription_not_evaluated(self):
        self.p["details"]["offer_period_end"] = "2026-12-10"
        result = self.evaluate()
        self.assertEqual(result["status"], "closed")
        self.assertIsNone(result["allocation"])
        self.assertNotIn("晶存", render([result]))

    def test_non_hk_does_not_inherit_hk_rules(self):
        result = evaluate(IpoCandidate("US", "ABC", "ABC"), {}, {}, self.settings, self.market, NOW)
        self.assertEqual(result["status"], "missing_rule")
        self.assertIsNone(result["allocation"])

    def test_size_boundaries(self):
        self.p["details"]["price_upper"] = 200
        self.pred["data"]["price"] = 200
        for cap, expected in [(2000000000, "小票"), (2000000200, "中票"), (8000000000, "中票"), (8000000200, "大票")]:
            self.p["details"]["total_shares_post_ipo"] = cap // 200
            self.assertEqual(self.evaluate()["size"], expected)

    def test_document_profit_example_and_insufficient_budget(self):
        self.p['details'].update(price_upper=1.55, lot_size=1000, total_shares_post_ipo=580000000,
                                 hk_initial_shares=14500000, subscription_tiers='[{"shares":1000}]')
        self.p['financial_view'] = {'unit':'thousand', 'currency':'HKD', 'statements':[
            {'type':'income', 'periods':['2025'], 'rows':[
                {'key':'net_profit_attributable', 'cells':['58000']},
                {'key':'revenue','cells':['580000']}]}]}
        self.pred['data'].update(price=1.55, lot_size=1000, hk_public_shares=14500000)
        self.market.fx.return_value = D(1)
        result = self.evaluate({'methods':['pe'], 'pe_range':[14.3,15.7]})
        cash = result['valuations'][0]['profits']['cash']
        finance = result['valuations'][0]['profits']['financing']
        self.assertEqual([x.quantize(D('.01'), rounding=ROUND_HALF_UP) for x in cash], [D('-164.20'),D('-24.41')])
        self.assertEqual([x.quantize(D('.01'), rounding=ROUND_HALF_UP) for x in finance], [D('-259.20'),D('-119.41')])
        self.assertEqual(money_range(cash), '-164.20～-24.41')
        self.settings.raw['account']['capital_hkd'] = 1
        result = self.evaluate({'methods':['pe'], 'pe_range':[14.3,15.7]})
        self.assertIn('预算不足以申请最小档位', result['issues'])
        self.assertIn('预算不足', render([result]))


class ValuationDataTest(Base):
    def test_snapshot_pe_and_price_reuse_and_reject_old_quotes(self):
        with patch('quant_trader.data.ipo_valuation.OpenD') as factory:
            factory.return_value.snapshot.return_value = [dict(code='HK.00001',last_price=5,pe_ratio=12,
                                                              update_time='2026-12-11 14:05:00')]
            market = ValuationData(self.settings, NOW)
            self.addCleanup(market.close)
            self.assertEqual(market.price('HK.00001'),D(5))
            self.assertEqual(market.pe('HK.00001'),D(12))
            factory.return_value.snapshot.assert_called_once()
            market.now = NOW + timedelta(days=10)
            with self.assertRaises(ValueError):
                market.snapshot('HK.00002')

    def test_fx_direction_staleness_manual_and_offline(self):
        with patch('quant_trader.data.ipo_valuation.PublicQuotes') as factory:
            factory.return_value.read.return_value = Quote(D('1.1'),'HKD',NOW,'test')
            market = ValuationData(self.settings,NOW)
            self.addCleanup(market.close)
            self.assertEqual(market.fx('CNY',{}),D('1.1'))
            self.assertEqual(factory.return_value.read.call_args.args[0].symbol,'CNYHKD=X')
            self.assertEqual(market.fx('HKD',{}),D(1))
            with self.assertRaises(ValueError):
                market.fx('CNY', {'hkd_per_cny':1.1,'fx_as_of':'2026-01-01T00:00:00+08:00'})
            offline = ValuationData(self.settings,NOW,offline=True)
            self.addCleanup(offline.close)
            with self.assertRaises(ValueError):
                offline.fx('CNY',{})


class FetchTest(Base):
    def test_archive_captures_shared_valuation_values(self):
        settings = replace(self.settings, valuation={"pe": D(12), "ps": D(1)})
        report, _ = collect(settings, None, self.market, NOW, replay=FIXTURE)
        self.assertEqual(report["settings"]["valuation"], {"pe": D(12), "ps": D(1)})
        self.assertEqual(report["results"][0]["rule"]["multiple_source"], "全局统一假设")
        self.assertTrue(report["body"].startswith(
            "PE = 12，PS = 1\n（一手净利润采用非A+H估值，PE、PS为预设值）\n\n大票：HK-"))
        self.assertTrue(render([], valuation={"pe": D("15.5"), "ps": D("2.0")}).startswith(
            "PE = 15.5，PS = 2\n"))

    def test_retry_pacing_and_identity(self):
        session = Mock()
        bad = Mock(status_code=429, headers={"Retry-After": "3"})
        good = Mock(status_code=200, headers={})
        good.json.return_value = self.p
        session.get.side_effect = [bad, good]
        sleep = Mock()
        client = Cibo(session, sleep=sleep, clock=lambda: 10)
        self.assertEqual(client.prospectus("06800")["stock_code"], "06800")
        self.assertEqual(session.get.call_count, 2)
        self.assertTrue(sleep.called)
        self.assertIn("/api/stocks/06800/prospectus", client.responses)
        with self.assertRaises(CiboError):
            Cibo(Mock(get=Mock(side_effect=requests.Timeout())), sleep=Mock()).prospectus("06800")

    def test_list_filters_dates_and_explicit_codes(self):
        client = Cibo(Mock(), sleep=Mock())
        client.get = Mock(return_value={"stocks": [
            {"code": "06800", "name": "晶存", "listing_status": "prelisting", "listing_date": 20261218},
            {"code": "00001", "name": "Old", "listing_status": "listed", "listing_date": 20261201},
        ]})
        self.assertEqual([c.code for c in client.candidates(NOW.date())], ["06800"])
        self.assertEqual([c.code for c in client.candidates(NOW.date(), codes=["00001"])], ["00001"])
        with self.assertRaises(CiboError):
            client.candidates(NOW.date(), codes=["99999"])

    def test_offline_replay_does_not_call_network(self):
        report, raw = collect(self.settings, None, self.market, NOW, replay=FIXTURE)
        self.assertEqual(report["results"][0]["allocation"]["forecast_multiple"], D("9.4"))
        self.assertEqual(len(raw["cibo"]), 2)

    def test_one_stock_failure_retains_other_result(self):
        client = Mock(responses={})
        client.candidates.return_value = [self.candidate, IpoCandidate("HK", "00001", "Other")]
        client.prospectus.side_effect = [self.p, CiboError("failure")]
        client.predict.side_effect = [self.pred, CiboError("failure")]
        report, _ = collect(self.settings, client, self.market, NOW)
        self.assertEqual(len(report["results"]), 2)
        self.assertIsNotNone(report["results"][0]["allocation"])
        self.assertTrue(report["errors"])

    def test_shared_market_collection_preserves_local_schedules(self):
        calendar = Mock()
        calendar.read.return_value = IpoResult("CN", (IpoEvent("123456", "Example", "申购", NOW.date()),))
        report, raw = collect(replace(self.settings, markets=("CN",)), None, self.market, NOW, calendar)
        self.assertEqual(report["results"][0]["status"], "missing_rule")
        self.assertIn("CN", raw["calendar"])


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

    def test_daily_restart_dedup_and_no_fetch_before_schedule(self):
        state, _ = queue_report(self.settings, self.service, self.reports, self.fetch, NOW - timedelta(hours=6))
        self.assertEqual(state, "not_due")
        self.fetch.assert_not_called()
        state, notice = queue_report(self.settings, self.service, self.reports, self.fetch, NOW)
        self.assertEqual(state, "queued")
        resumed = NotificationService(Store(self.service.store.path), {"test": self.channel})
        self.assertEqual(queue_report(self.settings, resumed, self.reports, self.fetch, NOW)[0], "already_queued")
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(notice.title, "港股IPO")
        self.assertNotIn("本地接收", notice.body)

    def test_fetch_failure_not_marked_sent_and_can_recover(self):
        self.report["errors"] = ["network"]
        self.assertEqual(queue_report(self.settings, self.service, self.reports, self.fetch, NOW)[0], "data_error")
        self.assertFalse(self.service.store.rows())
        self.report["errors"] = []
        self.assertEqual(queue_report(self.settings, self.service, self.reports, self.fetch, NOW)[0], "queued")

    def test_store_failure_keeps_same_daily_identity_for_retry(self):
        real = self.service.publish
        self.service.publish = Mock(return_value=False)
        with self.assertRaises(RuntimeError):
            queue_report(self.settings, self.service, self.reports, self.fetch, NOW)
        self.service.publish = real
        self.assertEqual(queue_report(self.settings, self.service, self.reports, self.fetch, NOW)[0], "queued")

    def test_midnight_collection_does_not_send_yesterdays_result(self):
        state, _ = queue_report(self.settings, self.service, self.reports, self.fetch, NOW,
                                clock=lambda: NOW + timedelta(days=1))
        self.assertEqual(state, "date_changed")
        self.assertFalse(self.service.store.rows())

    def test_oversized_message_lossless_and_duplicate_part_ids(self):
        self.report["body"] = "晶存科技\n" * 800
        state, notice = queue_report(self.settings, self.service, self.reports, self.fetch, NOW)
        self.assertEqual(state, "queued")
        parts = digest_delivery.split_notice(notice)
        self.assertEqual("".join(p.body for p in parts), self.report["body"])
        self.assertEqual(len(self.service.store.rows()), len(parts))

    def test_raw_retention_and_summary_survives(self):
        original = self.reports.save(self.report, self.raw, "scheduled", NOW - timedelta(days=8))
        self.reports.save(self.report, self.raw, "preview", NOW)
        with self.reports.connect() as db:
            row = db.execute("SELECT report,raw FROM reports WHERE id=?", (original["id"],)).fetchone()
        self.assertIsNone(row[1])
        self.assertIn("9.4", row[0])
        self.assertEqual(latest_report(self.reports.path)["day"], NOW.date().isoformat())


class ConfigTest(Base):
    def test_shared_valuation_relative_path_reload_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "ipo.toml"
            shared = root / "settings" / "hk-ipo.toml"
            shared.parent.mkdir()
            path.write_text('valuation_config = "settings/hk-ipo.toml"\n' +
                            (ROOT / "configs/examples/ipo-hk.toml").read_text())
            with self.assertRaises(FileNotFoundError):
                load_ipo(path)
            for pe in (12, 15):
                shared.write_text(f"pe = {pe}\nps = 1.0\n")
                self.assertEqual(load_ipo(path).valuation, {"pe": D(pe), "ps": D(1)})
            for invalid in ('pe = 0\nps = 1', 'pe = -1\nps = 1', 'pe = true\nps = 1',
                            'pe = nan\nps = 1', 'pe = 12', 'pe = 12\nps = 1\nother = 2'):
                with self.subTest(invalid=invalid):
                    shared.write_text(invalid)
                    with self.assertRaises(ValueError):
                        load_ipo(path)

    def test_template_disabled_and_existing_minimal_fees_remain_valid(self):
        self.assertFalse(load_ipo(ROOT / "configs/examples/ipo-hk.toml").enabled)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ipo.toml"
            base = (ROOT / "configs/examples/ipo-hk.toml").read_text().split("[watch]")[0]
            path.write_text(base)
            self.assertFalse(load_ipo(path).enabled)
            for extra in ['[watch]\nenabled = "true"', '[watch]\nsend_time="25:00"',
                          '[watch]\ncodes=[6800]', '[stocks."06800"]\nreallocated_shares=100',
                          '[stocks."06800"]\npe_range=[15,10]', '[stocks."06800"]\nhkd_per_cny=1.1']:
                path.write_text(base + extra)
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    load_ipo(path)


if __name__ == "__main__":
    unittest.main()
