"""Unit tests for the supply-chain link converter; standard library only."""
from datetime import date, datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import build_supply_chain_map as scm  # noqa: E402


def row(firm, partner, day, relation=None, **extra):
    return {"Scode": firm, "LstScode": partner, "Anncdate": day, "Ctlprtrlat": relation, **extra}


class LinkTests(unittest.TestCase):
    def test_direction_follows_the_table(self):
        tables = [("customers", "customers_1", [row("000001", "600002", "2024-03-30")]),      # 000001 sells to 600002
                  ("suppliers", "suppliers_1", [row("000001", "300003", "2019-12-31")])]      # 000001 buys from 300003
        links, counts = scm.build_links(tables)
        self.assertEqual([(l["s"], l["c"]) for l in links], [("000001", "600002"), ("300003", "000001")])
        self.assertEqual(counts["directed_pairs"], 2)

    def test_pairs_merge_dates_sources_and_related_party_flag(self):
        tables = [("customers", "customers_1", [row("000001", "600002", "2021-04-01"), row("000001", "600002", "2024-03-30", "联营公司")]),
                  ("suppliers", "suppliers_1", [row("600002", "000001", "2019-12-31")])]      # the same pair seen from the buyer's side
        links, counts = scm.build_links(tables)
        self.assertEqual(len(links), 1)
        self.assertEqual((links[0]["first"], links[0]["last"], links[0]["rp"]), (20191231, 20240330, True))
        self.assertEqual(links[0]["src"], ["customers_1", "suppliers_1"])
        self.assertEqual(counts["related_party_pairs"], 1)

    def test_rows_without_a_listed_code_self_links_and_label_rows_are_dropped(self):
        tables = [("suppliers", "suppliers_1", [
            row("股票代码", "公司股票代码", "公告日期"),          # the second header row of the workbook
            row("000001", None, "2020-01-02"),                # counterparty not listed
            row("000001", "nan", "2020-01-02"),
            row("000001", "000001", "2020-01-02"),            # a firm is not its own supplier
            row("000001", "600002", "not a date"),
            row("21", "833266.0", datetime(2020, 5, 6)),      # short code and a numeric cell
            row("000021", "2", date(2021, 5, 6)),
        ])]
        links, counts = scm.build_links(tables)
        self.assertEqual([(l["s"], l["c"], l["first"], l["last"]) for l in links], [("000002", "000021", 20210506, 20210506), ("833266", "000021", 20200506, 20200506)])
        self.assertEqual((counts["rows"], counts["rows_with_listed_code"], counts["self_links"], counts["undated"]), (6, 4, 1, 1))

    def test_unknown_table_kind_is_an_error(self):
        with self.assertRaises(ValueError):
            scm.build_links([("partners", "x", [])])


if __name__ == "__main__":
    unittest.main()
