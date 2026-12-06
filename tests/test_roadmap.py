"""The progress-and-roadmap data must repeat the published attribution numbers and name nobody."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_roadmap  # noqa: E402


class RoadmapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((ROOT / "data/attribution/index.json").read_text(encoding="utf-8"))
        path = ROOT / "data/roadmap.json"
        cls.plan = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def setUp(self):
        if self.plan is None:
            self.skipTest("roadmap data not built")

    def test_make_up_adds_to_one_and_counts_every_event(self):
        makeup = self.plan["makeup"]
        self.assertAlmostEqual(makeup["total"], 1.0, places=6)      # shard values are rounded to four and six decimals
        self.assertEqual(makeup["events"], self.index["summary"]["strict_down5_events"])
        self.assertAlmostEqual(makeup["top_dates_share"], sum(t["share"] for t in makeup["top_dates"]))
        # "credited in" counts events, so the announcement row must equal the published profile of the index
        profile = self.index["summary"]["cause_profile"]["down:0.05"]
        announcements = next(r for r in makeup["rows"] if r["name"] == "本公司公告")
        self.assertAlmostEqual(announcements["credited_in"], profile["company_information"] / makeup["events"])

    def test_tests_repeat_the_published_calibration(self):
        fresh = build_roadmap.tests(self.index)
        self.assertEqual(self.plan["tests"], json.loads(json.dumps(fresh)))
        self.assertEqual(fresh["tested"], 66)
        for row in fresh["rows"]:
            self.assertFalse(row["down"]["admitted"] or row["up"]["admitted"], row["feature"])

    def test_every_requirement_is_complete(self):
        rows = self.plan["requirements"]
        self.assertEqual(len(rows), 14)
        for row in rows:
            self.assertIn(row["status"], ("done", "partial", "missing"))
            self.assertTrue(all(row[key] for key in ("topic", "asks", "now", "can_do", "needs")))

    def test_no_person_secret_or_local_path_in_the_page_files(self):
        for name in ("roadmap.html", "assets/roadmap.js", "data/roadmap.json", "tools/build_roadmap.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertFalse(re.search(r"[A-Za-z]:[\\/]|\.docx|老师|教授|[0-9a-f]{32,}", text), name)


if __name__ == "__main__":
    unittest.main()
