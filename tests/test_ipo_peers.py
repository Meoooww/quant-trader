from decimal import Decimal as D
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock
import unittest

from quant_trader.data.ipo_valuation import ValuationData
from quant_trader.notifications.ipo_watch import dumps
from quant_trader.strategies.ipo_config import load_ipo
from quant_trader.strategies.ipo_peers import nearest_peers, peer_median


class PeerSelectionTest(unittest.TestCase):
    def test_relative_distance_bounds_and_self_exclusion(self):
        rows = [{"symbol": code, "market_cap": cap} for code, cap in (
            ("HK.00001", 100), ("HK.00002", 50), ("HK.00003", 200),
            ("HK.00004", 80), ("HK.00005", 125), ("HK.00006", 201),
            ("HK.00007", 0), ("HK.00008", "NaN"), ("US.X", 100))]
        result = nearest_peers(rows, 100, exclude="HK.00001", count=3)
        self.assertEqual([r["symbol"] for r in result], ["HK.00004", "HK.00005", "HK.00002"])
        self.assertEqual(result[0]["cap_distance"], D("1.25"))
        self.assertEqual(len(nearest_peers(rows, 100, exclude="HK.00001")), 4)

    def test_median_filters_invalid_values_without_replacing_cohort(self):
        selected = [{"symbol": f"HK.{n:05}"} for n in range(1, 8)]
        values = dict(zip((r["symbol"] for r in selected), [2, 10, 14, 1000, -3, 0, "NaN"]))
        multiple, used = peer_median(selected, values)
        self.assertEqual(multiple, D(12))
        self.assertEqual(len(used), 4)
        values["HK.00003"] = None
        values["HK.00004"] = None
        values["HK.99999"] = 20
        with self.assertRaisesRegex(ValueError, "实际 2 家"):
            peer_median(selected, values)


class PeerDataTest(unittest.TestCase):
    def setUp(self):
        self.settings = replace(load_ipo(Path(__file__).resolve().parents[1] / "configs/examples/setting.toml"),
                                valuation={"mode": "peer_median", "peer_count": 10, "cap_ratio": D(2), "min_peers": 3})
        self.market = ValuationData(self.settings, datetime(2026, 12, 12, tzinfo=timezone.utc))
        self.addCleanup(self.market.close)
        self.market.opend = Mock()
        self.market.opend.query.side_effect = self.query
        self.no_industry = False
        self.stale = False
        self.ps_error = False

    def query(self, method, *args, **kwargs):
        if method == "get_plate_list":
            return [{"code": "HK.LIST1", "plate_name": "半导体"},
                    {"code": "HK.LIST2", "plate_name": "半导体设备与材料"}]
        if method == "get_owner_plate":
            return [{"code": "HK.99999", "plate_code": "HK.LIST1", "plate_name": "行业",
                     "plate_type": "OTHER" if self.no_industry else "INDUSTRY"}]
        if method == "get_plate_stock":
            return [{"code": f"HK.{n:05}", "stock_type": "STOCK"} for n in range(1, 5)]
        if method == "get_market_snapshot":
            return [{"code": f"HK.{n:05}", "name": str(n), "equity_valid": True, "suspension": False,
                     "listing_date": "2020-01-01", "update_time": "2026-12-01 16:00:00" if self.stale else "2026-12-11 16:00:00",
                     "total_market_val": 100 + n, "pe_ttm_ratio": n * 10} for n in range(1, 5)]
        if method == "get_valuation_plate_stock_list":
            if self.ps_error:
                raise RuntimeError("offline")
            second = kwargs["next_key"] == "2"
            return {"next_key": "-1" if second else "2", "stock_list": [
                {"symbol": f"HK.{n:05}", "valuation_val": n} for n in ((3, 4) if second else (1, 2))]}
        raise AssertionError(method)

    def test_cohort_shared_by_pe_ps_and_ps_fully_paginated(self):
        pe, first = self.market.peer_multiple("HK.99999", D(100), "pe")
        ps, second = self.market.peer_multiple("HK.99999", D(100), "ps")
        self.assertEqual((pe, ps), (D(25), D("2.5")))
        self.assertEqual(first["selected"], second["selected"])
        self.assertEqual(second["valid_count"], 4)
        self.assertEqual(len([c for c in self.market.opend.query.call_args_list if c.args[0] == "get_owner_plate"]), 1)

    def test_missing_industry_does_not_use_concept_or_fixed_multiple(self):
        self.no_industry = True
        with self.assertRaisesRegex(ValueError, "待补行业"):
            self.market.peer_multiple("HK.99999", 100, "pe")
        self.assertEqual(self.market.opend.query.call_count, 1)

    def test_cibo_exact_industry_match_and_no_fuzzy_fallback(self):
        self.no_industry = True
        pe, evidence = self.market.peer_multiple("HK.99999", 100, "pe", industry="半导体")
        self.assertEqual(pe, D(25))
        self.assertEqual(evidence["industry_code"], "HK.LIST1")
        self.assertIn("Cibo", evidence["industry_source"])
        with self.assertRaisesRegex(ValueError, "未能精确匹配"):
            self.market.peer_multiple("HK.99999", 100, "ps", industry="半导体制造")

    def test_futu_ownership_takes_priority_over_cibo(self):
        _, evidence = self.market.peer_multiple("HK.99999", 100, "pe", industry="不同名称")
        self.assertEqual(evidence["industry_source"], "富途个股行业归属")
        self.assertFalse(any(c.args[0] == "get_plate_list" for c in self.market.opend.query.call_args_list))

    def test_sdk_missing_numbers_can_be_archived_as_json_null(self):
        self.market.opend.query.side_effect = None
        self.market.opend.query.return_value = [{"price": 5, "unused": float("nan"), "nested": {"missing": float("inf")}}]
        data = self.market._peer_query("sample", "get_market_snapshot", ["HK.00001"])
        self.assertIsNone(data[0]["unused"])
        self.assertIsNone(data[0]["nested"]["missing"])
        self.assertIn('"unused": null', dumps(self.market.evidence))

    def test_stale_quotes_and_ps_failure_do_not_produce_values(self):
        self.stale = True
        with self.assertRaisesRegex(ValueError, "实际 0 家"):
            self.market.peer_multiple("HK.99999", 100, "pe")
        self.market._peer_cache.clear()
        self.market.evidence.clear()
        self.stale = False
        self.ps_error = True
        with self.assertRaisesRegex(ValueError, "富途同行数据获取失败"):
            self.market.peer_multiple("HK.99999", 100, "ps")
        self.assertEqual(self.market.peer_multiple("HK.99999", 100, "pe")[0], D(25))
