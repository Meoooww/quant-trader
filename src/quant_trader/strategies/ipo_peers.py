"""Select peers by relative market-cap distance before filtering valuations."""
from statistics import median

from .ipo_config import positive


def nearest_peers(rows, target_cap, *, exclude, count=10, cap_ratio=2):
    target = positive(target_cap, "新股发行市值")
    ratio_limit = positive(cap_ratio, "市值倍数范围")
    candidates = {}
    for row in rows:
        code = row.get("symbol", "")
        if code == exclude or not code.startswith("HK."):
            continue
        try:
            cap = positive(row.get("market_cap"), "同行市值")
        except ValueError:
            continue
        distance = max(cap / target, target / cap)
        if distance <= ratio_limit:
            candidates[code] = {**row, "market_cap": cap, "cap_distance": distance}
    return sorted(candidates.values(), key=lambda row: (row["cap_distance"], row["symbol"]))[:count]


def peer_median(selected, values, *, minimum=3):
    """Keep the cap-selected cohort fixed; never replace loss-makers with large peers."""
    valid = []
    for row in selected:
        code = row["symbol"]
        try:
            multiple = positive(values.get(code), "同行估值倍数")
        except ValueError:
            continue
        valid.append({"code": code, "multiple": multiple})
    if len(valid) < minimum:
        raise ValueError(f"同规模有效同行不足 {minimum} 家（实际 {len(valid)} 家）")
    return median(row["multiple"] for row in valid), valid
