"""Convert the public Shenwan 2021 industry classification into a compact map.

Inputs are the two workbooks the classification's publisher offers for download
(the stock history `StockClassifyUse_stock.xls` and the code table
`SwClassCode_2021.xls`). The output maps each stock code to its first-, second-
and third-level industry names as of a given date and is the `--industry-map`
input of build_attribution.py. The workbooks and the map stay outside the
published site; the site shows each sample stock's industry names only.

Reading `.xls` needs the `xlrd` package (not a site dependency).

Usage: python tools/build_industry_map.py --source <dir> --as-of 20260731 --out <file.json>
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
from pathlib import Path

SOURCE_NOTE = "申万行业分类标准 2021 版公开文件（StockClassifyUse_stock.xls、SwClassCode_2021.xls）"
EXCEL_EPOCH = datetime(1899, 12, 30)


def excel_day(value) -> date:
    return (EXCEL_EPOCH + timedelta(days=float(value))).date()


def build_map(code_rows, history_rows, as_of: date):
    """code_rows: (industry code, level 1, level 2, level 3); history_rows: (stock, entry date, industry code)."""
    names = {str(code).strip(): tuple(str(x).strip() for x in levels) for code, *levels in code_rows}
    history = defaultdict(list)
    for stock, entered, code in history_rows:
        history[str(stock).strip().zfill(6)].append((entered, str(code).strip()))
    stocks = {}
    for stock, entries in history.items():
        current = [code for entered, code in sorted(entries) if entered <= as_of]
        levels = names.get(current[-1]) if current else None
        if levels and all(levels):  # only complete third-level assignments
            stocks[stock] = [*levels, current[-1]]
    return stocks


def read_sheet(path: Path):
    import xlrd
    sheet = xlrd.open_workbook(str(path)).sheet_by_index(0)
    return [sheet.row_values(i) for i in range(1, sheet.nrows)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Directory holding the two downloaded workbooks")
    parser.add_argument("--as-of", required=True, help="Classification date, YYYYMMDD")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    as_of = datetime.strptime(args.as_of, "%Y%m%d").date()
    code_rows = [row[:4] for row in read_sheet(args.source / "SwClassCode_2021.xls")]
    history_rows = [(row[0], excel_day(row[1]), row[2]) for row in read_sheet(args.source / "StockClassifyUse_stock.xls")]
    stocks = build_map(code_rows, history_rows, as_of)
    args.out.write_text(json.dumps({"source": SOURCE_NOTE, "as_of": args.as_of, "stocks": stocks},
                                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps({"stocks": len(stocks), "as_of": args.as_of}, ensure_ascii=False))


if __name__ == "__main__":
    main()
