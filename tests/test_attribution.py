"""Unit tests for the attribution taxonomy and builder; standard library only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import attribution_taxonomy as tax  # noqa: E402
import build_attribution as ba  # noqa: E402


class TaxonomyTests(unittest.TestCase):
    def test_fine_label_wins_and_direction_cues(self):
        family, direction, informational = tax.classify_announcement("减持-股权变动", "重大事项-股份增减持", "某公司:控股股东减持股份结果的公告")
        self.assertEqual((family, direction, informational), ("share_reduction", -1, True))
        family, direction, _ = tax.classify_announcement("减持-股权变动", "", "某公司:关于董事增持股份计划的公告")
        self.assertEqual((family, direction), ("share_increase", +1))

    def test_coarse_atom_fallback_and_routine_families(self):
        family, _, informational = tax.classify_announcement("其他", "交易提示-交易异动", "某公司:股票交易异常波动公告")
        self.assertEqual((family, informational), ("abnormal_trading", True))
        family, _, informational = tax.classify_announcement("股东大会-日常经营", "一般公告-股东大会公告", "某公司:2026年第一次临时股东会资料")
        self.assertEqual((family, informational), ("governance", False))

    def test_risk_warning_withdrawal_is_positive(self):
        family, direction, _ = tax.classify_announcement("风险警示-交易提示", "交易提示-风险提示", "ST某某:关于申请撤销公司股票交易其他风险警示的公告")
        self.assertEqual((family, direction), ("risk_warning", +1))
        _, direction, _ = tax.classify_announcement("风险警示-交易提示", "", "*ST某某:关于公司股票可能被终止上市的风险提示公告")
        self.assertEqual(direction, -1)

    def test_news_tags(self):
        tags = tax.classify_news("证监会就减持新规征求意见，光伏板块承压", ["600001"], {"600001": "银行"})
        self.assertTrue(tags["regulator"])
        self.assertIn("电力设备", tags["industries"])
        self.assertIn("银行", tags["industries"])
        self.assertEqual(tags["tickers"], ["600001"])
        self.assertEqual(tax.classify_news("美联储加息预期升温", [], {})["macro"], True)


class WindowTests(unittest.TestCase):
    def test_windows_follow_trading_calendar(self):
        calendar = ba.Calendar([20260701, 20260702, 20260703, 20260706])
        w = calendar.windows(20260701)
        self.assertEqual(w["pre_open"], (ba.ms_at(20260630, 15, 0), ba.ms_at(20260701, 9, 30)))
        self.assertEqual(w["post_close"], (ba.ms_at(20260701, 15, 0), ba.ms_at(20260702, 9, 30)))
        self.assertEqual(w["prior"], (ba.ms_at(20260624, 15, 0), ba.ms_at(20260630, 15, 0)))
        self.assertIsNone(calendar.windows(20260622))

    def test_index_slicing_is_left_open_right_closed(self):
        index = ba.Index()
        for ts in (10, 20, 30):
            index.add("k", ts, {"ts": ts})
        index.finish()
        self.assertEqual([i["ts"] for i in index.between("k", 10, 30)], [20, 30])
        self.assertEqual(index.between("missing", 0, 100), [])


class ScoringTests(unittest.TestCase):
    def make_population(self):
        rows = []
        for i in range(400):
            event = i < 100
            feats = set()
            if event and i % 2 == 0 or (not event and i % 20 == 0):
                feats.add("anno:share_reduction:neg:pre_open")
            if event and i % 4 == 0 or (not event and i % 4 == 1):
                feats.add("anno:buyback:pos:pre_open")
            rows.append({"return": -0.08 if event else -0.01, "_features": feats})
        return rows

    def test_calibration_counts_and_ratio(self):
        table = ba.calibrate(self.make_population(), -1, 0.05)
        self.assertEqual((table["events"], table["others"]), (100, 300))
        entry = table["features"]["anno:share_reduction:neg:pre_open"]
        self.assertEqual((entry["events_with"], entry["others_with"]), (50, 15))
        self.assertGreater(entry["likelihood_ratio"], 5)
        self.assertAlmostEqual(entry["p_given_event"] - entry["p_given_other"], entry["excess"])

    def test_scores_conserve_probability_mass_and_respect_direction(self):
        table = ba.calibrate(self.make_population(), -1, 0.05)
        row = {"return": -0.10, "sample_median_return": -0.02, "_industry_median": -0.05,
               "_features": {"anno:share_reduction:neg:pre_open", "anno:buyback:pos:pre_open", "volume_ratio_ge2", "explain:earnings"}}
        scored = ba.score_event(row, table)
        self.assertEqual(scored["direction"], -1)
        self.assertAlmostEqual(scored["market_share"], 0.2)
        self.assertAlmostEqual(scored["industry_share"], 0.3)
        total = scored["market_share"] + scored["industry_share"] + sum(c["p"] for c in scored["causes"])
        self.assertAlmostEqual(total, 1.0)
        self.assertEqual([c["f"] for c in scored["contrary"]], ["anno:buyback:pos:pre_open"])
        self.assertEqual([c["f"] for c in scored["explanations"]], ["explain:earnings"])
        self.assertIn("flow", [c["f"] for c in scored["causes"]])
        flow = next(c for c in scored["causes"] if c["f"] == "flow")
        self.assertEqual([s["f"] for s in flow["signals"]], ["volume_ratio_ge2"])

    def test_flow_is_sole_cause_without_information(self):
        table = ba.calibrate(self.make_population(), -1, 0.05)
        row = {"return": -0.06, "sample_median_return": 0.001, "_industry_median": None, "_features": set()}
        scored = ba.score_event(row, table)
        self.assertEqual(len(scored["causes"]), 1)
        self.assertAlmostEqual(scored["causes"][0]["p"], 1.0)

    def test_threshold_level_is_strict(self):
        self.assertEqual(ba.threshold_level(-0.05), 0.03)
        self.assertEqual(ba.threshold_level(-0.0500001), 0.05)
        self.assertEqual(ba.threshold_level(-0.02), None)
        self.assertEqual(ba.threshold_level(0.021), 0.02)
        self.assertEqual(ba.threshold_level(-0.03 - 1e-9), 0.03)

    def test_moneyflow_features_use_turnover_shares(self):
        mf = {"turnoverValue": 1e8, "mainFlow": -1.5e7, "netFlowXL": -6e6, "smainFlow": 1.5e7}
        self.assertEqual(ba.moneyflow_features(mf), {"main_outflow_heavy", "xl_outflow_heavy", "retail_absorbing"})
        self.assertEqual(ba.moneyflow_features({"turnoverValue": 1e8, "mainFlow": 2e7, "netFlowXL": 1e6, "smainFlow": -2e7}), {"main_inflow_heavy"})
        self.assertEqual(ba.moneyflow_features({"turnoverValue": 0, "mainFlow": -1}), set())
        self.assertEqual(ba.moneyflow_features(None), set())
        self.assertTrue(ba.feature_consistent("main_outflow_heavy", -1))
        self.assertFalse(ba.feature_consistent("main_outflow_heavy", +1))
        self.assertTrue(ba.feature_consistent("main_inflow_heavy", +1))

    def test_feature_consistency(self):
        self.assertTrue(ba.feature_consistent("anno:share_reduction:neg:pre_open", -1))
        self.assertFalse(ba.feature_consistent("anno:share_reduction:neg:pre_open", +1))
        self.assertTrue(ba.feature_consistent("anno:earnings:neu:prior", +1))
        self.assertTrue(ba.feature_consistent("news_industry_regulator:neg:pre_open", -1))
        self.assertFalse(ba.feature_consistent("news_industry_regulator:neg:pre_open", +1))
        self.assertTrue(ba.feature_consistent("news_industry_regulator:neu:intraday", +1))
        self.assertTrue(ba.feature_consistent("limit_down_touched", -1))
        self.assertFalse(ba.feature_consistent("limit_down_touched", +1))
        self.assertFalse(ba.feature_consistent("explain:earnings", -1))

    def test_fine_industry_share_covers_only_what_market_and_industry_left(self):
        table = ba.calibrate(self.make_population(), -1, 0.05)
        row = {"return": -0.10, "sample_median_return": -0.02, "_industry_median": -0.05, "_fine_median": -0.07, "_features": set()}
        scored = ba.score_event(row, table)
        self.assertAlmostEqual(scored["fine_share"], 0.2)      # 0.7 covered by the fine median, 0.5 already taken
        self.assertAlmostEqual(scored["stock_specific_share"], 0.3)
        self.assertAlmostEqual(scored["market_share"] + scored["industry_share"] + scored["fine_share"] + sum(c["p"] for c in scored["causes"]), 1.0)
        # A fine median that explains less than market and industry already do adds nothing, and never goes negative.
        self.assertEqual(ba.score_event({**row, "_fine_median": -0.03}, table)["fine_share"], 0.0)
        self.assertEqual(ba.score_event({**row, "_fine_median": 0.04}, table)["fine_share"], 0.0)
        # The industry moved against the stock: the fine median is credited for its own level only, not for the gap to the industry.
        opposite = ba.score_event({"return": -0.06, "sample_median_return": -0.03, "_industry_median": -0.01, "_fine_median": -0.04, "_features": set()}, table)
        self.assertAlmostEqual(opposite["market_share"], 0.5)
        self.assertAlmostEqual(opposite["industry_share"], 0.0)
        self.assertAlmostEqual(opposite["fine_share"], 4 / 6 - 0.5)


class RelationTests(unittest.TestCase):
    DAY = 20260702
    GROUP = ("L3", "一级", "二级", "三级")

    def setUp(self):
        returns = {"s0": -0.07, "s1": -0.08, "s2": -0.06, "s3": 0.07, "s4": -0.01, "s5": 0.0, "s6": -0.02, "x8": -0.10, "x9": -0.09}
        self.rows = [{"symbol": code, "date": self.DAY, "return": value, "screened": True} for code, value in returns.items()]
        self.rows.append({"symbol": "s7", "date": self.DAY, "return": -0.20, "screened": False})  # excluded from peers
        self.group_of = {f"s{i}": self.GROUP for i in range(8)}
        self.calendar = ba.Calendar([20260701, self.DAY, 20260703])
        before_open, after_open = ba.ms_at(20260701, 18, 0), ba.ms_at(self.DAY, 10, 0)
        anno, news = ba.Index(), ba.Index()
        anno.add("s1", before_open, {"id": 1, "ts": before_open, "title": "关于股东减持计划的公告", "family": "share_reduction", "direction": -1, "informational": True})
        anno.add("s2", before_open, {"id": 2, "ts": before_open, "title": "回购进展", "family": "buyback", "direction": 1, "informational": True})  # wrong direction
        news.add("s3", after_open, {"id": "n3", "ts": after_open, "title": "某公司中标", "source": "来源", "url": "https://example.org/n3"})
        anno.finish()
        news.finish()
        link = lambda ts, key: {"id": key, "ts": ts, "title": "共同提及", "source": "来源", "url": "https://example.org/" + key}
        self.evidence = {"anno": anno, "news_company": news,
                         "links": {"s0": {"x9": link(before_open, "l9"), "x8": link(after_open, "l8"), "s2": link(before_open, "l2")}}}
        self.relations = ba.Relations(self.rows, self.group_of, self.evidence, self.calendar)
        self.windows = self.calendar.windows(self.DAY)
        self.row = {row["symbol"]: row for row in self.rows}

    def test_movers_and_their_own_evidence(self):
        movers = self.relations.movers
        self.assertEqual(set(code for code, _ in movers), {"s0", "s1", "s2", "s3", "x8", "x9"})  # strict 5%, screened only
        self.assertTrue(movers[("s1", self.DAY)]["evidence"])
        self.assertFalse(movers[("s2", self.DAY)]["evidence"])   # a positive filing does not explain a fall
        self.assertTrue(movers[("s3", self.DAY)]["evidence"])    # an article naming the company counts

    def test_peer_features_exclude_the_stock_itself(self):
        feats = self.relations.features(self.row["s0"], self.windows)
        self.assertEqual(feats, {"peer_cluster:down", "peer_shock:down", "peer_shock:up", "related_shock:down"})
        # For s1 the only peer with evidence is s1 itself, which is never its own peer.
        self.assertEqual(self.relations.features(self.row["s1"], self.windows), {"peer_cluster:down", "peer_shock:up"})
        self.assertEqual(self.relations.features(self.row["x9"], self.windows), set())  # no group, no links of its own

    def test_links_must_predate_the_open_and_leave_the_group(self):
        items = self.relations.items(self.row["s0"], self.windows)
        self.assertEqual([code for code, _ in items["related"]], ["x9"])  # x8 linked after the open, s2 is a group peer
        self.assertEqual(items["peers"], ["s1", "s2"])                    # evidence first, then size
        self.assertEqual(items["peers_opposite"], ["s3"])
        self.assertEqual((items["n"], items["same"], items["same_with_evidence"], items["opposite"]), (6, 2, 1, 1))

    def test_fine_groups_fall_back_to_second_level(self):
        industry_map = {f"a{i}": ("甲", "乙", "丙") for i in range(6)}
        industry_map.update({f"b{i}": ("甲", "丁", f"戊{i}") for i in range(6)})
        industry_map["c0"] = ("己", "庚", "辛")
        groups = ba.fine_groups(set(industry_map) | {"unmapped"}, industry_map)
        self.assertEqual(groups["a0"], ("L3", "甲", "乙", "丙"))
        self.assertEqual(groups["b0"], ("L2", "甲", "丁"))
        self.assertNotIn("c0", groups)
        self.assertNotIn("unmapped", groups)

    def test_relation_features_are_credited_only_within_strata(self):
        rows = []
        for day, industry, size, events, exposed in ((1, "X", 60, 30, True), (1, "Y", 60, 6, False), (2, "X", 60, 3, False), (2, "Y", 60, 3, False)):
            for i in range(size):
                rows.append({"date": day, "_industry": industry, "return": -0.08 if i < events else -0.01,
                             "_features": {"peer_cluster:down", "peer_shock:down"} if exposed else set()})
        table = ba.calibrate(rows, -1, 0.05)["features"]
        cluster, shock = table["peer_cluster:down"], table["peer_shock:down"]
        self.assertGreater(cluster["likelihood_ratio"], cluster["within_date_ratio"])   # the pooled ratio also counts the bad day itself
        self.assertAlmostEqual(cluster["within_date_ratio"], (30 * 84 / 120) / (30 * 36 / 120))
        self.assertAlmostEqual(cluster["credit_ratio"], cluster["within_date_ratio"])
        self.assertAlmostEqual(shock["within_industry_date_ratio"], 1.0)                # nothing left inside the industry's day
        self.assertAlmostEqual(shock["credit_ratio"], 1.0)
        self.assertEqual(ba._stats(shock)["w"], 0.0)
        self.assertGreater(ba._stats(cluster)["w"], 0.0)
        self.assertEqual((ba._stats(cluster)["wd"], ba._stats(shock)["wd"]), (1, 2))

    def test_industry_headlines_get_no_credit_for_the_day_itself(self):
        rows = []
        for day, events, exposed in ((1, 60, True), (2, 6, False)):   # a bad day for everyone that also carries an industry headline
            for i in range(120):
                rows.append({"date": day, "_industry": "X", "return": -0.08 if i < events else -0.01,
                             "_features": {"news_industry_regulator:neg:intraday", "anno:pledge:neg:prior"} if exposed else set()})
        table = ba.calibrate(rows, -1, 0.05)["features"]
        headline, filing = table["news_industry_regulator:neg:intraday"], table["anno:pledge:neg:prior"]
        self.assertGreater(headline["likelihood_ratio"], 2.5)   # pooled: 60 of 66 events against 60 of 174 others
        self.assertAlmostEqual(headline["within_date_ratio"], 1.0)
        self.assertAlmostEqual(headline["credit_ratio"], 1.0)
        self.assertEqual(ba._stats(headline)["w"], 0.0)
        # A company's own filing is not a day-shared feature and keeps the pooled ratio.
        self.assertNotIn("within_date_ratio", filing)
        self.assertEqual(filing["credit_ratio"], filing["likelihood_ratio"])

    def test_relation_direction_and_labels(self):
        self.assertTrue(ba.feature_consistent("peer_cluster:down", -1))
        self.assertFalse(ba.feature_consistent("peer_shock:down", +1))   # a peer's fall is contrary evidence for a rise
        self.assertTrue(ba.feature_consistent("related_shock:up", +1))
        for feature in ba.RELATION_LABELS:
            self.assertEqual(ba.feature_label(feature), ba.RELATION_LABELS[feature])

    def test_hong_kong_codes_are_not_padded_into_a_shares(self):
        tags = tax.classify_news("某港股公司公告", ["02643", "600001"], {"002643": "基础化工", "600001": "银行"})
        self.assertEqual(tags["tickers"], ["600001"])
        self.assertEqual(tags["industries"], ["银行"])

    def test_industry_map_uses_the_latest_entry_on_or_before_the_date(self):
        import build_industry_map as bim
        from datetime import date
        codes = [("110101", "农林牧渔", "种植业", "种子"), ("480301", "银行", "股份制银行Ⅱ", "股份制银行Ⅲ"), ("110100", "农林牧渔", "种植业", "")]
        history = [("1", date(2014, 1, 1), "110101"), ("1", date(2021, 7, 30), "480301"), ("1", date(2026, 9, 1), "110101"),
                   ("2", date(2027, 1, 1), "110101"), ("3", date(2020, 1, 1), "110100")]
        stocks = bim.build_map(codes, history, date(2026, 7, 31))
        self.assertEqual(stocks, {"000001": ["银行", "股份制银行Ⅱ", "股份制银行Ⅲ", "480301"]})


if __name__ == "__main__":
    unittest.main()
