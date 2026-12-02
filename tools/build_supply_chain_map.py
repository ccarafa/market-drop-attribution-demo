"""Convert licensed customer and supplier disclosure tables into a private link file.

Input: the workbooks of the CNRDS listed-company supply-chain database (one
"customer names and revenue" table, one or more "supplier names and purchases"
tables). Only rows whose counterparty carries a listed-company stock code are
kept. Each row becomes a directed link supplier -> customer: in the customer
table the disclosing firm is the supplier, in a supplier table it is the
customer.

Output: a JSON file with one record per directed pair (first and last
disclosure date, whether any row labels the pair as a related party, which
tables it came from). It is the `--supply-chain` input of build_attribution.py.

The provider licenses these data for academic research and forbids
redistribution, so the workbooks and the link file stay outside the published
site. The site shows statistics derived from them and counts per event; it
names a linked company only when the builder is told the user holds permission.

Amounts and shares are not carried over: part of the rows are inferred from
the counterparty's own disclosure, so the two fields do not have one meaning.

Reading `.xlsx` needs the `openpyxl` package (not a site dependency).

Usage: python tools/build_supply_chain_map.py --customers <xlsx> --suppliers <xlsx> [--suppliers <xlsx>] --out <file.json>
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re

SOURCE_NOTE = "中国研究数据服务平台（CNRDS）上市公司供应链研究数据库：上市公司客户名称及收入、上市公司供应商名称及采购额"
CODE = re.compile(r"\d{1,6}")


def as_code(value):
    """Six-digit stock code, or None when the cell holds no code."""
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text.zfill(6) if CODE.fullmatch(text) else None


def as_day(value):
    """YYYYMMDD integer from a date cell or an ISO date string, or None."""
    if isinstance(value, datetime):
        return int(value.strftime("%Y%m%d"))
    if isinstance(value, date):
        return int(value.strftime("%Y%m%d"))
    text = str(value or "").strip()[:10]
    try:
        return int(datetime.strptime(text, "%Y-%m-%d").strftime("%Y%m%d"))
    except ValueError:
        return None


def build_links(tables):
    """tables: iterable of (kind, label, rows); kind is 'customers' or 'suppliers', rows are dicts keyed by the English field names.

    Returns (links, counts). A link is {"s": supplier, "c": customer, "first": day, "last": day, "rp": related party, "src": labels}.
    """
    pairs, counts = {}, {"rows": 0, "rows_with_listed_code": 0, "self_links": 0, "undated": 0}
    for kind, label, rows in tables:
        if kind not in ("customers", "suppliers"):
            raise ValueError("Unknown table kind: " + str(kind))
        for row in rows:
            firm = as_code(row.get("Scode"))
            if firm is None:      # the second header row holds the Chinese labels
                continue
            counts["rows"] += 1
            partner = as_code(row.get("LstScode"))
            if partner is None:
                continue
            counts["rows_with_listed_code"] += 1
            if partner == firm:
                counts["self_links"] += 1
                continue
            day = as_day(row.get("Anncdate"))
            if day is None:
                counts["undated"] += 1
                continue
            supplier, customer = (firm, partner) if kind == "customers" else (partner, firm)
            related = bool(str(row.get("Ctlprtrlat") or "").strip())
            entry = pairs.setdefault((supplier, customer), {"s": supplier, "c": customer, "first": day, "last": day, "rp": False, "src": set()})
            entry["first"], entry["last"] = min(entry["first"], day), max(entry["last"], day)
            entry["rp"] = entry["rp"] or related
            entry["src"].add(label)
    links = [{**entry, "src": sorted(entry["src"])} for _, entry in sorted(pairs.items())]
    counts.update({"directed_pairs": len(links), "related_party_pairs": sum(link["rp"] for link in links),
                   "first_disclosure": min((link["first"] for link in links), default=None),
                   "last_disclosure": max((link["last"] for link in links), default=None)})
    return links, counts


def read_rows(path: Path):
    from openpyxl import load_workbook
    sheet = load_workbook(str(path), read_only=True, data_only=True).worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [str(cell).strip() if cell is not None else "" for cell in next(rows)]
    for values in rows:
        yield dict(zip(header, values))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--customers", type=Path, action="append", default=[], help="Customer table workbook (the disclosing firm is the supplier)")
    parser.add_argument("--suppliers", type=Path, action="append", default=[], help="Supplier table workbook (the disclosing firm is the customer)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not args.customers and not args.suppliers:
        parser.error("Give at least one table")
    tables, files = [], []
    for kind, paths in (("customers", args.customers), ("suppliers", args.suppliers)):
        for index, path in enumerate(paths, 1):
            label = f"{kind}_{index}"
            tables.append((kind, label, read_rows(path)))
            files.append({"label": label, "kind": kind, "sha256": sha(path)})
    links, counts = build_links(tables)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"source": SOURCE_NOTE, "license": "academic research only; not for redistribution",
                                    "files": files, "counts": counts, "links": links}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps(counts, ensure_ascii=False))


if __name__ == "__main__":
    main()
