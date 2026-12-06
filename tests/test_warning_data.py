"""The published early-warning pilot files must agree with each other and name nobody."""
import hashlib
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
DATA = ROOT / "data" / "warning"


class WarningDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.built = all((DATA / name).is_file() for name in ("lists.json", "results.json", "warnings.json", "events.json"))
        if cls.built:
            cls.lists, cls.results, cls.warnings, cls.events = (json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
                                                                for name in ("lists", "results", "warnings", "events"))

    def setUp(self):
        if not self.built:
            self.skipTest("pilot data not built")

    def test_outcomes_were_computed_from_the_saved_lists(self):
        digest = hashlib.sha256((DATA / "lists.json").read_bytes()).hexdigest()
        self.assertEqual({self.results["lists_sha256"], self.warnings["lists_sha256"], self.events["lists_sha256"]}, {digest})
        size = self.results["params"]["list_size"]
        for day, saved in zip(self.warnings["days"], self.lists["daily"]):
            self.assertEqual(day["date"], saved["date"])
            for name in self.results["list_names"]:
                self.assertEqual([row[0] for row in day["lists"][name]], saved["rankings"][name][:size])

    def test_every_list_has_the_same_size_from_the_same_pool(self):
        size = self.results["params"]["list_size"]
        self.assertEqual(self.lists["warning_days"], self.results["warning_days"])
        self.assertEqual(len(self.lists["daily"]), 8)
        for day in self.lists["daily"]:
            pool, strong = set(day["pool"]), set(day["strong"])
            self.assertTrue(strong <= pool)
            self.assertTrue(all(code[:2] in ("00", "30", "60", "68") for code in pool))
            for name, ranking in day["rankings"].items():
                self.assertEqual(len(set(ranking[:size])), size)
                self.assertTrue(set(ranking) <= (pool if name in ("volatility", "recent_fall") else strong), name)
            self.assertEqual(set(day["ties_at_100"].values()), {1})        # no ties at the cut-off

    def test_classes_add_up_and_rates_use_the_stated_denominators(self):
        classes, days = self.results["classes"], len(self.results["warning_days"])
        for name, spec in self.results["specs"].items():
            for key, entry in {**spec["lists"], **spec["base"]}.items():
                total = entry["total"]
                self.assertEqual(sum(total[c] for c in classes), total["warnings"], (name, key))
                self.assertEqual(total["judged"], total["early"] + total["late"] + total["none"])
                self.assertAlmostEqual(total["early_rate"], total["early"] / total["judged"], places=5)
                self.assertAlmostEqual(total["early_all"], total["early"] / total["warnings"], places=5)
                self.assertEqual(sum(row["early"] for row in entry["per_day"]), total["early"])
                self.assertLessEqual(total["strict"], total["early"])
                self.assertGreaterEqual(total["lead1"], total["lead3"])
                self.assertGreaterEqual(total["lead3"], total["early"])
            for key in self.results["list_names"]:
                self.assertEqual(spec["lists"][key]["total"]["warnings"], 100 * days)
            self.assertEqual(spec["lists"]["recent_fall"]["total"]["early"] <= spec["lists"]["recent_fall_strong"]["total"]["early"], True)
            self.assertEqual(spec["base"]["pool"]["total"]["early"], spec["base"]["strong_pool"]["total"]["early"])   # a weak stock is never early
            self.assertEqual(spec["base"]["pool"]["total"]["warnings"], sum(len(day["pool"]) for day in self.lists["daily"]))

    def test_event_tables_match_their_summaries(self):
        names = self.events["list_names"]
        for spec, rows in self.events["events"].items():
            summary = self.results["events"][spec]
            self.assertEqual(len(rows), summary["events"])
            self.assertEqual(len({row[0] for row in rows}), summary["stocks"])
            eligible = [row for row in rows if row[9] > 0]
            self.assertEqual(len(eligible), summary["eligible"])
            self.assertEqual(sum(row[8] > 0 for row in rows), summary["admissible"])
            for i, name in enumerate(names):
                detected = sum(i in row[10] for row in rows)
                self.assertEqual(detected, summary["detection"][name]["detected"])
                self.assertEqual(detected + summary["detection"][name]["missed"], summary["eligible"])
                self.assertLessEqual(summary["detection"][name]["detected_and_classed_early"], detected)
                self.assertLessEqual(detected, summary["recall_upper_bound"])
            self.assertTrue(all(row[9] <= row[8] and (row[9] > 0 or not row[10]) for row in rows))
            self.assertTrue(all(row[3] <= -row[4] + 1e-4 for row in rows))  # every listed decline is beyond its threshold (four-decimal rounding)
        self.assertEqual(self.results["events"]["uniform"]["early_warnings_outside_list"], 0)

    def test_samples_and_differences_are_complete(self):
        self.assertEqual([s["class"] for s in self.results["samples"]], ["early"] * 3 + ["none"] * 3)
        for sample in self.results["samples"]:
            self.assertTrue(sample["known"]["threshold"] and sample["rank"] <= 100)
            self.assertEqual(sample["class"] == "early", sample["lead"] is not None and sample["lead"] >= 5)
        for spec in ("adaptive", "uniform", "single"):
            for diff in self.results["specs"][spec]["differences"]:
                self.assertEqual(diff["days_positive"] + diff["days_negative"] + diff["days_zero"], len(diff["per_day"]))
                self.assertAlmostEqual(diff["pooled_diff"], diff["pooled_a"] - diff["pooled_b"], places=5)

    def test_no_person_secret_or_local_path_in_the_page_files(self):
        for name in ("warning.html", "assets/warning.js", "tools/warning_pilot.py", "tools/build_warning_pilot.py", "docs/WARNING_PILOT.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertFalse(re.search(r"[A-Za-z]:[\\/]|\.docx|老师|教授|[0-9a-f]{32,}", text), name)
        for name in ("results.json", "warnings.json", "events.json", "lists.json"):
            text = (DATA / name).read_text(encoding="utf-8")
            self.assertFalse(re.search(r"[A-Za-z]:[\\/]|\.docx|\.env|token", text, re.I), name)


if __name__ == "__main__":
    unittest.main()
