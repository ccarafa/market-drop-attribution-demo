"""Tests for the supply-chain, linked-industry and pre-open features added in version 3.

Standard library only. The last class is a planted-truth check: a known partner effect is
written into synthetic returns and the pipeline must find it, and must not find one in
returns that carry no partner effect.
"""
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import build_attribution as ba  # noqa: E402

DATES = [20260701, 20260702, 20260703, 20260706, 20260707, 20260708, 20260709, 20260710, 20260713, 20260714, 20260715, 20260716,
         20260717, 20260720, 20260721, 20260722, 20260723, 20260724, 20260727, 20260728, 20260729, 20260730, 20260731]


def link(role, first=20200101, last=20240101, rp=False):
    return {"role": role, "first": first, "last": last, "rp": rp}


def empty_evidence(industry_of=None):
    indexes = {name: ba.Index() for name in ("anno", "news_company", "news_industry", "news_macro")}
    for index in indexes.values():
        index.finish()
    return {**indexes, "stock_industry": dict(industry_of or {}), "stock_name": {}, "links": {}, "counts": {}}


def make_row(code, day, value, screened=True):
    return {"symbol": code, "date": day, "return": value, "screened": screened, "_key": f"{code}_{day}", "flags": []}


class LinkFileTests(unittest.TestCase):
    def test_roles_and_reciprocal_pairs(self):
        payload = {"source": "x", "links": [{"s": "000001", "c": "000002", "first": 20190101, "last": 20200101, "rp": False},
                                            {"s": "000002", "c": "000001", "first": 20180101, "last": 20210101, "rp": True},
                                            {"s": "3", "c": "000001", "first": 20220101, "last": 20220101, "rp": False},
                                            {"s": "000009", "c": "000009", "first": 20220101, "last": 20220101}]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "links.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            partners, meta = ba.load_supply_chain(path)
        self.assertEqual(partners["000001"]["000002"], {"role": "both", "first": 20180101, "last": 20210101, "rp": True})
        self.assertEqual(partners["000001"]["000003"]["role"], "supplier")     # 000003 sells to 000001
        self.assertEqual(partners["000003"]["000001"]["role"], "customer")
        self.assertNotIn("000009", partners)                                   # a firm is never its own partner
        self.assertEqual(meta["directed_pairs"], 4)
        self.assertEqual(ba.load_supply_chain(None), ({}, None))


class ChainFeatureTests(unittest.TestCase):
    D0, D1, D2 = 20260701, 20260702, 20260703

    def build(self, returns, chain, industry_map=None, group_of=None, evidence=None):
        rows = [make_row(code, day, value) for (code, day), value in returns.items()]
        calendar = ba.Calendar([self.D0, self.D1, self.D2])
        return ba.Relations(rows, group_of or {}, evidence or empty_evidence(), calendar, chain, industry_map or {}), {r["_key"]: r for r in rows}, calendar

    def test_partner_moves_today_and_yesterday(self):
        returns = {("a", d): 0.0 for d in (self.D0, self.D1, self.D2)}
        returns.update({("b", self.D0): 0.0, ("b", self.D1): -0.08, ("b", self.D2): 0.09, ("c", self.D0): 0.0, ("c", self.D1): 0.0, ("c", self.D2): -0.07})
        chain = {"a": {"b": link("customer"), "c": link("supplier", first=self.D2)},     # the link to c is disclosed on D2: not usable on D2
                 "b": {"a": link("supplier")}, "c": {"a": link("customer", first=self.D2)}}
        relations, rows, calendar = self.build(returns, chain)
        feats = lambda code, day: relations.features(rows[f"{code}_{day}"], calendar.windows(day))
        self.assertEqual(feats("a", self.D0), set())                                    # first sample day: no pre-open features, nobody moved
        self.assertEqual(feats("a", self.D1), {"chain_shock:down"})
        self.assertEqual(feats("a", self.D2), {"chain_shock:up", "lead_chain_prev:down"})   # c's fall is ignored: its link is not yet disclosed
        self.assertEqual(feats("b", self.D2), {"lead_own_prev:down"})                   # a did not move; b's own fall yesterday is the benchmark
        self.assertEqual([relations.prev_state("b", d) for d in (self.D0, self.D1, self.D2)], ["na", "flat", "down5"])
        self.assertEqual(relations.prev_state("z", self.D1), "missing")
        self.assertEqual((relations.chain_bin("a"), relations.chain_bin("z")), ("2-3", None))
        items = relations.items(rows[f"a_{self.D1}"], calendar.windows(self.D1), sign=-1)["chain"]
        self.assertEqual((items["partners"], items["same"], items["opposite"]), ([1, 0], [1, 0], 0))   # only b is a disclosed partner on D1
        self.assertEqual(items["movers"], [{"code": "b", "role": "customer", "year": 2024}])

    def test_previous_day_state_has_six_classes(self):
        returns = {("a", self.D0): -0.051, ("b", self.D0): -0.05, ("c", self.D0): -0.02, ("d", self.D0): 0.0201, ("e", self.D0): 0.3, ("a", self.D1): 0.0}
        relations, _, _ = self.build(returns, {})
        self.assertEqual([relations.prev_state(code, self.D1) for code in "abcdef"], ["down5", "down2", "flat", "up2", "up5", "missing"])

    def test_related_party_links_stay_out_of_the_features(self):
        returns = {(code, day): 0.0 for code in "abc" for day in (self.D0, self.D1)}
        returns.update({("b", self.D1): -0.08, ("c", self.D1): -0.08, ("b", self.D0): -0.08})
        chain = {"a": {"b": link("customer", rp=True)}, "b": {"a": link("supplier", rp=True)}}     # a listed subsidiary as top customer
        relations, rows, calendar = self.build(returns, chain)
        self.assertEqual(relations.features(rows[f"a_{self.D1}"], calendar.windows(self.D1)), set())
        self.assertEqual((relations.chain, relations.chain_bin("a"), list(relations.chain_affiliated["a"])), ({}, None, ["b"]))
        self.assertEqual(relations._chain_movers("a", self.D1, relations.chain_affiliated)[-1], [("b", "customer")])   # visible to the diagnostic only

    def test_own_return_never_enters_own_same_day_exposure(self):
        base = {("a", self.D1): -0.02, ("b", self.D1): -0.08, ("a", self.D0): 0.0, ("b", self.D0): 0.0}
        chain = {"a": {"b": link("customer")}, "b": {"a": link("supplier")}}
        seen = []
        for own in (-0.2, -0.02, 0.0, 0.2):
            relations, rows, calendar = self.build({**base, ("a", self.D1): own}, chain)
            seen.append(relations.features(rows[f"a_{self.D1}"], calendar.windows(self.D1)))
        self.assertTrue(all(f == {"chain_shock:down"} for f in seen))

    def test_pre_open_features_ignore_same_day_and_later_returns(self):
        chain = {"a": {"b": link("customer")}, "b": {"a": link("supplier")}}
        lead = lambda feats: {f for f in feats if f.startswith("lead_")}
        seen = []
        for today, later in ((0.0, 0.0), (-0.3, 0.3), (0.3, -0.3)):
            returns = {("a", self.D0): 0.0, ("b", self.D0): -0.09, ("a", self.D1): today, ("b", self.D1): today, ("a", self.D2): later, ("b", self.D2): later}
            relations, rows, calendar = self.build(returns, chain)
            seen.append(lead(relations.features(rows[f"a_{self.D1}"], calendar.windows(self.D1))))
        self.assertEqual(seen, [{"lead_chain_prev:down"}] * 3)

    def test_partner_filing_before_the_open(self):
        evidence = empty_evidence()
        anno = ba.Index()
        evening, morning, intraday = ba.ms_at(self.D0, 18, 0), ba.ms_at(self.D1, 9, 30), ba.ms_at(self.D1, 10, 0)
        anno.add("b", evening, {"id": 1, "ts": evening, "title": "减持计划", "family": "share_reduction", "direction": -1, "informational": True})
        anno.add("b", morning, {"id": 2, "ts": morning, "title": "回购方案", "family": "buyback", "direction": 1, "informational": True})
        anno.add("b", intraday, {"id": 3, "ts": intraday, "title": "盘中公告", "family": "litigation", "direction": -1, "informational": True})
        anno.add("c", evening, {"id": 4, "ts": evening, "title": "股东会决议", "family": "governance", "direction": -1, "informational": False})
        anno.finish()
        evidence["anno"] = anno
        returns = {(code, day): 0.0 for code in "abc" for day in (self.D0, self.D1)}
        chain = {"a": {"b": link("supplier"), "c": link("customer")}}
        relations, rows, calendar = self.build(returns, chain, evidence=evidence)
        feats = relations.features(rows[f"a_{self.D1}"], calendar.windows(self.D1))
        self.assertEqual(feats, {"lead_chain_filing:neg", "lead_chain_filing:pos"})       # 09:30 sharp counts; 10:00 and routine filings do not
        filers = relations.items(rows[f"a_{self.D1}"], calendar.windows(self.D1), sign=-1)["chain"]["filers"]
        self.assertEqual([(f["code"], f["role"], f["title"]) for f in filers], [("b", "supplier", "减持计划")])

    def test_industry_link_needs_pairs_and_several_firms_on_each_side(self):
        industry_map = {f"x{i}": ("甲", "甲二", "甲三") for i in range(6)}
        industry_map.update({f"y{i}": ("乙", "乙二", "乙三") for i in range(6)})
        industry_map.update({f"z{i}": ("丙", "丙二", "丙三") for i in range(6)})
        chain = ba.defaultdict(dict)
        for i in range(5):                       # five pairs between 甲二 and 乙二, five firms on each side
            chain[f"x{i}"][f"y{i}"] = link("customer")
            chain[f"y{i}"][f"x{i}"] = link("supplier")
        for i in range(6):                       # six pairs between 甲二 and 丙二, all through one hub x0
            chain["x0"][f"z{i}"] = link("customer")
            chain[f"z{i}"]["x0"] = link("supplier")
        returns = {(code, self.D1): (-0.08 if code.startswith("y") and code != "y5" else 0.0) for code in industry_map}
        returns.update({(code, self.D0): 0.0 for code in industry_map})
        relations, rows, calendar = self.build(returns, dict(chain), industry_map)
        self.assertEqual(dict(relations.linked_l2[("甲", "甲二")]), {("乙", "乙二"): 5})   # the hub-only link is not an industry link
        self.assertIn("chain_industry:down", relations.features(rows[f"x5_{self.D1}"], calendar.windows(self.D1)))   # x5 has no partner of its own
        self.assertNotIn("chain_industry:down", relations.features(rows[f"z1_{self.D1}"], calendar.windows(self.D1)))

    def test_second_level_fallback_uses_the_whole_second_level_industry(self):
        industry_map = {f"p{i}": ("甲", "乙", "大组") for i in range(10)}
        industry_map.update({f"q{i}": ("甲", "乙", "小组") for i in range(3)})
        groups = ba.fine_groups(set(industry_map), industry_map)
        self.assertEqual((groups["p0"][0], groups["q0"]), ("L3", ("L2", "甲", "乙")))
        returns = {(code, self.D1): (-0.08 if code in ("p0", "p1", "p2") else 0.0) for code in industry_map}
        relations, rows, calendar = self.build(returns, {}, industry_map, groups)
        peers, movers = relations._peers_on("q0", self.D1)
        self.assertEqual((peers, movers[-1]), (12, ["p0", "p1", "p2"]))                  # twelve peers, not the two other fallback stocks
        self.assertIn("peer_cluster:down", relations.features(rows[f"q0_{self.D1}"], calendar.windows(self.D1)))
        self.assertEqual(relations._peers_on("p9", self.D1)[0], 9)                        # a third-level stock keeps its own group


class AdmissionTests(unittest.TestCase):
    def rows(self, cells):
        """cells: (date, industry, prev, bin, n, p_feature, p_event) with deterministic counts and independence within the cell."""
        out = []
        for day, industry, prev, bin_, n, p_feature, p_event in cells:
            exposed, events = round(n * p_feature), round(n * p_event)
            both = round(n * p_feature * p_event)
            for i in range(n):
                has = i < exposed
                event = (i < both) if has else (i - exposed < events - both)
                out.append({"date": day, "_industry": industry, "_prev_state": prev, "_chain_bin": bin_, "_lead_defined": True,
                            "return": -0.08 if event else -0.01,
                            "_features": {"chain_shock:down", "lead_chain_prev:down", "peer_shock:down"} if has else set()})
        return out

    def test_joint_strata_remove_what_separate_strata_leave(self):
        cells = [(day, industry, prev, "1", 1000, 0.9 if (industry, prev) == ("X", "down") else 0.1, 0.9 if (industry, prev) == ("X", "down") else 0.1)
                 for day in (1, 2, 3, 4) for industry in ("X", "Y") for prev in ("down", "flat")]
        table = ba.calibrate(self.rows(cells), -1, 0.05, bootstrap=40)["features"]
        lead = table["lead_chain_prev:down"]
        self.assertGreater(lead["ratios"]["date_industry"], 2)         # each separate control still shows a large ratio
        self.assertGreater(lead["ratios"]["date_prev"], 2)
        self.assertAlmostEqual(lead["ratios"]["chain_joint_prev"], 1.0, places=6)
        self.assertAlmostEqual(lead["credit_ratio"], 1.0, places=6)
        self.assertEqual((lead["admitted"], lead["reason"], ba._stats(lead)["w"]), (False, "below_threshold", 0.0))

    def test_unidentified_control_means_no_credit(self):
        cells = [(1, "X", "flat", "1", 40, 1.0, 1.0), (1, "Y", "flat", "1", 400, 0.05, 0.0)]   # no stratum holds both events and non-events
        table = ba.calibrate(self.rows(cells), -1, 0.05, bootstrap=40)["features"]
        shock = table["peer_shock:down"]                                # an existing kind judged within date and industry
        self.assertGreater(shock["likelihood_ratio"], 10)
        self.assertIsNone(shock["ratios"]["date_industry"])
        self.assertIsNone(shock["credit_ratio"])
        self.assertEqual((shock["admitted"], shock["reason"]), (False, "not_identified"))
        self.assertEqual(ba._stats(shock), {"w": 0.0, "lr": None, "er": shock["event_rate_given_feature"], "n": 40, "wd": 2, "why": "not_identified"})

    def test_registered_feature_without_support_is_reported(self):
        table = ba.calibrate(self.rows([(1, "X", "flat", "1", 50, 0.2, 0.2)]), -1, 0.05, bootstrap=20, registered=["chain_industry:down"])["features"]
        self.assertEqual((table["chain_industry:down"]["events_with"], table["chain_industry:down"]["reason"]), (0, "no_support"))

    def test_lead_features_use_only_dates_that_have_a_previous_day(self):
        rows = self.rows([(2, "X", "flat", "1", 100, 0.5, 0.2)])
        first_day = self.rows([(1, "X", "flat", "1", 300, 0.0, 0.2)])
        for row in first_day:
            row["_lead_defined"] = False
        table = ba.calibrate(rows + first_day, -1, 0.05, bootstrap=20)
        self.assertEqual((table["events"], table["events_lead"], table["lead_dates"]), (80, 20, 1))
        entry = table["features"]["lead_chain_prev:down"]
        self.assertAlmostEqual(entry["p_given_event"], (10 + 0.5) / (20 + 1))           # 20 lead-eligible events, not 80

    def test_risk_ratio_is_reported_beside_the_likelihood_ratio(self):
        rows = [{"date": 1, "return": -0.08 if i < 50 else -0.01, "_features": {"anno:pledge:neg:prior"} if (i < 20 or 50 <= i < 60) else set()} for i in range(100)]
        entry = ba.calibrate(rows, -1, 0.05)["features"]["anno:pledge:neg:prior"]
        self.assertAlmostEqual(entry["likelihood_ratio"], (20.5 / 51) / (10.5 / 51))
        self.assertAlmostEqual(entry["risk_ratio"], (20.5 / 31) / (30.5 / 71))          # 2.0 against 1.5: the two are different quantities


class ScoringTests(unittest.TestCase):
    def entry(self, ratio, basis="date"):
        return {"events_with": 500, "others_with": 500, "likelihood_ratio": ratio, "credit_ratio": ratio, "credit_basis": basis,
                "event_rate_given_feature": 0.3, "admitted": ratio >= 1.5, "reason": None}

    def test_one_family_counts_once_at_its_largest_weight(self):
        table = {"features": {"peer_cluster:down": self.entry(2.0), "chain_shock:down": self.entry(4.0, "date+chain_joint"),
                              "chain_industry:down": self.entry(1.2, "date+date_industry"), "lead_own_prev:down": self.entry(9.0),
                              "anno:pledge:neg:prior": {"events_with": 500, "others_with": 500, "likelihood_ratio": 2.0, "event_rate_given_feature": 0.3}}}
        row = {"return": -0.10, "sample_median_return": 0.0, "_industry_median": None,
               "_features": {"peer_cluster:down", "chain_shock:down", "chain_industry:down", "lead_own_prev:down", "anno:pledge:neg:prior", "chain_shock:up"}}
        scored = ba.score_event(row, table)
        causes = {c["f"]: c for c in scored["causes"]}
        total = 0.75 + 0.5 + ba.FLOW_FLOOR                              # the family counts 0.75 (not 0.75 + 0.5), the filing 0.5
        self.assertAlmostEqual(causes["chain_shock:down"]["p"] + causes["peer_cluster:down"]["p"], 0.75 / total)
        self.assertAlmostEqual(causes["chain_shock:down"]["p"] / causes["peer_cluster:down"]["p"], 0.75 / 0.5)
        self.assertEqual((causes["chain_shock:down"]["g"], causes["chain_shock:down"]["wd"]), ("linked_moves", 3))
        self.assertNotIn("g", causes["anno:pledge:neg:prior"])
        self.assertAlmostEqual(sum(c["p"] for c in scored["causes"]), 1.0)
        self.assertEqual([c["f"] for c in scored["weak"]], ["chain_industry:down"])
        self.assertEqual([c["f"] for c in scored["contrary"]], ["chain_shock:up"])
        self.assertNotIn("lead_own_prev:down", [c["f"] for group in ("causes", "weak", "contrary") for c in scored[group]])   # benchmark only

    def test_every_registered_feature_has_a_direction_rule(self):
        inputs = {"industry_map": {"a": ("x", "y", "z")}, "chain": {"a": {}}}
        for feature in ba.registered_features(inputs):
            down, up = ba.feature_consistent(feature, -1), ba.feature_consistent(feature, +1)
            tag = feature.split(":")[1]
            self.assertEqual((down, up), {"down": (True, False), "neg": (True, False), "up": (False, True), "pos": (False, True), "neu": (True, True)}[tag], feature)
            self.assertIn("开盘前" if feature.startswith("lead_") else "", ba.feature_label(feature))
        self.assertEqual((ba.feature_consistent("gap_open_down", -1), ba.feature_consistent("gap_open_down", +1)), (True, False))
        with self.assertRaises(ValueError):
            ba.feature_consistent("chain_shcok:down", -1)               # a misspelt kind must not pass as evidence for both directions
        self.assertEqual(ba.registered_features(inputs, disabled=ba.NEW_KINDS), [])

    def test_opening_gap_does_not_depend_on_the_day_return(self):
        for value in (-0.2, 0.2):
            self.assertEqual(ba.flow_features({"return": value}, {"gap_return": -0.03}), {"gap_open_down"})


class PlaceboPoolTests(unittest.TestCase):
    def test_pools_prefer_same_industry_and_size_and_never_return_true_partners(self):
        industry_map = {f"t{i}": ("甲", "乙", "丙") for i in range(8)}
        industry_map.update({f"u{i}": ("甲", "乙", "丁") for i in range(2)})
        industry_map["s0"] = ("戊", "己", "庚")
        rows = [make_row(code, 20260702, 0.0) for code in industry_map]
        chain = {"s0": {"t0": link("supplier"), "u0": link("supplier"), "t7": link("customer", rp=True)}}
        relations = ba.Relations(rows, {}, empty_evidence(), ba.Calendar([20260701, 20260702]), chain, industry_map)
        size = {f"t{i}": i % 2 for i in range(8)}                      # t0, t2, t4, t6 share the tercile of t0
        pools = ba.placebo_pools(relations, industry_map, size)
        self.assertEqual(pools["t0"][0], ["t2", "t4", "t6"])           # first tier: third level and same size class
        self.assertEqual(pools["u0"][0], ["u1"])                       # too few in its own third level ...
        self.assertEqual(sorted(pools["u0"][3]), sorted(f"t{i}" for i in range(8)) + ["u1"])   # ... so the second level serves
        self.assertNotIn("t7", pools)                                   # an affiliated partner is not rewired at all
        rng = random.Random(1)
        seen = set()
        for _ in range(50):
            mapping, unfilled = ba.rewire(relations, pools, rng)
            pseudo = mapping["s0"]
            self.assertEqual((len(pseudo), unfilled), (2, 0))          # the partner count is preserved
            self.assertFalse(set(pseudo) & {"s0", "t0", "u0", "t7"})
            seen |= set(pseudo)
        self.assertTrue(seen & {"t2", "t4", "t6"})

    def test_rewiring_reports_slots_it_cannot_fill(self):
        industry_map = {"s0": ("戊", "己", "庚"), "t0": ("甲", "乙", "丙")}      # t0 is alone in its industry: no replacement exists
        rows = [make_row(code, 20260702, 0.0) for code in industry_map]
        relations = ba.Relations(rows, {}, empty_evidence(), ba.Calendar([20260701, 20260702]), {"s0": {"t0": link("supplier")}}, industry_map)
        mapping, unfilled = ba.rewire(relations, ba.placebo_pools(relations, industry_map, {}), random.Random(1))
        self.assertEqual((mapping["s0"], unfilled), ({}, 1))

    def test_linked_company_of_a_fallback_stock_must_be_outside_its_second_level_industry(self):
        industry_map = {f"p{i}": ("甲", "乙", "大组") for i in range(10)}
        industry_map.update({f"q{i}": ("甲", "乙", "小组") for i in range(3)})
        industry_map["z0"] = ("丙", "丁", "戊")
        groups = ba.fine_groups(set(industry_map), industry_map)
        rows = [make_row(code, 20260702, 0.0) for code in industry_map]
        relations = ba.Relations(rows, groups, empty_evidence(), ba.Calendar([20260701, 20260702]), {}, industry_map)
        self.assertTrue(relations.is_peer("q0", "p3"))                  # same second-level industry: a peer of the fallback stock
        self.assertFalse(relations.is_peer("p3", "q0"))                 # p3 keeps its third-level group, which q0 is not in
        self.assertFalse(relations.is_peer("q0", "z0"))

    def test_size_terciles_split_the_sample_in_three(self):
        moneyflow = {(f"c{i}", 20260701): {"turnoverValue": float(i + 1)} for i in range(9)}
        moneyflow[("c9", 20260701)] = {"turnoverValue": None}
        terciles = ba.size_terciles(moneyflow, {f"c{i}" for i in range(10)})
        self.assertEqual([terciles[f"c{i}"] for i in range(9)], [0, 0, 0, 1, 1, 1, 2, 2, 2])
        self.assertNotIn("c9", terciles)
        self.assertEqual(ba.size_terciles({}, {"c0"}), {})


class PlantedTruthTests(unittest.TestCase):
    """Four industries of 60 stocks; A-B and C-D stocks are linked one to one. A stock falls with its partner (same day),
    a C stock falls the day after its partner. The pipeline must credit exactly what was planted."""

    def simulate(self, same_day, next_day, seed=7):
        rng = random.Random(seed)
        names = {"A": ("甲", "甲二", "甲三"), "B": ("乙", "乙二", "乙三"), "C": ("丙", "丙二", "丙三"), "D": ("丁", "丁二", "丁三")}
        codes = {letter: [f"{letter}{i:02d}" for i in range(60)] for letter in names}
        industry_map = {code: names[letter] for letter, members in codes.items() for code in members}
        chain = {}
        for left, right in (("A", "B"), ("C", "D")):
            for a, b in zip(codes[left], codes[right]):
                chain.setdefault(a, {})[b] = link("supplier")
                chain.setdefault(b, {})[a] = link("customer")
        down, rows = {}, []
        for index, day in enumerate(DATES):
            for letter in ("B", "D", "A", "C"):
                for i, code in enumerate(codes[letter]):
                    probability = 0.08
                    if letter == "A" and down.get((codes["B"][i], day)):
                        probability = same_day
                    if letter == "C" and index and down.get((codes["D"][i], DATES[index - 1])):
                        probability = next_day
                    down[(code, day)] = rng.random() < probability
                    rows.append(make_row(code, day, -0.07 if down[(code, day)] else rng.choice((-0.01, 0.01))))
        inputs = {"rows": rows, "evidence": empty_evidence({code: levels[0] for code, levels in industry_map.items()}),
                  "industry_map": industry_map, "chain": chain, "intraday": {}, "moneyflow": {}}
        context = ba.featurize(inputs)
        calibrations = ba.calibrate_all(context["population"], ba.registered_features(inputs), bootstrap=200)
        report = ba.chain_placebo(context, calibrations, draws=40)
        return context, calibrations["down:0.05"]["features"], report

    def test_planted_effects_are_found(self):
        context, table, report = self.simulate(same_day=0.6, next_day=0.6)
        same, lead = table["chain_shock:down"], table["lead_chain_prev:down"]
        self.assertGreater(same["ratios"]["chain_joint"], 2.5)
        self.assertGreater(same["interval"][0], 1.5)
        self.assertLessEqual(same["placebo"]["p_value"], 0.05)
        self.assertTrue(same["admitted"], same)
        self.assertGreater(lead["ratios"]["chain_joint_prev"], 2.0)
        self.assertTrue(lead["admitted"], lead)
        self.assertAlmostEqual(report["down:0.05|chain_shock:down"]["true"], same["ratios"]["chain_joint"])   # the two code paths agree
        self.assertAlmostEqual(report["down:0.05|lead_chain_prev:down"]["true"], lead["ratios"]["chain_joint_prev"])
        self.assertFalse(table["chain_shock:up"]["admitted"])           # nothing was planted for rises
        self.assertEqual(len(context["relations"].linked_l2), 4)        # A-B and C-D, each seen from both sides
        self.assertEqual({row["_chain_bin"] for row in context["population"]}, {"1"})

    def test_nothing_is_found_when_nothing_is_planted(self):
        _, table, report = self.simulate(same_day=0.08, next_day=0.08, seed=11)
        for feature in ("chain_shock:down", "chain_shock:up", "lead_chain_prev:down", "lead_chain_prev:up"):
            self.assertFalse(table[feature]["admitted"], (feature, table[feature]))
        self.assertLess(abs(table["chain_shock:down"]["ratios"]["chain_joint"] - 1), 0.5)
        self.assertGreater(report["down:0.05|chain_shock:down"]["p_value"], 0.05)


if __name__ == "__main__":
    unittest.main()
