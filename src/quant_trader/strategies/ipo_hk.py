"""Deterministic implementation of research/港股IPO/港股IPO-喵喵.md.

No orders and no personal winning-probability claims. All money uses Decimal.
"""
from datetime import datetime
from decimal import Decimal
import json
from zoneinfo import ZoneInfo

from quant_trader.data.cibo import source_date
from .ipo_config import number, positive


RULE_VERSION = "miaomiao-3"
D = Decimal


def annual_financials(prospectus, rule):
    view = prospectus.get("financial_view") or {}
    units = {"unit": 1, "one": 1, "thousand": 1000, "million": 1000000, "billion": 1000000000}
    unit = units.get(view.get("unit"))
    if unit is None:
        raise ValueError("财报单位缺失或无法识别")
    income = next((s for s in view.get("statements", []) if s.get("type") == "income"), None)
    if income is None:
        raise ValueError("缺少利润表")
    periods = income.get("periods", [])
    years = [str(y) for y in periods if len(str(y)) == 4 and str(y).isdigit()]
    year = str(rule["financial_year"]) if "financial_year" in rule else max(years, default="")
    if year not in years:
        raise ValueError("缺少指定全年财报，不能使用半年数据替代")
    index = [str(p) for p in periods].index(year)
    rows = {r["key"]: r for r in income.get("rows", [])}
    result = {"year": year, "currency": view.get("currency"), "source_unit": view["unit"]}
    for key in ("revenue", "net_profit_attributable"):
        row = rows.get(key)
        if row is not None:
            if len(row.get("cells", [])) != len(periods):
                raise ValueError("财报期间与数据列数不一致")
            result[key] = number(row["cells"][index], key) * unit
    return result


def subscription_tiers(prospectus, lot):
    # all_tiers may contain generated intermediate tiers. Only use the explicit
    # subscription schedule from the prospectus, never infer legal share amounts.
    raw = prospectus.get("details", {}).get("subscription_tiers")
    rows = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(rows, list) or not rows:
        raise ValueError("缺少招股书合法申请档位")
    shares = sorted({positive(row["shares"], "申请股数") for row in rows})
    if any(n != n.to_integral_value() or n % lot for n in shares):
        raise ValueError("申请档位与每手股数不一致")
    return shares


def funded_plans(prospectus, price, lot, raw):
    shares = subscription_tiers(prospectus, lot)
    capital = positive(raw["account"]["capital_hkd"])
    fees, finance = raw["fees"], raw["financing"]
    buy_rate = number(raw["trading_fees"]["buy_rate"])
    result = {}
    for name, fee_key in (("cash", "cash_subscription_hkd"), ("financing", "financing_subscription_hkd")):
        fee = number(fees[fee_key])
        leverage = D(1) if name == "cash" else positive(finance["total_leverage"])
        best = None
        for quantity in shares:
            amount = quantity * price * (1 + buy_rate)
            loan = amount * (1 - 1 / leverage)
            interest = loan * number(finance["annual_interest_rate"]) * number(finance["interest_days"]) / 365
            if name == "financing" and "max_loan_hkd" in finance and loan > number(finance["max_loan_hkd"]):
                continue
            own = amount - loan + fee + interest
            if own <= capital:
                best = {"shares": quantity, "application_amount": amount, "loan": loan,
                        "interest": interest, "subscription_fee": fee, "own_cash": own}
        result[name] = best
    return result


def sale_prices(method, prospectus, rule, market, total_shares):
    evidence = {}
    if method == "ah":
        if not rule.get("a_symbol"):
            raise ValueError("待配置 A 股代码")
        fx = market.fx("CNY", rule)
        a_hkd = market.price(rule["a_symbol"]) * fx
        if "ah_discount_range" in rule:
            low, high = map(number, rule["ah_discount_range"])
            evidence["discount_source"] = "用户配置"
        else:
            peers = rule.get("ah_peers", [])
            if not peers:
                raise ValueError("待配置 AH 同行或折价区间")
            discounts = [1 - market.price(p["h"]) / (market.price(p["a"]) * fx) for p in peers]
            low, high = min(discounts), max(discounts)
            evidence["peer_discounts"] = discounts
        if not 0 <= low <= high < 1:
            raise ValueError("同行 AH 折价不在 0–100% 内")
        evidence.update(a_price_hkd=a_hkd, hkd_per_cny=fx, discount_low=low, discount_high=high)
        return a_hkd * (1 - high), a_hkd * (1 - low), evidence
    financial = annual_financials(prospectus, rule)
    fx = market.fx(financial["currency"], rule)
    key = "net_profit_attributable" if method == "pe" else "revenue"
    amount = positive(financial.get(key), key)
    per_share = amount * fx / total_shares
    range_key = method + "_range"
    if rule.get("valuation_mode") == "peer_median":
        detail = prospectus["details"]
        cap = positive(detail.get("offer_price") or detail.get("price_upper"), "招股价") * total_shares
        industry = detail.get("industry_zh") or detail.get("industry")
        low, peers = market.peer_multiple("HK." + prospectus["stock_code"], cap, method, industry=industry)
        high = low
        evidence.update(peers)
        evidence["financial_basis"] = "最新完整年度；同行倍数采用 TTM，非同期间估值"
    elif range_key in rule:
        low, high = map(positive, rule[range_key])
        evidence["multiple_source"] = rule.get("multiple_source", "用户配置")
    elif method == "pe" and rule.get("pe_peers"):
        values = [market.pe(code) for code in rule["pe_peers"]]
        low, high = min(values), max(values)
        evidence["peer_multiples"] = values
    else:
        raise ValueError("待配置估值同行或 " + method.upper() + " 区间")
    evidence.update(financial=financial, hkd_per_reporting_currency=fx, per_share_hkd=per_share,
                    multiple_low=low, multiple_high=high)
    return per_share * low, per_share * high, evidence


def evaluate(candidate, prospectus, prediction, settings, market, now):
    rule = dict(settings.rules.get(candidate.code, {}))
    if candidate.market == "HK" and settings.valuation:
        # All HK candidates use the same multiples, including newly discovered
        # ones. Per-stock financial/allocation inputs remain independent.
        if settings.valuation.get("mode") == "peer_median":
            rule.update(methods=["pe", "ps"], valuation_mode="peer_median")
            rule.pop("pe_range", None)
            rule.pop("ps_range", None)
        else:
            rule.update(pe_range=[settings.valuation["pe"]] * 2,
                        ps_range=[settings.valuation["ps"]] * 2,
                        methods=["pe", "ps"],
                        multiple_source="全局统一假设")
        rule.pop("pe_peers", None)
    result = {"market": candidate.market, "code": candidate.code, "name": candidate.name,
              "rule_version": RULE_VERSION, "status": "partial", "issues": [], "warnings": [],
              "size": "待分类", "event": "日程待确认", "allocation": None, "valuations": [],
              "plans": {}, "decision": "待补数据", "rule": rule}
    if candidate.market != "HK":
        result.update(status="missing_rule", event="待导入本市场规则")
        return result
    if prospectus.get("stock_code") != candidate.code:
        result["issues"].append("招股资料代码不匹配")
        return result
    detail = prospectus.get("details") or {}
    today = now.astimezone(settings.timezone).date()
    try:
        start, end = (source_date(detail.get(k)) for k in ("offer_period_start", "offer_period_end"))
        listing = source_date(prospectus.get("listing_date")) or candidate.listing_date
        result["schedule"] = {"start": start, "end": end, "listing": listing}
        if start and today < start:
            result["event"] = f"{start:%m-%d}开始申购"
        elif end and today > end:
            result.update(event=f"申购已截止，{listing:%m-%d}上市" if listing else "申购已截止", status="closed")
            return result
        elif end:
            result["event"] = f"申购中，{end:%m-%d}截止（源站日期）"
        elif listing and today >= listing:
            result.update(event="已上市", status="closed")
            return result
        else:
            result["issues"].append("缺少申购截止日期")
        price = positive(detail.get("offer_price") or detail.get("price_upper"), "招股价")
        lot = positive(detail.get("lot_size"), "每手股数")
        total = positive(detail.get("total_shares_post_ipo"), "发行后总股数")
        public = positive(detail.get("hk_initial_shares"), "初始公配股数")
        if lot != lot.to_integral_value() or total != total.to_integral_value() or public > total or public % lot:
            raise ValueError("公配股数或每手股数无效")
        cap = price * total
        result["size"] = "小票" if cap <= D("2000000000") else "中票" if cap <= D("8000000000") else "大票"
        result["inputs"] = {"price": price, "lot_size": lot, "total_shares": total,
                            "public_shares": public, "market_cap": cap, "public_raise": price * public,
                            "mechanism": detail.get("mechanism")}
    except (ValueError, TypeError, KeyError) as exc:
        result["issues"].append(str(exc))
        return result
    try:
        data = prediction.get("data") or {}
        if data.get("stock_code") != candidate.code:
            raise ValueError("预测数据缺失或代码不匹配")
        for key, expected in (("lot_size", lot), ("price", price), ("hk_public_shares", public)):
            if positive(data.get(key), key) != expected:
                raise ValueError("招股资料与预测数据不一致：" + key)
        margin = data.get("margin_dynamics") or {}
        stamp = margin.get("observed_at")
        at = datetime.fromisoformat(stamp)
        if at.tzinfo is None:
            at = at.replace(tzinfo=ZoneInfo("Asia/Hong_Kong"))
        if not -60 <= (now - at).total_seconds() <= float(settings.margin_max_age_hours) * 3600:
            raise ValueError("孖展数据已过期或时间无效")
        multiple = positive(margin.get("forecast_final_multiple"), "预测孖展倍数")
        reallocated = number(rule.get("reallocated_shares", 0), "调拨股数", 0)
        final_public = public + reallocated
        if final_public > total or final_public % lot:
            raise ValueError("调拨后公配股数无效")
        a_ratio = number(rule.get("a_share_ratio", "0.5"))
        b_to_a = positive(rule.get("b_to_a_demand_ratio", "3.5"))
        demand_money = price * public * multiple
        demand_shares = demand_money / price
        average = min(D(1), final_public / demand_shares)
        a_average = min(D(1), final_public * a_ratio / (demand_shares / (1 + b_to_a)))
        result["allocation"] = {"forecast_multiple": multiple, "observed_at": at,
                                "predicted_demand_hkd": demand_money, "predicted_demand_shares": demand_shares,
                                "reallocated_shares": reallocated, "a_share_ratio": a_ratio,
                                "b_to_a_demand_ratio": b_to_a, "average_rate": average, "a_average_rate": a_average,
                                "source_field": "data.margin_dynamics.forecast_final_multiple"}
        if "application_shares" in rule:
            quantity = positive(rule["application_shares"])
            if quantity not in subscription_tiers(prospectus, lot):
                raise ValueError("个人申请股数不在合法档位")
            if quantity * price > 5000000:
                result["warnings"].append("个人申请属于乙组，未套用甲组平均获配率")
            else:
                result["allocation"]["personal_expected_shares"] = quantity * a_average
        result["warnings"].append("平均获配率不等于至少中一手概率；" + ("含用户调拨情景" if reallocated else "按初始公配，未计后续调拨"))
    except (ValueError, TypeError, KeyError) as exc:
        result["issues"].append(str(exc))
    try:
        result["plans"] = funded_plans(prospectus, price, lot, settings.raw)
        if not any(result["plans"].values()):
            result["issues"].append("预算不足以申请最小档位")
    except (ValueError, KeyError, TypeError) as exc:
        result["issues"].append(str(exc))
    methods = rule.get("methods", [])
    if not methods:
        result["issues"].append("待配置估值同行")
    for method in methods:
        try:
            low, high, inputs = sale_prices(method, prospectus, rule, market, total)
            costs = settings.raw["trading_fees"]
            buy_cost = lot * price * number(costs["buy_rate"])
            profits = {}
            for name, plan in result["plans"].items():
                if plan is None:
                    continue
                fixed = buy_cost + number(costs["sell_fixed_hkd"]) + plan["subscription_fee"] + plan["interest"]
                profits[name] = [(sell - price) * lot - sell * lot * number(costs["sell_rate"]) - fixed for sell in (low, high)]
            result["valuations"].append({"method": method, "sale_price_low": low, "sale_price_high": high,
                                          "inputs": inputs, "profits": profits})
        except Exception as exc:
            # Independent valuations survive a failed FX/OpenD lookup. No traceback
            # or credential-bearing transport error is included in user messages.
            detail_text = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            result["issues"].append(method.upper() + "：" + detail_text)
    cash_ranges = [v["profits"]["cash"] for v in result["valuations"] if "cash" in v["profits"]]
    if cash_ranges:
        low, high = min(p[0] for p in cash_ranges), max(p[1] for p in cash_ranges)
        result["decision"] = ("收益区间含亏损" if low <= 0 <= high else "一手净利润为负" if high < 0 else "一手净利润为正")
        if not rule.get("risk_reviewed", False):
            result["decision"] += "，待人工复查风险"
        else:
            result["decision"] += "，人工决定是否申购"
    if not result["issues"]:
        result["status"] = "ok"
    elif result["decision"] != "待补数据":
        result["decision"] = "数据待补；" + result["decision"]
    return result
