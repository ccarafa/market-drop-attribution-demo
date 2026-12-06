"""Constructed-price tests of the early-warning pilot rules; standard library only."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import warning_pilot as wp  # noqa: E402

DAYS = list(range(20260701, 20260724))          # 23 day labels; only their order matters here


def flat(n=23, **moves):
    """A return series that is zero except on the given day indexes (d12=-0.04 sets day 12)."""
    values = [0.0] * n
    for key, value in moves.items():
        values[int(key[1:])] = value
    return values


def panel(returns, **kwargs):
    kwargs.setdefault("history", {code: [0.01, -0.01] * 4 for code in returns})
    kwargs.setdefault("volume", {code: {t: 1000 for t in range(len(DAYS))} for code in returns})
    kwargs.setdefault("industry", {code: ("甲", "乙", "丙") for code in returns})
    return wp.Panel(DAYS, returns, **kwargs)


FALL = dict(d12=-0.04, d13=-0.04, d14=-0.04)     # one three-day fall of 11.5%, crossing on day 14, starting on day 12


class EventTests(unittest.TestCase):
    def setUp(self):
        self.p = panel({"000001": flat(**FALL)})

    def test_window_move_crossing_and_start_of_decline(self):
        self.assertAlmostEqual(self.p.move("000001", 11, 14), 0.96 ** 3 - 1)
        (event,) = self.p.rounds("000001")                                   # only the window 11 -> 14 goes beyond 10%
        self.assertEqual((event["first"], event["last"], event["onset"], event["censored"], event["truncated"]), (14, 14, 12, False, False))
        self.assertAlmostEqual(event["depth"], 0.96 ** 3 - 1)

    def test_the_three_conditions_of_early_detection(self):
        out = lambda t: self.p.outcome("000001", t, 0.10)["class"]
        self.assertEqual(out(3), "none")        # the observation period ends on day 13, before the crossing
        self.assertEqual(out(5), "early")
        self.assertEqual(out(7), "early")       # the decline starts exactly five trading days after the warning
        self.assertEqual(out(8), "late")        # four days: a fall, but not early
        self.assertEqual(out(11), "late")       # the window may start at the close of the warning day
        self.assertEqual(out(12), "none")       # later windows lose less than 10%
        result = self.p.outcome("000001", 7, 0.10)
        self.assertEqual((result["first"], result["onset"], result["lead"], result["weak"], result["strict"], result["rise"]), (14, 12, 5, False, True, False))

    def test_a_weak_stock_is_never_an_early_detection(self):
        p = panel({"000001": flat(d4=-0.03, d5=-0.03, **FALL)})
        self.assertTrue(p.weak("000001", 7))            # down 5.9% over the five days before the warning
        self.assertEqual(p.outcome("000001", 7, 0.10)["class"], "late")
        self.assertTrue(panel({"000001": flat(d6=-0.03)}).weak("000001", 7))            # a 3% fall the day before
        self.assertFalse(panel({"000001": flat(d6=-0.029)}).weak("000001", 7))
        self.assertFalse(panel({"000001": flat(d7=-0.09)}).weak("000001", 7))           # the warning day itself is not an input
        self.assertFalse(panel({"000001": flat(d1=-0.09)}).weak("000001", 7))           # six days back is outside the five-day window
        self.assertTrue(panel({"000001": flat(d4=-0.05 + 5e-13)}).weak("000001", 7))    # exactly -5% up to rounding error is not "above -5%"
        self.assertTrue(panel({"000001": flat(d6=-0.03 + 5e-13)}).weak("000001", 7))
        self.assertFalse(panel({"000001": flat(d4=-0.0499)}).weak("000001", 7))
        dipped = panel({"000001": flat(d7=-0.04, d8=0.05, **FALL)}).outcome("000001", 7, 0.10)   # fell 4% on the warning day, then recovered
        self.assertEqual((dipped["class"], dipped["lead"], dipped["strict"]), ("early", 5, False))
        sliding = panel({"000001": flat(d7=-0.04, **FALL)}).outcome("000001", 7, 0.10)             # no recovery: the decline starts on the warning day
        self.assertEqual((sliding["class"], sliding["lead"]), ("late", 0))

    def test_a_decline_under_way_before_the_warning_is_not_early(self):
        # Down 12% on the warning day, a small rebound, then a second leg whose first window after T ends five days later.
        p = panel({"000001": flat(d8=-0.12, d11=0.01, d12=0.01, d13=-0.13)})
        (event,) = p.rounds("000001")
        self.assertEqual((event["first"], event["last"], event["onset"]), (8, 15, 8))
        result = p.outcome("000001", 8, 0.10)
        self.assertEqual((result["class"], result["first"], result["lead"]), ("late", 8, 0))

    def test_the_first_decline_after_the_warning_decides(self):
        p = panel({"000001": flat(d7=-0.06, d8=-0.06, d14=-0.06, d15=-0.06)})
        self.assertEqual([(e["first"], e["last"], e["onset"]) for e in p.rounds("000001")], [(8, 9, 7), (15, 16, 7)])
        result = p.outcome("000001", 5, 0.10)                               # two declines in one observation period
        self.assertEqual((result["class"], result["first"], result["lead"]), ("late", 8, 2))
        q = panel({"000001": flat(d1=-0.06, d2=-0.06, d17=-0.06, d18=-0.06)})
        self.assertEqual([(e["first"], e["onset"]) for e in q.rounds("000001")], [(2, 1), (18, 17)])
        self.assertEqual(q.outcome("000001", 9, 0.10)["class"], "early")    # a decline that ended before the warning does not count

    def test_threshold_is_strict_and_a_single_day_window_works(self):
        p = panel({"000001": flat(d8=-0.05, d9=-0.0501, d10=-0.06, d12=-0.07)})
        self.assertEqual([(e["first"], e["last"]) for e in p.rounds("000001", threshold=0.05, window=1)], [(9, 10), (12, 12)])
        self.assertEqual(p.outcome("000001", 5, 0.05, window=1)["rise"], False)
        self.assertTrue(panel({"000001": flat(d8=0.06)}).outcome("000001", 5, 0.05, window=1)["rise"])

    def test_one_decline_is_one_event(self):
        p = panel({"000001": flat(d5=-0.06, d6=-0.06, d7=-0.03, d8=-0.03, d18=-0.06, d19=-0.06)})
        events = p.rounds("000001")
        self.assertEqual([(e["first"], e["last"], e["onset"], e["truncated"]) for e in events], [(6, 8, 5, True), (19, 20, 18, False)])

    def test_a_window_may_start_at_the_reference_close_before_the_sample(self):
        (event,) = panel({"000001": flat(d0=-0.04, d1=-0.04, d2=-0.04)}).rounds("000001")
        self.assertEqual((event["first"], event["onset"], event["censored"], event["truncated"]), (2, 0, True, True))

    def test_threshold_in_force_on_the_window_start_day(self):
        p = panel({"000001": flat(d5=-0.04, d6=-0.04, d7=-0.04, **FALL)})
        seen = []

        def threshold_at(code, start):
            seen.append(start)
            return None if start < 6 else 0.10
        self.assertEqual([e["first"] for e in p.rounds("000001", threshold_at=threshold_at)], [14])    # the earlier fall has no threshold
        self.assertEqual(seen, list(range(-1, 20)))

    def test_broken_price_chain_and_missing_days(self):
        gap = flat(**FALL)
        gap[10] = None                                                   # no row that day: the price carries
        self.assertAlmostEqual(panel({"000001": gap}).move("000001", 9, 14), 0.96 ** 3 - 1)
        cut = panel({"000001": flat(d10=0.5, **FALL)}, broken={"000001": {10}})    # an unusable row cuts the chain
        self.assertIsNone(cut.move("000001", 9, 11))
        result = cut.outcome("000001", 6, 0.10)                           # a fall is seen, yet windows across the break are unknown
        self.assertEqual((result["class"], result["fall_seen"]), ("undetermined", True))
        self.assertFalse(cut.determinable("000001", 6))
        self.assertTrue(cut.determinable("000001", 11))
        self.assertFalse(cut.determinable("000001", 13))
        start_unknown = panel({"000001": flat(d10=-0.04, d11=-0.04, d12=-0.04)}, broken={"000001": {8}})
        self.assertIsNone(start_unknown.rounds("000001")[0]["onset"])     # the look-back for the start meets the break
        self.assertEqual(start_unknown.outcome("000001", 9, 0.10)["class"], "undetermined")
        self.assertEqual(panel({"000001": flat()}).outcome("000001", 13, 0.10)["class"], "undetermined")   # the observation period runs past the sample
        self.assertEqual(panel({"000001": flat()}).outcome("000001", 12, 0.10)["class"], "none")

    def test_sellability_comes_first(self):
        returns = {"000001": flat(d7=-0.10, **FALL), "000002": flat(**FALL), "000003": flat(**FALL)}
        p = panel(returns, locked={("000001", 7)}, volume={"000001": {7: 1000}, "000002": {}, "000003": {7: 1000}}, broken={"000003": {7}})
        for code in returns:
            self.assertEqual(p.outcome(code, 7, 0.10), {"class": "unsellable"})       # at the lower limit; no volume; no usable row
        self.assertEqual(panel(returns).outcome("000002", 7, 0.10)["class"], "early")

    def test_limit_rules(self):
        self.assertEqual(wp.limit_width("600001", "*ST甲", 20260703), 0.05)
        self.assertEqual(wp.limit_width("600001", "*ST甲", 20260706), 0.10)
        self.assertEqual(wp.limit_width("300001", "ST乙", 20260630), 0.20)
        self.assertEqual(wp.limit_width("000001", "丙", 20260630), 0.10)
        self.assertEqual(wp.limit_down_price(1.50, 0.05), 1.43)       # 1.425 rounds up: the fall at the limit is 4.67%
        self.assertEqual(wp.limit_down_price(3.33, 0.10), 3.00)
        self.assertEqual(wp.limit_down_price(10.0, 0.20), 8.00)
        self.assertEqual(wp.clean_history([0.01, -0.4, None, 0.12, -0.1], [0.1] * 5), ([0.01, -0.1], 2))


class ThresholdAndListTests(unittest.TestCase):
    def make(self, seed=3, shock=None, size=5):
        rng = random.Random(seed)
        returns = {f"{i:06d}": [rng.gauss(0, 0.01 + 0.0005 * i) for _ in DAYS] for i in range(1, 41)}
        for code, t, value in shock or ():
            returns[code][t] = value
        spread = {code: {t: 10 + rng.random() for t in range(len(DAYS))} for code in returns}
        imbalance = {code: {t: rng.random() for t in range(len(DAYS))} for code in returns}
        flow = {code: [(rng.uniform(-1, 1), 10.0) for _ in range(len(DAYS) + 7)] for code in returns}
        history = {code: [rng.gauss(0, 0.01 + 0.0005 * int(code)) for _ in range(6)] for code in returns}
        return panel(returns, spread=spread, imbalance=imbalance, flow=flow, history=history,
                     filings={("000007", 8): True}, params={"list_size": size})

    def test_adaptive_threshold_uses_only_earlier_days_and_stays_in_bounds(self):
        base, changed = self.make(), self.make(shock=[("000020", t, -0.3) for t in range(8, 23)])
        self.assertEqual(base.adaptive("000020", 8), changed.adaptive("000020", 8))
        self.assertNotEqual(base.adaptive("000020", 9), changed.adaptive("000020", 9))
        for code in base.codes:
            self.assertTrue(0.06 <= base.adaptive(code, 8) <= 0.20)
        short = panel({"000001": flat()}, history={"000001": [0.01]})
        self.assertIsNone(short.adaptive("000001", 6))             # 1 + 6 observations: too few
        self.assertIsNotNone(short.adaptive("000001", 7))
        self.assertIsNone(short.adaptive("000001", -1))

    def test_lists_do_not_change_when_the_warning_day_and_later_change(self):
        base = self.make()
        later = self.make(shock=[(code, t, -0.09) for code in ("000003", "000011", "000030") for t in range(8, 23)])
        self.assertEqual(base.lists(8)["lists"], later.lists(8)["lists"])
        self.assertEqual(base.lists(8)["pool"], later.lists(8)["pool"])
        self.assertEqual(base.lists(8)["strong"], later.lists(8)["strong"])

    def test_every_list_has_the_same_size_and_the_baselines_rank_as_named(self):
        p = self.make(shock=[("000002", 6, -0.09), ("000002", 7, -0.09)])
        day = p.lists(8)
        self.assertEqual({len(v) for v in day["lists"].values()}, {5})
        self.assertEqual(day["lists"]["volatility"], sorted(day["pool"], key=lambda c: (-p.sigma(c, 8), c))[:5])
        self.assertEqual(day["lists"]["recent_fall"][0], "000002")              # the largest recent fall leads its baseline
        self.assertNotIn("000002", day["lists"]["own"] + day["lists"]["cross"] + day["lists"]["volatility_strong"] + day["lists"]["recent_fall_strong"])
        self.assertEqual(day["features"]["filing"]["000007"], 1.0)
        self.assertEqual(day["features"]["filing"]["000008"], 0.5)
        self.assertEqual(p.lists(8, depth=12)["lists"]["volatility"][:5], day["lists"]["volatility"])    # a shorter list is the top of a longer one
        self.assertEqual(day["ties"]["volatility"], 1)

    def test_ties_are_ordered_by_a_hash_of_code_and_date(self):
        codes = [f"{i:06d}" for i in range(1, 7)]
        p = panel({code: flat() for code in codes}, params={"list_size": 2})
        day = p.lists(8)
        self.assertEqual(day["lists"]["volatility"], sorted(codes, key=lambda c: wp.tie_key(c, DAYS[8]))[:2])
        self.assertNotEqual(day["lists"]["volatility"], p.lists(9)["lists"]["volatility"])    # the order changes with the date
        self.assertEqual(day["ties"]["volatility"], 6)

    def test_the_pool_needs_a_usable_previous_day_and_a_known_recent_move(self):
        returns = {code: flat() for code in ("000001", "000002", "000003", "000004")}
        returns["000002"][7] = None                                              # no row the day before
        p = panel(returns, broken={"000003": {4}}, industry={code: ("甲", "乙", "丙") for code in ("000001", "000002", "000003")})
        self.assertEqual(p.pool(8), ["000001"])                                  # 000003: break inside the five days; 000004: no industry
        self.assertEqual(p.pool(11), ["000001", "000002", "000003"])
        self.assertTrue(p.weak("000003", 8))

    def test_percentile_ranks_and_outflow_window(self):
        ranks = wp.Panel.percentile({"a": 1.0, "b": 2.0, "c": 2.0, "d": None})
        self.assertEqual(ranks, {"a": 1 / 3, "b": 2.5 / 3, "c": 2.5 / 3, "d": 0.5})
        p = panel({"000001": flat()}, flow={"000001": [None] * 7 + [(-3.0, 10.0), (1.0, 10.0), (-4.0, 10.0)] + [(100.0, 10.0)] * 20})
        self.assertAlmostEqual(p.outflow("000001", 3), 6.0 / 30.0)              # the three days before day 3, never day 3 itself
        self.assertAlmostEqual(p.outflow("000001", 1), 3.0 / 10.0)              # earlier days without data are skipped

    def test_peers_exclude_the_stock_and_fall_back_to_the_second_level(self):
        industry = {f"a{i}": ("甲", "乙", "大") for i in range(7)}
        industry.update({f"b{i}": ("甲", "乙", "小") for i in range(2)})
        p = wp.Panel(DAYS, {code: flat() for code in industry}, industry=industry)
        self.assertEqual(p.peers("a0"), [f"a{i}" for i in range(1, 7)])
        self.assertEqual(sorted(p.peers("b0")), sorted([f"a{i}" for i in range(7)] + ["b1"]))


class DetectionTests(unittest.TestCase):
    def test_days_on_which_an_event_could_have_been_detected_early(self):
        p = panel({"000001": flat(**FALL)}, locked={("000001", 6)})
        (event,) = p.rounds("000001")
        days = range(5, 13)
        self.assertEqual(p.admissible(event, days), [5, 6, 7])                    # from day 8 on a warning comes too late
        self.assertEqual(p.admissible(event, range(2, 13)), [4, 5, 6, 7])         # day 3 cannot see the crossing
        strong = {t: ({"000001"} if t != 5 else set()) for t in days}
        self.assertEqual(p.eligible(event, days, strong), [7])                    # not in the pool on day 5, at the lower limit on day 6
        for t in days:                                                            # an eligible day is exactly a day whose warning is early
            self.assertEqual(p.outcome("000001", t, 0.10)["class"] == "early" and t != 5, t == 7)
        self.assertEqual(p.admissible({"code": "000001", "first": 14, "onset": None}, days), [])


class TallyTests(unittest.TestCase):
    def test_classes_are_exclusive_and_rates_state_their_denominator(self):
        outcomes = ([{"class": "early", "rise": False, "weak": False, "lead": 6, "strict": True},
                     {"class": "early", "rise": True, "weak": False, "lead": 5, "strict": False},
                     {"class": "late", "rise": False, "weak": False, "lead": 3, "strict": False},
                     {"class": "late", "rise": True, "weak": True, "lead": 7, "strict": False}]
                    + [{"class": "none", "rise": True}] * 4
                    + [{"class": "undetermined", "fall_seen": True}, {"class": "undetermined", "fall_seen": False}, {"class": "unsellable"}])
        t = wp.tally(outcomes)
        self.assertEqual(sum(t[name] for name in wp.CLASSES), t["warnings"])
        self.assertEqual((t["warnings"], t["judged"], t["early"], t["late"], t["none"], t["undetermined"], t["unsellable"]), (11, 8, 2, 2, 4, 2, 1))
        self.assertEqual((t["early_rate"], t["fall_rate"], t["rise_rate"], t["strict_rate"]), (0.25, 0.5, 0.75, 0.125))
        self.assertEqual((t["lead1"], t["lead3"], t["lead3_rate"]), (3, 3, 0.375))
        self.assertEqual((t["early_all"], t["early_wide"], t["fall_wide"]), (2 / 11, 0.2, 0.5))
        self.assertIsNone(wp.tally([{"class": "unsellable"}])["early_rate"])

    def test_resampling_of_a_difference_is_reproducible_and_paired(self):
        a = {d: (30, 100) for d in range(8)}
        b = {d: (10, 100) for d in range(8)}
        low, high = wp.resampling_spread(a, b)
        self.assertAlmostEqual(low, 0.2)
        self.assertAlmostEqual(high, 0.2)
        self.assertEqual(wp.resampling_spread(a, a), [0.0, 0.0])
        mixed = {d: (d, 10) for d in range(8)}
        self.assertEqual(wp.resampling_spread(mixed, b), wp.resampling_spread(mixed, b))
        self.assertEqual(wp.resampling_spread(mixed, mixed), [0.0, 0.0])            # the same days are drawn for both lists


if __name__ == "__main__":
    unittest.main()
