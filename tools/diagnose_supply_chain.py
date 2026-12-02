"""Pre-specified diagnostics for the supply-chain, linked-industry and pre-open features.

Runs the same featurize and calibration steps as build_attribution.py and adds what
the build does not publish per event:

  * variants of the partner-move feature (customers or suppliers only, recent or older
    links, related-party links alone, partners in another or the same first-level
    industry, partners with or without news of their own, without hub partners);
  * the partner-move feature inside restricted populations (stocks with at most five
    partners; days with and without a fine-industry peer cluster);
  * the placebo in which every partner is replaced by a random stock of its industry;
  * how concentrated the exposure is (dates, originating partners, the ten largest);
  * a null check: returns are shuffled among stocks within each date, which removes every
    link between a stock and its peers or partners: the stratified ratios should return to one,
    while pooled ratios need not, because dates still differ in how many stocks move;
  * for pre-open features, whether the first half of the dates selects the feature (ratio at
    least 1.5) and whether the second half agrees (at least 1.2), and how many tests were run.

Variants and restricted populations are reported only; they never decide whether a
feature is credited. The output holds counts and ratios, no company names.

Usage: python tools/diagnose_supply_chain.py --daily <parquet> --evidence <dir> --industry-map <json> --supply-chain <json> [--moneyflow <dir>] [--out <json>]
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_attribution as ba  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RECENT_FROM = 20220101
HUB_PARTNERS = 20
SMALL_DEGREE = 5
NULL_SEED = 20261204
VARIANTS = {
    "customer": lambda me, other, info, mover, industry: info["role"] in ("customer", "both"),
    "supplier": lambda me, other, info, mover, industry: info["role"] in ("supplier", "both"),
    "recent": lambda me, other, info, mover, industry: info["last"] >= RECENT_FROM,
    "older": lambda me, other, info, mover, industry: info["last"] < RECENT_FROM,
    "cross": lambda me, other, info, mover, industry: bool(industry.get(me)) and bool(industry.get(other)) and industry[me][0] != industry[other][0],
    "same": lambda me, other, info, mover, industry: bool(industry.get(me)) and bool(industry.get(other)) and industry[me][0] == industry[other][0],
    "informed": lambda me, other, info, mover, industry: mover["evidence"],
    "uninformed": lambda me, other, info, mover, industry: not mover["evidence"],
}
REPORTED = ("peer_cluster", "peer_shock", "related_shock", "chain_shock", "chain_industry", "news_fine") + ba.LEAD_KINDS
FIELDS = ("events_with", "others_with", "likelihood_ratio", "risk_ratio", "event_rate_given_feature", "event_rate_without_feature", "ratios",
          "credit_basis", "credit_ratio", "earlier_rule", "interval", "undefined_draws", "leave_one_date_out", "dates_with", "informative", "halves",
          "halves_credit", "half_dates",
          "placebo", "admitted", "reason")


def register_variants():
    """Diagnostic kinds are calibrated exactly like the partner-move feature."""
    kinds = tuple(f"dx_{name}" for name in list(VARIANTS) + ["nohub", "affiliated"])
    for kind in kinds:
        ba.REPORT_STRATA[kind], ba.CREDIT_STRATA[kind] = ba.REPORT_STRATA["chain_shock"], ba.CREDIT_STRATA["chain_shock"]
    ba.DIRECTION_TAGGED = tuple(ba.DIRECTION_TAGGED) + kinds
    ba.NEW_KINDS = tuple(ba.NEW_KINDS) + kinds
    return kinds


def variant_features(industry_map):
    def extra(row, windows, relations):
        code, day, feats = row["symbol"], row["date"], set()
        partners = relations.chain.get(code, {})
        for sign, tag in ((-1, "down"), (1, "up")):
            for other, _ in relations._chain_movers(code, day)[sign]:
                info, mover = partners[other], relations.movers[(other, day)]
                for name, keep in VARIANTS.items():
                    if keep(code, other, info, mover, industry_map):
                        feats.add(f"dx_{name}:{tag}")
                if len(relations.chain.get(other, {})) <= HUB_PARTNERS:
                    feats.add(f"dx_nohub:{tag}")
            if relations._chain_movers(code, day, relations.chain_affiliated)[sign]:    # related-party links, which the features exclude
                feats.add(f"dx_affiliated:{tag}")
        return feats
    return extra


def same_direction(feature, direction):
    """Whether the feature's own tag (second part of its name) points the way of the event direction; a tone-free tag always does."""
    tag = feature.split(":")[1]
    return tag == "neu" or (tag in ("down", "neg")) == (direction < 0)


def pick(table, kinds, direction, both=False):
    """Entries of the given kinds. By default only features that point the way of the event direction (the tests);
    with both=True also the opposite-direction entries, which can only ever be contrary evidence."""
    return {feature: {**{field: entry.get(field) for field in FIELDS if field in entry}, "same_direction": same_direction(feature, direction)}
            for feature, entry in sorted(table.items())
            if feature.split(":")[0] in kinds and (both or same_direction(feature, direction))}


def concentration(context, direction, threshold):
    """Where the exposure of the partner-move feature comes from, for events of one direction and threshold."""
    relations, tag = context["relations"], "down" if direction < 0 else "up"
    partner_days, partners, dates, events = Counter(), Counter(), Counter(), 0
    for row in context["population"]:
        r = row["return"]
        is_event = (r < -threshold - ba.TOLERANCE) if direction < 0 else (r > threshold + ba.TOLERANCE)
        if not is_event or f"chain_shock:{tag}" not in row["_features"]:
            continue
        events += 1
        dates[row["date"]] += 1
        for other, _ in relations._chain_movers(row["symbol"], row["date"])[direction]:
            partner_days[(other, row["date"])] += 1
            partners[other] += 1
    top = sum(count for _, count in partners.most_common(10))
    total = sum(partners.values())
    return {"exposed_events": events, "dates": len(dates), "largest_date_share": max(dates.values()) / events if events else None,
            "originating_partner_days": len(partner_days), "originating_partners": len(partners),
            "top10_partner_share_of_links": top / total if total else None}


def null_check(inputs, seed=NULL_SEED):
    """Shuffle returns among screened stocks within each date and recompute every ratio; they should be close to one."""
    rng = random.Random(seed)
    by_date = defaultdict(list)
    rows = [dict(row) for row in inputs["rows"]]
    for row in rows:
        if row["screened"] and row["return"] is not None:
            by_date[row["date"]].append(row)
    for day in sorted(by_date):
        values = [row["return"] for row in by_date[day]]
        rng.shuffle(values)
        for row, value in zip(by_date[day], values):
            row["return"] = value
    context = ba.featurize({**inputs, "rows": rows})
    calibrations = ba.calibrate_all(context["population"], ba.registered_features(inputs), bootstrap=0)
    out = {}
    for key, table in calibrations.items():
        out[key] = {feature: {"events_with": entry["events_with"], "others_with": entry["others_with"], "likelihood_ratio": entry["likelihood_ratio"],
                              "ratios": entry.get("ratios"), "credit_ratio": entry.get("credit_ratio")}
                    for feature, entry in pick(table["features"], REPORTED, table["direction"]).items()}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--moneyflow", type=Path)
    parser.add_argument("--industry-map", type=Path, required=True)
    parser.add_argument("--supply-chain", type=Path, required=True)
    parser.add_argument("--placebo-draws", type=int, default=ba.PLACEBO_DRAWS)
    parser.add_argument("--skip-null", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / ".runtime" / "supply-chain-diagnostics.json")
    args = parser.parse_args()
    inputs = ba.load_inputs(args.daily, args.evidence, None, args.moneyflow, args.industry_map, args.supply_chain)
    null = None if args.skip_null else null_check(inputs)      # first, on copies of the rows, before the real features are attached
    kinds = register_variants()
    context = ba.featurize(inputs, extra_features=variant_features(inputs["industry_map"]))
    population, relations = context["population"], context["relations"]
    registered = ba.registered_features(inputs) + [f"{kind}:{tag}" for kind in kinds for tag in ("down", "up")]
    calibrations = ba.calibrate_all(population, registered)
    placebo = ba.chain_placebo(context, calibrations, args.placebo_draws)
    degree = {code: len(partners) for code, partners in relations.chain.items()}
    report = {"schema_version": 1, "note": "Counts and ratios only. Variants and restricted populations are diagnostics and do not decide credit.",
              "inputs": {"population": len(population), "dates": len(context["by_date"]), "stocks_with_partner": len(relations.chain),
                         "pairs_in_sample": sum(degree.values()) // 2, "linked_stock_days": sum(1 for row in population if row["_chain_bin"]),
                         "partner_bins": dict(Counter(row["_chain_bin"] for row in population if row["_chain_bin"])),
                         "linked_industry_pairs": sum(len(v) for v in relations.linked_l2.values()) // 2,
                         "stocks_in_linked_industries": sum(1 for code in {row["symbol"] for row in population} if relations.linked_l2.get(relations.l2_of.get(code))),
                         "fine_keywords": len(inputs["evidence"].get("fine_keywords", {})),
                         "prev_state": dict(Counter(row["_prev_state"] for row in population)),
                         "fallback_group_stocks": sum(1 for group in context["group_of"].values() if group[0] == "L2")},
              "settings": {"recent_from": RECENT_FROM, "hub_partners": HUB_PARTNERS, "small_degree": SMALL_DEGREE, "placebo_draws": args.placebo_draws,
                           "bootstrap_draws": ba.BOOTSTRAP_DRAWS, "min_lr": ba.MIN_LR},
              "calibration": {}, "restricted": {}, "concentration": {}, "placebo": placebo, "null_shuffled_returns": null}
    for key, table in calibrations.items():
        direction, threshold = table["direction"], table["threshold"]
        tag = "down" if direction < 0 else "up"
        report["calibration"][key] = {"events": table["events"], "others": table["others"], "base_rate": table["base_rate"],
                                      "events_lead": table["events_lead"], "others_lead": table["others_lead"], "base_rate_lead": table["base_rate_lead"],
                                      "features": pick(table["features"], REPORTED + kinds, direction),
                                      "opposite_direction": {f: e for f, e in pick(table["features"], REPORTED, direction, both=True).items() if not e["same_direction"]}}
        subsets = {"at_most_five_partners": [row for row in population if degree.get(row["symbol"], 0) <= SMALL_DEGREE],
                   "peer_cluster_present": [row for row in population if f"peer_cluster:{tag}" in row["_features"]],
                   "peer_cluster_absent": [row for row in population if f"peer_cluster:{tag}" not in row["_features"]]}
        report["restricted"][key] = {}
        for name, rows in subsets.items():
            sub = ba.calibrate(rows, direction, threshold, bootstrap=0)
            entry = sub["features"].get(f"chain_shock:{tag}")
            report["restricted"][key][name] = ({"rows": len(rows), "events": sub["events"], "events_with": entry["events_with"], "others_with": entry["others_with"],
                                                "likelihood_ratio": entry["likelihood_ratio"], "ratios": entry.get("ratios"), "credit_ratio": entry.get("credit_ratio")}
                                               if entry else {"rows": len(rows), "events": sub["events"], "events_with": 0})
        report["concentration"][key] = concentration(context, direction, threshold)
    lead, tests = {}, 0
    for key, table in calibrations.items():
        for feature, entry in table["features"].items():
            kind = feature.split(":")[0]
            if kind not in ba.NEW_KINDS or kind.startswith("dx_") or not same_direction(feature, table["direction"]):
                continue
            tests += 1
            if kind in ba.LEAD_KINDS and entry.get("halves"):
                first, second = entry["halves"]
                lead[f"{key}|{feature}"] = {"first_half": first, "second_half": second, "selected_in_first_half": first is not None and first >= ba.MIN_LR,
                                            "agrees_in_second_half": first is not None and first >= ba.MIN_LR and second is not None and second >= ba.ADMIT_LOWER,
                                            "full_sample": entry.get("credit_ratio"), "admitted": entry.get("admitted"), "reason": entry.get("reason")}
    report["lead_halves"] = lead
    report["tests_run"] = {"new_features_times_calibration_groups": tests,
                           "note": "Tests are the new features whose own direction matches the calibration group, the benchmark included; every one is in "
                                   "calibration[key].features. Entries of the opposite direction are in calibration[key].opposite_direction; they are never candidates."}
    report["inputs"]["affiliated_pairs_excluded"] = sum(len(v) for v in relations.chain_affiliated.values()) // 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(args.out), "keys": len(report["calibration"]), "placebo_features": len(placebo), "null": null is not None}))


if __name__ == "__main__":
    main()
