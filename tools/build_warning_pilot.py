"""Early-warning pilot on the July 2026 sample: lists first, outcomes afterwards.

Stage `lists` assembles the panel from the local daily aggregates, the private money-flow files, the filing metadata and
the public industry classification, writes every day's pool and rankings to data/warning/lists.json and records the
file's SHA-256. Stage `outcomes` reads that file back, checks the hash, and only then judges the warnings. `all` runs
the two in this order. The rules live in tools/warning_pilot.py; docs/WARNING_PILOT.md describes them.

    python tools/build_warning_pilot.py --daily <daily parquet> --evidence <evidence dir> --moneyflow <money-flow dir> \
        --industry-map <industry map json> [--stage lists|outcomes|all]
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import statistics
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_attribution as ba  # noqa: E402
import warning_pilot as wp  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "warning"
SIDE = ROOT / ".runtime" / "warning_pilot"
WARNING_DAYS = range(5, 13)          # D6 .. D13: five earlier trading days exist and the observation period is complete
DEPTH = 200                          # rankings are stored this deep; a list of K stocks is the first K
SIZES = (50, 100, 200)
LISTS = ("volatility", "recent_fall", "own", "cross", "volatility_strong", "recent_fall_strong")
SPECS = {                            # name -> (window N, constant threshold or None for the stock-adaptive one)
    "adaptive": (3, None), "uniform": (3, 0.10), "single": (1, 0.05), "uniform08": (3, 0.08), "uniform12": (3, 0.12)}
MAIN_SPECS = ("adaptive", "uniform", "single")
PAIRS = (("cross", "own"), ("cross", "volatility"), ("cross", "recent_fall"), ("cross", "volatility_strong"),
         ("cross", "recent_fall_strong"), ("cross", "strong_pool"), ("own", "volatility_strong"), ("own", "recent_fall_strong"),
         ("own", "strong_pool"), ("volatility", "pool"), ("recent_fall", "pool"))
DRIVERS = ("market", "liquidity", "fundamentals", "stampede", "policy")
MARKET_MOVE = -0.03
SAMPLES_PER_CLASS = 3


def compact(value, digits=6):
    return None if value is None else round(float(value), digits)


def load_flow(directory):
    """(code, day) -> money-flow record with the stock's short name on that day."""
    out = {}
    for path in sorted(Path(directory).glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not payload.get("complete"):
            continue
        for row in payload.get("rows", []):
            code = str(row.get("ticker") or "").zfill(6)
            day = str(row.get("tradeDate") or "").replace("-", "")
            if len(code) == 6 and code.isdigit() and day.isdigit():
                record = {k: row.get(k) for k in ba.MONEYFLOW_FIELDS}
                record["name"] = row.get("secShortName") or ""
                out[(code, int(day))] = record
    return out


def number(value):
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def assemble(inputs, flow):
    """The Panel of the sample month and the counts that describe how it was put together."""
    rows = inputs["rows"]
    days = sorted({r["date"] for r in rows})
    index = {day: t for t, day in enumerate(days)}
    codes = sorted({r["symbol"] for r in rows})
    other = sorted({code[:2] for code in codes} - {"00", "30", "60", "68"})
    if other:
        raise ValueError(f"codes outside the Shanghai and Shenzhen A-share boards: {other}")
    flow_days = sorted({day for _, day in flow})
    earlier = [day for day in flow_days if day < days[0]]
    if flow_days[len(earlier):] != days:
        raise ValueError("money-flow dates do not cover the sample days")
    last_name = {}
    for (code, day) in sorted(flow, key=lambda key: key[1]):
        if flow[(code, day)]["name"]:
            last_name[code] = flow[(code, day)]["name"]
    for code, name in inputs["evidence"]["stock_name"].items():
        last_name.setdefault(code, name)

    def name_on(code, day):
        return (flow.get((code, day)) or {}).get("name") or last_name.get(code, "")
    have = defaultdict(set)
    for r in rows:
        have[r["symbol"]].add(index[r["date"]])
    returns = {code: [None] * len(days) for code in codes}
    broken, volume, spread, imbalance = defaultdict(set), defaultdict(dict), defaultdict(dict), defaultdict(dict)
    locked, exrights = set(), set()
    counts = Counter()
    for r in rows:
        code, t = r["symbol"], index[r["date"]]
        counts["rows"] += 1
        usable = r["return"] is not None and r["_valid_price"] and abs(r["return"]) <= 0.5 + wp.TOLERANCE
        gap = r["reference_gap"]
        if not usable:
            broken[code].add(t)
            counts["unusable_rows"] += 1
            continue
        if gap is not None and abs(gap) > 0.01 + wp.TOLERANCE:
            if t - 1 in have[code]:
                exrights.add((code, t))          # the reference close was adjusted: the return against it is the adjusted return
            else:
                broken[code].add(t)              # a move over a day without a row cannot be told from an adjustment
                counts["gap_after_missing_day"] += 1
                continue
        returns[code][t] = r["return"]
        if number(r["volume"]) is not None:
            volume[code][t] = r["volume"]
        if number(r["spread"]) is not None and r["spread"] > 0:
            spread[code][t] = r["spread"]
        if number(r["imbalance"]) is not None:
            imbalance[code][t] = r["imbalance"]
        if r["last_price"] <= wp.limit_down_price(r["prev_close"], wp.limit_width(code, name_on(code, r["date"]), r["date"])) + 1e-9:
            locked.add((code, t))
    counts["usable_rows"] = sum(v is not None for series in returns.values() for v in series)
    counts["ex_rights_rows"] = len(exrights)
    counts["lower_limit_closes"] = len(locked)
    history, flows = {}, {}
    for code in codes:
        price = []
        for day in earlier:
            record = flow.get((code, day)) or {}
            value, shares = number(record.get("turnoverValue")), number(record.get("turnoverVol"))
            price.append(value / shares if value and shares and value > 0 and shares > 0 else None)
        raw = [price[i] / price[i - 1] - 1.0 if price[i] and price[i - 1] else None for i in range(1, len(price))]
        widths = [wp.limit_width(code, name_on(code, day), day) for day in earlier[1:]]
        history[code], dropped = wp.clean_history(raw, widths)
        counts["june_returns"] += len(history[code])
        counts["june_returns_dropped"] += dropped
        series = []
        for day in flow_days:
            record = flow.get((code, day)) or {}
            main, value = number(record.get("mainFlow")), number(record.get("turnoverValue"))
            series.append((main, value) if main is not None and value and value > 0 else None)
        flows[code] = series
    calendar = ba.Calendar(days)
    anno = inputs["evidence"]["anno"]
    filings = {}
    for t in WARNING_DAYS:
        windows = calendar.windows(days[t])
        start, end = windows["prior"][0], windows["pre_open"][1]
        midnight = ba.ms_at(days[t], 0, 0)
        for code in codes:
            for record in anno.between(code, start, end):
                if record["ts"] == midnight:          # a date-only stamp on the warning day: the hour is unknown, so it is not used
                    counts["date_only_stamps_skipped"] += record["informational"] and record["direction"] == -1
                elif record["informational"] and record["direction"] == -1:
                    filings[(code, t)] = True
    counts["negative_filing_stock_days"] = len(filings)
    panel = wp.Panel(days, returns, broken=dict(broken), history=history, volume=dict(volume), locked=locked, spread=dict(spread),
                     imbalance=dict(imbalance), flow=flows, filings=filings, industry=inputs["industry_map"])
    return panel, {"counts": dict(counts), "exrights": exrights, "name_on": name_on, "last_name": last_name, "calendar": calendar,
                   "earlier_days": earlier}


def stage_lists(panel, extra, sources):
    daily = []
    for t in WARNING_DAYS:
        day = panel.lists(t, depth=DEPTH)
        for name in LISTS:
            if len(day["lists"][name]) < max(SIZES):
                raise ValueError(f"{name} holds fewer than {max(SIZES)} stocks on {panel.days[t]}")
        daily.append({"date": panel.days[t], "pool": day["pool"], "strong": day["strong"],
                      "rankings": {name: day["lists"][name] for name in LISTS}, "ties_at_100": day["ties"]})
    payload = {"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "params": panel.p,
               "days": panel.days, "warning_days": [panel.days[t] for t in WARNING_DAYS], "depth": DEPTH, "lists": list(LISTS),
               "panel_counts": extra["counts"], "sources": sources, "daily": daily}
    OUT.mkdir(parents=True, exist_ok=True)
    SIDE.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (OUT / "lists.json").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    (SIDE / "lists.sha256").write_text(digest + "\n", encoding="utf-8")
    print(f"lists written: {len(data)} bytes, sha256 {digest}")
    for item in daily:
        print(item["date"], "pool", len(item["pool"]), "not weak", len(item["strong"]), "ties", item["ties_at_100"])
    return digest


class Judge:
    """Outcomes of every pool stock on every warning day under each threshold rule, and the tables built from them."""

    def __init__(self, panel, lists):
        self.panel = panel
        self.index = {day: t for t, day in enumerate(panel.days)}
        self.daily = {self.index[item["date"]]: item for item in lists["daily"]}
        self.days = sorted(self.daily)
        self.pool = {t: self.daily[t]["pool"] for t in self.days}
        self.strong = {t: set(self.daily[t]["strong"]) for t in self.days}
        self.outcomes = {}
        for spec, (window, constant) in SPECS.items():
            table = {}
            for t in self.days:
                for code in self.pool[t]:
                    theta = panel.adaptive(code, t) if constant is None else constant
                    table[(t, code)] = panel.outcome(code, t, theta, window=window)
            self.outcomes[spec] = table

    def members(self, name, t, size):
        if name == "pool":
            return self.pool[t]
        if name == "strong_pool":
            return [code for code in self.pool[t] if code in self.strong[t]]
        return self.daily[t]["rankings"][name][:size]

    def per_day(self, spec, name, size):
        return {t: wp.tally([self.outcomes[spec][(t, code)] for code in self.members(name, t, size)]) for t in self.days}

    def stats(self, spec, name, size=100):
        """Totals, the daily table, and the distinct stocks and declines behind the early detections."""
        table = self.outcomes[spec]
        per_day = self.per_day(spec, name, size)
        everything = [(t, code, table[(t, code)]) for t in self.days for code in self.members(name, t, size)]
        total = wp.tally([o for _, _, o in everything])
        early = [(t, code, o) for t, code, o in everything if o["class"] == "early"]
        falls = [(t, o) for t, _, o in everything if o["class"] in ("early", "late")]
        day_mean = {}
        for key in ("early_rate", "fall_rate", "rise_rate", "strict_rate", "lead1_rate", "lead3_rate"):
            values = [per_day[t][key] for t in self.days if per_day[t][key] is not None]
            day_mean[key] = compact(statistics.fmean(values)) if values else None
        return {"total": {k: (compact(v) if isinstance(v, float) else v) for k, v in total.items()},
                "day_mean": day_mean,
                "per_day": [{"date": self.panel.days[t], **{k: per_day[t][k] for k in ("warnings", "judged", *wp.CLASSES)},
                             "rises": round((per_day[t]["rise_rate"] or 0) * per_day[t]["judged"])} for t in self.days],
                "not_weak": sum(code in self.strong[t] for t, code, _ in everything),
                "negative_filing": sum(bool(self.panel.filings.get((code, t))) for t, code, _ in everything),
                "early_crossing_dates": {str(self.panel.days[day]): count for day, count in sorted(Counter(o["first"] for _, _, o in early).items())},
                "early_stocks": len({code for _, code, _ in early}),
                "early_declines": len({(code, o["first"]) for _, code, o in early}),
                "lead_days": dict(sorted(Counter(o["lead"] for _, o in falls).items())),
                "crossing_days": dict(sorted(Counter(o["first"] - t for t, o in falls).items()))}

    def difference(self, spec, a, b, size=100):
        """Difference in early-detection rate between two lists (or a list and a pool), by day and pooled."""
        day_a, day_b = self.per_day(spec, a, size), self.per_day(spec, b, size)
        rows = []
        for t in self.days:
            ra, rb = day_a[t]["early_rate"], day_b[t]["early_rate"]
            rows.append({"date": self.panel.days[t], "a": compact(ra), "b": compact(rb), "diff": compact(ra - rb) if None not in (ra, rb) else None})
        pair_a = {t: (day_a[t]["early"], day_a[t]["judged"]) for t in self.days}
        pair_b = {t: (day_b[t]["early"], day_b[t]["judged"]) for t in self.days}
        pooled = [sum(v[0] for v in pair.values()) / max(1, sum(v[1] for v in pair.values())) for pair in (pair_a, pair_b)]
        diffs = [r["diff"] for r in rows if r["diff"] is not None]
        return {"a": a, "b": b, "pooled_a": compact(pooled[0]), "pooled_b": compact(pooled[1]), "pooled_diff": compact(pooled[0] - pooled[1]),
                "days_positive": sum(d > 0 for d in diffs), "days_negative": sum(d < 0 for d in diffs), "days_zero": sum(d == 0 for d in diffs),
                "resampling_spread": [compact(v) for v in (wp.resampling_spread(pair_a, pair_b) or [])] or None, "per_day": rows}


def event_table(panel, judge, spec, extra, context):
    """The month's declines under one rule, listed without looking at any warning, and what each list did with them."""
    window, constant = SPECS[spec]
    events = []
    for code in panel.codes:
        events += panel.rounds(code, threshold=constant, window=window) if constant is not None else \
            panel.rounds(code, threshold_at=panel.adaptive, window=window)
    days = judge.days
    top = {name: {t: set(judge.members(name, t, 100)) for t in days} for name in LISTS}
    in_list = {(code, o["first"]) for name in LISTS for t in days for code in top[name][t]
               for o in [judge.outcomes[spec][(t, code)]] if o["class"] == "early"}
    listed = {(e["code"], e["first"]) for e in events}
    mismatched = 0
    detection = {name: {"detected": 0, "detected_and_classed_early": 0, "expected_random": 0.0} for name in LISTS}
    slots, eligible_count = Counter(), 0
    for event in events:
        event["drivers"] = drivers(panel, event, window, extra, context)
        event["admissible"] = panel.admissible(event, days)
        event["eligible"] = panel.eligible(event, days, judge.strong, window)
        event["detected_by"] = [name for name in LISTS if any(event["code"] in top[name][t] for t in event["eligible"])]
        if not event["eligible"]:
            continue
        eligible_count += 1
        mismatched += sum(judge.outcomes[spec][(t, event["code"])]["class"] != "early" for t in event["eligible"])
        for t in event["eligible"]:
            slots[(t, event["code"])] += 1
        for name in LISTS:
            detection[name]["detected"] += name in event["detected_by"]
            detection[name]["detected_and_classed_early"] += any(event["code"] in top[name][t] and judge.outcomes[spec][(t, event["code"])]["class"] == "early"
                                                                 for t in event["eligible"])
            miss = 1.0
            for t in event["eligible"]:
                base = len(judge.strong[t]) if name in ("own", "cross", "volatility_strong", "recent_fall_strong") else len(judge.pool[t])
                miss *= 1.0 - min(1.0, 100.0 / base)
            detection[name]["expected_random"] += 1.0 - miss
    for name in LISTS:
        detection[name]["missed"] = eligible_count - detection[name]["detected"]
        detection[name]["recall"] = compact(detection[name]["detected"] / eligible_count) if eligible_count else None
        detection[name]["expected_random"] = compact(detection[name]["expected_random"], 2)

    def driver_shares(subset):
        return {"n": len(subset), **{d: compact(sum(d in e["drivers"] for e in subset) / len(subset), 4) if subset else None for d in DRIVERS},
                "none": compact(sum(not e["drivers"] for e in subset) / len(subset), 4) if subset else None}
    eligible = [e for e in events if e["eligible"]]
    tercile, industry = context["size_tercile"], panel.industry
    summary = {
        "events": len(events), "stocks": len({e["code"] for e in events}),
        "left_censored": sum(e["censored"] for e in events), "lookback_truncated": sum(e["truncated"] for e in events),
        "start_unknown": sum(e["onset"] is None for e in events),
        "admissible": sum(bool(e["admissible"]) for e in events), "eligible": eligible_count,
        "recall_upper_bound": recall_bound(slots, days, eligible_count),
        "eligible_days_not_classed_early": mismatched,
        "early_warnings_outside_list": len(in_list - listed),
        "detection": detection,
        "drivers": {"all": driver_shares(events),
                    "by_turnover_tercile": {str(k): driver_shares([e for e in events if tercile.get(e["code"]) == k]) for k in (0, 1, 2)},
                    "by_industry": {name: driver_shares([e for e in events if (industry.get(e["code"]) or (None,))[0] == name])
                                    for name in sorted({levels[0] for levels in industry.values()})},
                    "eligible": driver_shares(eligible),
                    "by_list": {name: {"detected": driver_shares([e for e in eligible if name in e["detected_by"]]),
                                       "missed": driver_shares([e for e in eligible if name not in e["detected_by"]])} for name in LISTS}},
    }
    return events, summary


def recall_bound(slots, days, eligible_count):
    """No list of 100 a day can detect more events than this: each day's 100 stock-days with the most eligible events, summed."""
    total = 0
    for t in days:
        total += sum(sorted((n for (day, _), n in slots.items() if day == t), reverse=True)[:100])
    return min(eligible_count, total)


def drivers(panel, event, window, extra, context):
    """Rule-based labels for the days from the start of the decline to the first crossing; descriptive, not causal."""
    first = event["first"]
    start = event["onset"] if event["onset"] is not None else first - window + 1
    span = range(max(0, start), first + 1)
    code, labels = event["code"], []
    market = math.prod(1.0 + context["market_median"][t] for t in span) - 1.0
    if market <= MARKET_MOVE:
        labels.append("market")
    feats = set()
    for t in span:
        feats |= context["features"].get((code, panel.days[t]), set())
    if "spread_ratio_ge1_5" in feats:
        labels.append("liquidity")
    if any(f.startswith(("anno:earnings:", "anno:risk_warning:")) for f in feats):
        labels.append("fundamentals")
    if feats & {"main_outflow_heavy", "xl_outflow_heavy", "volume_ratio_ge2"} or any((code, t) in panel.locked for t in span):
        labels.append("stampede")
    if any(f.startswith(("news_industry_regulator:neg:", "anno:policy:", "anno:litigation:")) for f in feats):
        labels.append("policy")
    return labels


def readings(panel, t, code, day_lists):
    """What was known about a stock when the day's list was fixed."""
    feats, ranks, scores = day_lists["features"], day_lists["ranks"], day_lists["scores"]
    return {"sigma": compact(scores["sigma"][code]), "threshold": compact(panel.adaptive(code, t)), "recent_5d": compact(scores["recent"][code]),
            "spread_ratio": compact(feats["spread"][code], 4), "spread_rank": compact(ranks["spread"][code], 4),
            "outflow_3d": compact(feats["outflow"][code], 4), "outflow_rank": compact(ranks["outflow"][code], 4),
            "imbalance_change": compact(feats["imbalance"][code], 4), "imbalance_rank": compact(ranks["imbalance"][code], 4),
            "negative_filing": feats["filing"][code] == 1.0,
            "peer_spread": compact(feats["peer_spread"][code], 4), "peer_spread_rank": compact(ranks["peer_spread"][code], 4),
            "peer_outflow": compact(feats["peer_outflow"][code], 4), "peer_outflow_rank": compact(ranks["peer_outflow"][code], 4),
            "score": compact(scores["cross"][code], 4)}


def samples(panel, judge, extra, inputs):
    """Fixed-template notes for a few warnings of the cross-stock list: three early detections and three without a fall."""
    table = judge.outcomes["adaptive"]
    anno = inputs["evidence"]["anno"]
    out = []
    for wanted in ("early", "none"):
        picked = sorted(((t, code) for t in judge.days for code in judge.members("cross", t, 100) if table[(t, code)]["class"] == wanted),
                        key=lambda key: wp.tie_key(key[1], panel.days[key[0]]))[:SAMPLES_PER_CLASS]
        for t, code in picked:
            o = table[(t, code)]
            day_lists = panel.lists(t, depth=DEPTH)
            windows = extra["calendar"].windows(panel.days[t])
            filings = [{"title": r["title"], "time": ba.iso(r["ts"]), "family": ba.FAMILIES[r["family"]][0]}
                       for r in anno.between(code, windows["prior"][0], windows["pre_open"][1]) if r["informational"] and r["direction"] == -1][:3]
            worst = min((panel.move(code, end - 3, end) for end in range(t + 3, t + 11)), default=None)
            out.append({"date": panel.days[t], "code": code, "name": extra["last_name"].get(code, ""),
                        "industry": list(panel.industry.get(code, ())), "rank": judge.members("cross", t, 100).index(code) + 1,
                        "known": readings(panel, t, code, day_lists), "filings": filings, "class": wanted,
                        "first_crossing": panel.days[o["first"]] if "first" in o else None,
                        "start_of_decline": panel.days[o["onset"]] if "onset" in o else None, "lead": o.get("lead"),
                        "day_return": compact(o.get("t_return")), "worst_3d_move": compact(worst)})
    return out


def stage_outcomes(panel, extra, inputs, expected_hash):
    data = (OUT / "lists.json").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    recorded = (SIDE / "lists.sha256").read_text(encoding="utf-8").strip()
    if digest != recorded or (expected_hash and digest != expected_hash):
        raise ValueError("lists.json is not the file written by the lists stage")
    lists = json.loads(data)
    judge = Judge(panel, lists)
    context = ba.featurize(inputs)
    by_day = defaultdict(list)
    for code in panel.codes:
        for t in range(panel.n):
            if panel.valid(code, t):
                by_day[t].append(panel.returns[code][t])
    context["market_median"] = {t: statistics.median(by_day[t]) for t in range(panel.n)}
    context["features"] = {(row["symbol"], row["date"]): row["_features"] for row in context["rows"]}
    exrights = extra["exrights"]

    specs = {}
    for spec in SPECS:
        window, constant = SPECS[spec]
        entry = {"window": window, "threshold": constant,
                 "lists": {name: judge.stats(spec, name) for name in LISTS},
                 "base": {name: judge.stats(spec, name) for name in ("pool", "strong_pool")}}
        if spec in MAIN_SPECS:
            entry["differences"] = [judge.difference(spec, a, b) for a, b in PAIRS]
            entry["sizes"] = {str(size): {name: {k: judge.stats(spec, name, size)["total"][k] for k in ("warnings", "judged", "early", "late", "early_rate", "fall_rate", "rise_rate")}
                                          for name in LISTS} for size in SIZES}
        for item in list(entry["base"].values()):
            item.pop("early_stocks"), item.pop("early_declines")
        specs[spec] = entry
    adaptive_values = [panel.adaptive(code, t) for t in judge.days for code in judge.pool[t]]
    thresholds = {"floor_share": compact(sum(v <= panel.p["adaptive_floor"] + 1e-12 for v in adaptive_values) / len(adaptive_values), 4),
                  "cap_share": compact(sum(v >= panel.p["adaptive_cap"] - 1e-12 for v in adaptive_values) / len(adaptive_values), 4),
                  "median": compact(statistics.median(adaptive_values), 4),
                  "quartiles": [compact(q, 4) for q in statistics.quantiles(adaptive_values, n=4)]}

    overlaps = {}
    for i, a in enumerate(LISTS):
        for b in LISTS[i + 1:]:
            overlaps[f"{a}|{b}"] = compact(statistics.fmean(len(set(judge.members(a, t, 100)) & set(judge.members(b, t, 100))) for t in judge.days), 2)

    event_files, event_summaries = {}, {}
    for spec in MAIN_SPECS:
        events, summary = event_table(panel, judge, spec, extra, context)
        event_summaries[spec] = summary
        event_files[spec] = [[e["code"], panel.days[e["first"]], panel.days[e["last"]], compact(e["depth"], 4), compact(e["theta"], 4),
                              panel.days[e["onset"]] if e["onset"] is not None and e["onset"] < panel.n else None,
                              int(e["censored"]) + 2 * int(e["truncated"]), [DRIVERS.index(d) for d in e["drivers"]],
                              len(e["admissible"]), len(e["eligible"]), [LISTS.index(n) for n in e["detected_by"]]] for e in events]

    touched = {name: sum(1 for t in judge.days for code in judge.members(name, t, 100)
                         if any((code, u) in exrights for u in range(t, min(panel.n, t + panel.p["horizon"] + 1)))) for name in LISTS}
    warnings = []
    for t in judge.days:
        entry = {"date": panel.days[t], "pool": len(judge.pool[t]), "not_weak": len(judge.strong[t]), "lists": {}}
        for name in LISTS:
            rows = []
            for code in judge.members(name, t, 100):
                a, u = judge.outcomes["adaptive"][(t, code)], judge.outcomes["uniform"][(t, code)]
                rows.append([code, wp.CLASSES.index(a["class"]), wp.CLASSES.index(u["class"]),
                             panel.days[a["first"]] if "first" in a else None, panel.days[a["onset"]] if "onset" in a else None,
                             compact(panel.adaptive(code, t), 4)])
            entry["lists"][name] = rows
        warnings.append(entry)
    listed = sorted({row[0] for entry in warnings for rows in entry["lists"].values() for row in rows} | {row[0] for rows in event_files.values() for row in rows})
    names = {code: extra["last_name"].get(code, "") for code in listed}
    industries = {code: panel.industry[code][0] for code in listed if code in panel.industry}

    results = {
        "schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "lists_sha256": digest,
        "params": panel.p, "days": panel.days, "warning_days": [panel.days[t] for t in judge.days], "list_names": list(LISTS),
        "classes": list(wp.CLASSES), "drivers": list(DRIVERS), "panel_counts": extra["counts"], "sources": lists["sources"],
        "pool": {"mean_size": compact(statistics.fmean(len(judge.pool[t]) for t in judge.days), 1),
                 "mean_not_weak": compact(statistics.fmean(len(judge.strong[t]) for t in judge.days), 1)},
        "ties_at_100": {str(item["date"]): item["ties_at_100"] for item in lists["daily"]},
        "adaptive_threshold": thresholds, "specs": specs, "overlap_at_100": overlaps, "events": event_summaries,
        "warnings_touching_ex_rights": touched, "samples": samples(panel, judge, extra, inputs),
        "market_median": {str(panel.days[t]): compact(context["market_median"][t]) for t in range(panel.n)},
    }
    write(OUT / "results.json", results)
    write(OUT / "warnings.json", {"schema": 1, "lists_sha256": digest, "list_names": list(LISTS), "classes": list(wp.CLASSES),
                                  "row": ["code", "class_adaptive", "class_uniform", "first_crossing", "start_of_decline", "adaptive_threshold"],
                                  "names": names, "industries": industries, "days": warnings})
    write(OUT / "events.json", {"schema": 1, "lists_sha256": digest, "drivers": list(DRIVERS), "list_names": list(LISTS),
                                "row": ["code", "first_crossing", "last_crossing", "depth", "threshold", "start_of_decline", "flags", "drivers",
                                        "admissible_days", "eligible_days", "detected_by"],
                                "flags": {"1": "may continue a decline from before the sample", "2": "look-back for the start leaves the sample"},
                                "names": names, "events": event_files})
    for spec in MAIN_SPECS:
        line = ", ".join(f"{name} {specs[spec]['lists'][name]['total']['early']}/{specs[spec]['lists'][name]['total']['judged']}" for name in LISTS)
        print(spec, "early/judged:", line, "| events", event_summaries[spec]["events"], "eligible", event_summaries[spec]["eligible"])
    return results


def write(path, value):
    def check(node):
        if isinstance(node, float) and not math.isfinite(node):
            raise ValueError(f"non-finite number in {path.name}")
        if isinstance(node, dict):
            for child in node.values():
                check(child)
        elif isinstance(node, (list, tuple)):
            for child in node:
                check(child)
    check(value)
    path.write_bytes(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    print(f"{path.name}: {path.stat().st_size} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--daily", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--moneyflow", type=Path, required=True)
    parser.add_argument("--industry-map", type=Path, required=True)
    parser.add_argument("--stage", choices=("lists", "outcomes", "all"), default="all")
    args = parser.parse_args()
    inputs = ba.load_inputs(args.daily, args.evidence, None, None, args.industry_map, None)
    flow = load_flow(args.moneyflow)
    inputs["moneyflow"] = flow
    panel, extra = assemble(inputs, flow)
    sources = {"daily_sha256": ba.sha(args.daily), "industry_map_sha256": ba.sha(args.industry_map),
               "industry_map_as_of": (inputs["industry_meta"] or {}).get("as_of"), "moneyflow_days": len({day for _, day in flow}),
               "announcements": inputs["evidence"]["counts"]["announcements"]}
    print("panel:", extra["counts"])
    digest = None
    if args.stage in ("lists", "all"):
        digest = stage_lists(panel, extra, sources)
    if args.stage in ("outcomes", "all"):
        stage_outcomes(panel, extra, inputs, digest)


if __name__ == "__main__":
    main()
