"""Tests of how the early-warning pilot assembles its panel and judges lists, on a small constructed market."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import build_attribution as ba  # noqa: E402
import build_real_study as study  # noqa: E402
import build_warning_pilot as bw  # noqa: E402
import warning_pilot as wp  # noqa: E402

JUNE = ba.CALENDAR_BEFORE
JULY = [20260701, 20260702, 20260703, 20260706, 20260707, 20260708, 20260709, 20260710, 20260713, 20260714, 20260715, 20260716,
        20260717, 20260720, 20260721, 20260722, 20260723, 20260724, 20260727, 20260728, 20260729, 20260730, 20260731]


def source(code, day, prev_close, last, volume=1000.0, spread=10.0, imbalance=0.3):
    text = str(day)
    return {"symbol": code, "date": text, "last_datetime": f"{text[:4]}-{text[4:6]}-{text[6:]}T15:00:00",
            "daily_return_proxy": last / prev_close - 1 if prev_close else None, "last_price_proxy": last, "prev_close": prev_close,
            "volume_final_shares": volume, "spread_bps_mean": spread, "abs_imbalance_mean": imbalance, "rows": 4000,
            "eligible_quote_rows": 4000, "zero_top5_volume_rows": 0, "nonpositive_top_quote_rows": 0}


def market(paths, skip=(), adjust=None):
    """Source rows from per-stock daily returns; adjust maps (code, day index) to a factor applied to that day's reference close."""
    records = []
    for code, returns in paths.items():
        price = 10.0
        for t, day in enumerate(JULY):
            reference = price * (adjust or {}).get((code, t), 1.0)
            price = reference * (1 + returns[t])
            if (code, t) not in skip:
                records.append(source(code, day, reference, price))
    return records


def inputs_for(records, filings=()):
    rows, _, _, _ = study.compute_study(records)
    anno = ba.Index()
    for code, day, hour in filings:
        anno.add(code, ba.ms_at(day, hour, 0), {"informational": True, "direction": -1, "title": "减持", "family": "share_reduction", "ts": ba.ms_at(day, hour, 0)})
    anno.finish()
    codes = sorted({r["symbol"] for r in rows})
    return {"rows": rows, "industry_map": {code: ("甲", "乙", "丙") for code in codes}, "evidence": {"anno": anno, "stock_name": {}}}


def flow_for(codes, vwap=None, names=None):
    flow = {}
    for code in codes:
        for i, day in enumerate(JUNE + JULY):
            price = (vwap or {}).get(code, [10.0 + 0.1 * (k % 2) for k in range(len(JUNE))])[i] if i < len(JUNE) else 10.0
            flow[(code, day)] = {**{k: None for k in ba.MONEYFLOW_FIELDS}, "turnoverValue": 1000.0 * price, "turnoverVol": 1000.0,
                                 "mainFlow": -100.0, "name": (names or {}).get(code, "样本")}
    return flow


class AssembleTests(unittest.TestCase):
    def test_adjusted_days_missing_days_and_unusable_rows(self):
        zero = [0.0] * 23
        paths = {"600001": list(zero), "600002": list(zero), "600003": list(zero), "600004": [0.0] * 9 + [0.6] + [0.0] * 13}
        records = market(paths, skip={("600002", 8), ("600003", 8)}, adjust={("600001", 9): 0.8, ("600002", 9): 0.8})
        inputs = inputs_for(records)
        panel, extra = bw.assemble(inputs, flow_for(paths))
        self.assertEqual(extra["exrights"], {("600001", 9)})                 # reference close 20% below the last price, previous day present
        self.assertAlmostEqual(panel.move("600001", 5, 12), 0.0)             # the chain runs through the adjusted day
        self.assertEqual(panel.broken, {"600002": {9}, "600004": {9}})       # gap after a day without a row; a 60% day
        self.assertIsNone(panel.move("600002", 7, 10))
        self.assertAlmostEqual(panel.move("600003", 7, 10), 0.0)             # a day without a row and no gap: the price carries
        self.assertFalse(panel.valid("600003", 8))
        self.assertEqual((extra["counts"]["unusable_rows"], extra["counts"]["gap_after_missing_day"], extra["counts"]["ex_rights_rows"]), (1, 1, 1))

    def test_lower_limit_history_and_filings(self):
        paths = {"600001": [0.0] * 6 + [-0.10] + [0.0] * 16, "300001": [0.0] * 6 + [-0.10] + [0.0] * 16,
                 "600002": [-0.05] + [0.0] * 5 + [-0.05] + [0.0] * 16}
        vwap = {"600001": [10.0, 10.1, 7.0, 7.1, 7.0, 7.1, 7.0], "600002": [10.0, 10.6, 10.0, 10.1, 10.0, 10.1, 10.0]}
        inputs = inputs_for(market(paths), filings=[("600001", 20260706, 16), ("300001", 20260709, 10), ("600002", 20260630, 16)])
        panel, extra = bw.assemble(inputs, flow_for(paths, vwap, names={"600002": "ST样本"}))
        self.assertEqual(panel.locked, {("600001", 6), ("600002", 0)})        # 10% board; a risk-warning stock at 5% before 6 July only
        self.assertFalse(panel.sellable("600001", 6))
        self.assertTrue(panel.sellable("300001", 6))
        self.assertEqual(len(panel.history["600001"]), 5)                     # the 31% fall in average price is taken as ex-rights
        self.assertEqual(len(panel.history["600002"]), 4)                     # +6% and -5.7% are beyond a 5% limit
        self.assertEqual(len(panel.history["300001"]), 6)
        self.assertEqual(extra["counts"]["june_returns_dropped"], 3)
        self.assertTrue(panel.filings.get(("600001", 5)))                     # filed after the close two days before day 5
        self.assertTrue(panel.filings.get(("600001", 8)))
        self.assertIsNone(panel.filings.get(("600001", 9)))                   # older than the five-day window
        self.assertIsNone(panel.filings.get(("300001", 6)))                   # filed after the open of 9 July: not known for day 6
        self.assertTrue(panel.filings.get(("300001", 7)))
        self.assertIsNone(panel.filings.get(("600002", 5)))
        self.assertEqual(extra["counts"].get("date_only_stamps_skipped", 0), 0)
        self.assertAlmostEqual(panel.outflow("600001", 5), 0.01)

    def test_codes_outside_the_two_exchanges_are_refused(self):
        with self.assertRaises(ValueError):
            bw.assemble(inputs_for(market({"830001": [0.0] * 23})), flow_for(["830001"]))


class JudgeTests(unittest.TestCase):
    """A planted market: twelve quiet stocks, one that falls late, one already sliding when the warning days begin."""

    def setUp(self):
        quiet = {f"6000{i:02d}": [0.001 * ((i + t) % 3 - 1) for t in range(23)] for i in range(1, 13)}
        late = [0.0] * 23
        late[14], late[15], late[16] = -0.05, -0.05, -0.05                    # crossing on day 16, starting on day 14
        sliding = [0.0] * 23
        for t in range(3, 9):
            sliding[t] = -0.04
        self.paths = {**quiet, "600090": late, "600091": sliding}
        panel, self.extra = bw.assemble(inputs_for(market(self.paths)), flow_for(self.paths))
        self.panel = wp.Panel(panel.days, panel.returns, history=panel.history, volume=panel.volume, industry=panel.industry,
                              params={"list_size": 2})
        daily = []
        for t in bw.WARNING_DAYS:
            day = self.panel.lists(t, depth=4)
            rankings = dict(day["lists"])
            rankings["cross"] = ["600090", "600001", "600002", "600003"]       # a list that always holds the late faller
            daily.append({"date": self.panel.days[t], "pool": day["pool"], "strong": day["strong"], "rankings": rankings})
        self.judge = bw.Judge(self.panel, {"daily": daily})

    def test_planted_outcomes(self):
        stats = self.judge.stats("uniform", "cross", size=2)
        self.assertEqual((stats["total"]["warnings"], stats["total"]["early"], stats["total"]["late"], stats["total"]["none"]), (16, 4, 3, 9))
        self.assertEqual(self.judge.stats("uniform", "pool")["total"]["late"], 4)
        self.assertEqual((stats["early_stocks"], stats["early_declines"]), (1, 1))           # four warnings, one decline
        self.assertEqual(stats["lead_days"], {2: 1, 3: 1, 4: 1, 5: 1, 6: 1, 7: 1, 8: 1})
        self.assertEqual([row["early"] for row in stats["per_day"]], [0, 1, 1, 1, 1, 0, 0, 0])   # day 5 cannot see the crossing
        base = self.judge.stats("uniform", "pool")
        self.assertEqual(base["total"]["early"], 4)
        self.assertEqual(base["total"]["warnings"], 14 * 8)
        sliding = [self.judge.outcomes["uniform"][(t, "600091")]["class"] for t in self.judge.days]
        self.assertEqual(sliding, ["late"] + ["none"] * 7)                      # under way before the warning: never early
        self.assertNotIn("600091", self.judge.strong[5])

    def test_differences_and_events(self):
        diff = self.judge.difference("uniform", "cross", "pool", size=2)
        self.assertEqual((diff["days_positive"], diff["days_zero"], diff["days_negative"]), (4, 4, 0))
        self.assertAlmostEqual(diff["pooled_a"], 4 / 16)
        self.assertAlmostEqual(diff["pooled_b"], 4 / 112, places=5)
        context = {"size_tercile": {}, "market_median": {t: 0.0 for t in range(23)}, "features": {("600090", self.panel.days[15]): {"main_outflow_heavy"}}}
        top = bw.LISTS
        events, summary = bw.event_table(self.panel, self.judge, "uniform", self.extra, context)
        self.assertEqual(sorted((e["code"], e["first"], e["onset"]) for e in events), [("600090", 16, 14), ("600091", 5, 3)])
        self.assertEqual((summary["events"], summary["eligible"], summary["recall_upper_bound"], summary["eligible_days_not_classed_early"]), (2, 1, 1, 0))
        self.assertEqual(summary["detection"]["cross"]["detected_and_classed_early"], 1)
        self.assertEqual(bw.recall_bound({(6, "a"): 2, (6, "b"): 1, (7, "a"): 1}, [6, 7], 3), 3)
        self.assertEqual(bw.recall_bound({(6, f"s{i}"): 1 for i in range(150)}, [6], 150), 100)
        self.assertEqual(summary["detection"]["cross"]["detected"], 1)
        late = next(e for e in events if e["code"] == "600090")
        self.assertEqual((late["eligible"], late["drivers"]), ([6, 7, 8, 9], ["stampede"]))
        self.assertEqual(summary["early_warnings_outside_list"], 0)
        self.assertEqual(len(top), 6)


if __name__ == "__main__":
    unittest.main()
