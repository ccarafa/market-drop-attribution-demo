"""Build the attribution study: daily events, evidence matching and calibrated
cause probabilities from local daily aggregates and provider evidence metadata.

Inputs (all private, never published):
  --daily     local daily aggregate Parquet (same source as build_real_study)
  --evidence  directory with announcements/YYYYMMDD.jsonl and news/YYYYMMDD.jsonl
  --intraday  optional stock-day order-flow summary Parquet from the snapshot job

Outputs under data/attribution/: index.json (metadata, calibration tables,
stock dictionary) and events/YYYYMMDD.json shards holding each event's causes
and the titles, times and links of the evidence behind them. Full texts, raw
provider records and credentials never enter the output.

Method in one paragraph: a stock-day return r is split into the same-date
sample median m (market), the same-industry median minus m (industry), the
part of the fine-industry peer median not already covered (fine industry) and
the remainder (stock-specific). Evidence features are booleans per stock-day
(company announcement families by publication window, company/industry news,
peer announcements, same-day moves of fine-industry peers and of companies
linked by earlier joint press coverage, trading-flow anomalies). For each
direction and threshold the sample gives P(feature | event) and
P(feature | no event); the heuristic weight 1 - 1/LR is given to the features
present for an event, and the stock-specific share is distributed in
proportion. Features built from other stocks' same-day returns are credited
with the smaller of the pooled and the date-stratified ratio, so a market-wide
day cannot pass as a peer effect. Trading-flow evidence is always a candidate,
so an event without public information still receives a stated reason. All
numbers are in-sample associations, not causal proof.

Optional --industry-map: stock -> [level 1, level 2, level 3] names from the
public Shenwan 2021 classification (tools/build_industry_map.py). Without it
the first-level label from announcement metadata is used and the fine-industry
layer is empty.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import date as date_type, datetime, timedelta, timezone
import hashlib
import json
import math
import random
import re
import statistics
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_real_study as study  # noqa: E402
from attribution_taxonomy import FAMILIES, INDUSTRY_KEYWORDS, classify_announcement, classify_news  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BEIJING = timezone(timedelta(hours=8))
THRESHOLDS = (0.02, 0.03, 0.05)
TOLERANCE = 1e-12
MIN_INDUSTRY_PEERS = 8
MIN_FINE_PEERS = 5        # a fine-industry group needs this many other sample stocks; its daily median the same number of screened returns
PEER_MOVE = 0.05          # a peer or linked company counts as a mover beyond this strict same-day move
PEER_CLUSTER_SHARE = 0.20 # share of fine-industry peers moving beyond PEER_MOVE that counts as a cluster (at least two peers)
LINK_MAX_TICKERS = 5      # an article links companies only when it tags two to this many A-share codes
MAX_PEER_ITEMS = 6
MAX_RELATED_ITEMS = 4
MAX_OPPOSITE_ITEMS = 3
MAX_CHAIN_ITEMS = 6
MAX_CHAIN_INDUSTRIES = 4
CHAIN_INDUSTRY_MIN_LINKS = 5   # two second-level industries are linked when at least this many disclosed firm pairs connect them
CHAIN_INDUSTRY_MIN_FIRMS = 3   # ... and at least this many different firms stand on each side, so one hub cannot make a link
CHAIN_BINS = ((1, "1"), (3, "2-3"), (9, "4-9"))   # partner-count bins; more than nine partners is "10+"
KEYWORD_MAX_SHARE = 0.01       # a fine-industry name found in more than this share of all titles is too generic to be a keyword
CROSS_SECTIONAL = ("peer_cluster", "peer_shock", "related_shock")  # built from other stocks' same-day returns
# A cluster describes group co-movement and must hold within a trading day. A feature that points at one
# specific company's move must also hold within the same day and first-level industry, or it only restates the industry's day.
LINK_SPECIFIC = ("peer_shock", "related_shock")
# Features every stock of a first-level industry shares on a day. Like the cluster they must hold within a
# trading day, otherwise a day on which the whole market moves would be credited to that day's industry headlines.
DAY_SHARED = ("news_industry", "news_industry_regulator", "peer_announcements")
STRATIFIED = CROSS_SECTIONAL + DAY_SHARED
# Which stratified ratios are reported for a feature kind, and which of them decide the credit
# (the credited ratio is the smallest of the pooled ratio and the ratios named in CREDIT_STRATA).
REPORT_STRATA = {
    "peer_cluster": ("date", "date_industry"), "news_industry": ("date",), "news_industry_regulator": ("date",),
    "peer_announcements": ("date",), "peer_shock": ("date", "date_industry"),
    "related_shock": ("date", "date_industry", "colinked_date_industry"),
}
CREDIT_STRATA = {
    "peer_cluster": ("date",), "news_industry": ("date",), "news_industry_regulator": ("date",),
    "peer_announcements": ("date",), "peer_shock": ("date", "date_industry"),
    # Departure made on 2026-12-02 after the first version-3 run (kept beside the original rule in every report): a company
    # linked by joint press coverage is judged like a disclosed partner, among stocks that have such a link. Under the earlier
    # rule ("date", "date_industry") the ratio at the 5% level was 1.68 for falls and 1.79 for rises; among linked stocks it is lower.
    "related_shock": ("date", "date_industry", "colinked_date_industry"),
}
RELATED_SHOCK_EARLIER_BASIS = ("date", "date_industry")
# New kinds are judged on one joint stratification each (plus the date), not on the smallest of several separate ones.
_CHAIN_LEAD = ("date", "date_industry", "date_prev", "chain_joint", "chain_joint_prev")
for _kind, _report, _credit_by in (
        ("chain_shock", ("date", "date_industry", "linked_date_industry", "chain_joint"), ("date", "chain_joint")),
        ("chain_industry", ("date", "date_industry"), ("date", "date_industry")),
        ("news_fine", ("date", "date_industry"), ("date",)),
        ("lead_chain_prev", _CHAIN_LEAD, ("date", "chain_joint_prev")),
        ("lead_chain_filing", _CHAIN_LEAD, ("date", "chain_joint_prev")),
        ("lead_peer_cluster_prev", ("date", "date_prev", "date_industry_prev"), ("date", "date_prev")),
        ("lead_chain_industry_prev", ("date", "date_industry", "date_prev", "date_industry_prev"), ("date", "date_industry_prev")),
        ("lead_own_prev", ("date",), ("date",))):
    REPORT_STRATA[_kind], CREDIT_STRATA[_kind] = _report, _credit_by
NEW_KINDS = ("chain_shock", "chain_industry", "news_fine", "lead_chain_prev", "lead_chain_filing",
             "lead_peer_cluster_prev", "lead_chain_industry_prev", "lead_own_prev")   # stricter admission than the earlier kinds
PLACEBO_KINDS = {"chain_shock": "chain_joint", "lead_chain_prev": "chain_joint_prev", "lead_chain_filing": "chain_joint_prev"}
PLACEBO_DRAWS = 1000
PLACEBO_SEED = 20261203
# Evidence that restates one fact is weighted once per family: the largest weight counts and is split among the members.
EVIDENCE_FAMILIES = {
    "linked_moves": ("peer_cluster", "peer_shock", "related_shock", "chain_shock", "chain_industry",
                     "lead_chain_prev", "lead_chain_filing", "lead_peer_cluster_prev", "lead_chain_industry_prev"),
    "industry_news": ("news_industry", "news_industry_regulator", "news_fine", "peer_announcements"),
}
FAMILY_OF = {kind: family for family, kinds in EVIDENCE_FAMILIES.items() for kind in kinds}
FAMILY_LABELS = {"linked_moves": "其他股票的联动", "industry_news": "行业新闻"}
LEAD_KINDS = ("lead_chain_prev", "lead_chain_filing", "lead_peer_cluster_prev", "lead_chain_industry_prev", "lead_own_prev")
BENCHMARK_KINDS = ("lead_own_prev",)   # reported as a pre-open benchmark, never a candidate cause
DIRECTION_TAGGED = ("chain_shock", "chain_industry", "lead_chain_prev", "lead_peer_cluster_prev", "lead_chain_industry_prev", "lead_own_prev")
BOOTSTRAP_DRAWS = 500      # whole trading dates are resampled for the interval of the credited ratio
BOOTSTRAP_SEED = 20261202
BASIS_CODES = {"date": 1, "date+date_industry": 2, "date+chain_joint": 3, "date+date_prev": 4,
               "date+date_industry_prev": 5, "date+chain_joint_prev": 6, "date+date_industry+colinked_date_industry": 7}
BASIS_LABELS = {
    "1": "该似然比取自同一交易日内的比较，已扣除当日全市场的整体表现。",
    "2": "该似然比取自同一交易日、同一一级行业内的比较，已扣除行业当日整体表现。",
    "3": "该似然比取自同一交易日、同一一级行业、披露伙伴数相近的股票之间的比较，只在有披露上下游伙伴的股票内计算。",
    "4": "该似然比取自同一交易日内、本股前一交易日涨跌状态相同的股票之间的比较。",
    "5": "该似然比取自同一交易日、同一一级行业内，并按本股前一交易日涨跌状态分层的比较。",
    "6": "该似然比取自同一交易日、同一一级行业、披露伙伴数相近、本股前一交易日涨跌状态相同的股票之间的比较。",
    "7": "该似然比取自同一交易日、同一一级行业内的比较，并且只在有文章共同提及关系的股票之间计算。",
}
PEER_SHARE = 0.10  # peer filings count only when at least this share of the industry files
SMOOTHING = 0.5
MIN_SUPPORT = 30   # feature observations below this shrink the weight linearly
MIN_LR = 1.5       # weaker associations are listed as evidence but not credited as causes
ADMIT_LOWER = 1.2  # kinds added in version 3: lower end of the date-resampling interval, and the smallest leave-one-date-out ratio
ADMIT_DATES = 8    # ... and at least this many dates with an exposed event
PREV_MID = 0.02    # the stock's own previous-day return is binned at this move and at PEER_MOVE
FLOW_FLOOR = 0.02
CALENDAR_BEFORE = [20260622, 20260623, 20260624, 20260625, 20260626, 20260629, 20260630]
CALENDAR_AFTER = [20260803]
WINDOW_LABELS = {
    "pre_open": "前一交易日收盘后至当日开盘前",
    "intraday": "当日交易时段",
    "post_close": "当日收盘后（事后披露）",
    "prior": "此前 2 至 5 个交易日",
}
FLOW_LABELS = {
    "volume_ratio_ge2": "成交量达到前 5 日中位数 2 倍以上",
    "volume_ratio_ge4": "成交量达到前 5 日中位数 4 倍以上",
    "spread_ratio_ge1_5": "平均价差达到前 5 日中位数 1.5 倍以上",
    "imbalance_up": "盘口绝对不平衡较前 5 日中位数上升 0.1 以上",
    "gap_open_up": "开盘向上跳空超过 2%",
    "gap_open_down": "开盘向下跳空超过 2%",
    "net_sell_pressure": "主动卖出量占比领先 15 个百分点以上（快照 tick 规则）",
    "net_buy_pressure": "主动买入量占比领先 15 个百分点以上（快照 tick 规则）",
    "big_prints": "单笔 20 万元以上成交占成交额四成以上",
    "limit_down_touched": "触及跌停价",
    "limit_up_touched": "触及涨停价",
    "main_outflow_heavy": "主力（大单与超大单）净流出达到当日成交额一成以上",
    "main_inflow_heavy": "主力（大单与超大单）净流入达到当日成交额一成以上",
    "xl_outflow_heavy": "超大单净流出达到当日成交额半成以上",
    "xl_inflow_heavy": "超大单净流入达到当日成交额半成以上",
    "retail_absorbing": "散户（小单与中单）净流入同时主力净流出，接盘特征",
}
MONEYFLOW_FIELDS = ("turnoverValue", "turnoverVol", "dealAmount", "netFlow", "inflow", "outflow", "mainFlow", "smainFlow",
                    "netFlowS", "netFlowM", "netFlowL", "netFlowXL", "mainInflow", "mainOutflow")


def load_moneyflow(directory):
    """(symbol, date) -> provider daily money-flow record (main/large/extra-large order splits)."""
    out = {}
    if not directory:
        return out
    for path in sorted(Path(directory).glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not payload.get("complete"):
            continue
        for row in payload.get("rows", []):
            code = str(row.get("ticker") or "").zfill(6)
            day = str(row.get("tradeDate") or "").replace("-", "")
            if len(code) == 6 and code.isdigit() and day.isdigit():
                out[(code, int(day))] = {k: row.get(k) for k in MONEYFLOW_FIELDS}
    return out


def moneyflow_features(mf):
    feats = set()
    if not mf:
        return feats
    turnover = mf.get("turnoverValue")
    if not isinstance(turnover, (int, float)) or turnover <= 0:
        return feats
    main = mf.get("mainFlow") or 0.0
    xl = mf.get("netFlowXL") or 0.0
    small = mf.get("smainFlow") or 0.0
    if main / turnover <= -0.10:
        feats.add("main_outflow_heavy")
    if main / turnover >= 0.10:
        feats.add("main_inflow_heavy")
    if xl / turnover <= -0.05:
        feats.add("xl_outflow_heavy")
    if xl / turnover >= 0.05:
        feats.add("xl_inflow_heavy")
    if main < 0 and small > 0 and small / turnover >= 0.05:
        feats.add("retail_absorbing")
    return feats
INFORMATIVE = {k for k, v in FAMILIES.items() if v[2]}
NEWS_LABELS = {
    "news_company": "直接提及本股的财经文章",
    "news_industry_regulator": "涉及本行业的监管或政策报道",
    "news_industry": "本行业相关报道增多（2 篇以上）",
    "peer_announcements": "同行业公司集中披露同向重要公告（不少于行业样本的一成且至少 3 家）",
}
RELATION_LABELS = {
    "peer_cluster:down": "细分行业同行集中大跌（联动：当日至少两成同行跌幅超过 5%）",
    "peer_cluster:up": "细分行业同行集中大涨（联动：当日至少两成同行涨幅超过 5%）",
    "peer_shock:down": "同行个股当日跌幅超过 5%，且该同行自身有负面公告或被报道",
    "peer_shock:up": "同行个股当日涨幅超过 5%，且该同行自身有正面公告或被报道",
    "related_shock:down": "关联公司（此前被财经文章共同提及，不属同一细分行业）当日跌幅超过 5%",
    "related_shock:up": "关联公司（此前被财经文章共同提及，不属同一细分行业）当日涨幅超过 5%",
    "chain_shock:down": "披露过的上市客户或供应商当日跌幅超过 5%",
    "chain_shock:up": "披露过的上市客户或供应商当日涨幅超过 5%",
    "chain_industry:down": "有供应链往来的行业当日集中大跌（该二级行业至少两成股票跌幅超过 5%）",
    "chain_industry:up": "有供应链往来的行业当日集中大涨（该二级行业至少两成股票涨幅超过 5%）",
    "lead_chain_prev:down": "开盘前已知：披露过的上市客户或供应商前一交易日跌幅超过 5%",
    "lead_chain_prev:up": "开盘前已知：披露过的上市客户或供应商前一交易日涨幅超过 5%",
    "lead_chain_filing:neg": "开盘前已知：披露过的上市客户或供应商在前一交易日收盘后发布偏负面的重要公告",
    "lead_chain_filing:pos": "开盘前已知：披露过的上市客户或供应商在前一交易日收盘后发布偏正面的重要公告",
    "lead_peer_cluster_prev:down": "开盘前已知：细分行业同行前一交易日集中大跌",
    "lead_peer_cluster_prev:up": "开盘前已知：细分行业同行前一交易日集中大涨",
    "lead_chain_industry_prev:down": "开盘前已知：有供应链往来的行业前一交易日集中大跌",
    "lead_chain_industry_prev:up": "开盘前已知：有供应链往来的行业前一交易日集中大涨",
    "lead_own_prev:down": "开盘前已知：本股前一交易日跌幅超过 5%（基准，不计为原因）",
    "lead_own_prev:up": "开盘前已知：本股前一交易日涨幅超过 5%（基准，不计为原因）",
}


def load_supply_chain(path):
    """code -> {partner: {"role", "first", "last", "rp"}} from the private link file, plus its provenance.

    role says what the partner is to the stock: its customer, its supplier, or both.
    """
    if not path:
        return {}, None
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    partners = defaultdict(dict)
    for link in payload.get("links", []):
        supplier, customer = str(link["s"]).zfill(6), str(link["c"]).zfill(6)
        if supplier == customer:
            continue
        for me, other, role in ((supplier, customer, "customer"), (customer, supplier, "supplier")):
            entry = partners[me].get(other)
            if entry is None:
                partners[me][other] = {"role": role, "first": int(link["first"]), "last": int(link["last"]), "rp": bool(link.get("rp"))}
            else:
                entry.update({"role": entry["role"] if entry["role"] == role else "both", "first": min(entry["first"], int(link["first"])),
                              "last": max(entry["last"], int(link["last"])), "rp": entry["rp"] or bool(link.get("rp"))})
    meta = {"source": payload.get("source"), "license": payload.get("license"), "directed_pairs": len(payload.get("links", [])),
            "first_disclosure": (payload.get("counts") or {}).get("first_disclosure"),
            "last_disclosure": (payload.get("counts") or {}).get("last_disclosure")}
    return dict(partners), meta


def load_industry_map(path):
    """code -> (level 1, level 2, level 3) industry names, plus the file's provenance."""
    if not path:
        return {}, None
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    stocks = {}
    for code, levels in payload.get("stocks", {}).items():
        if len(levels) >= 3 and all(isinstance(x, str) and x for x in levels[:3]):
            stocks[str(code).zfill(6)] = tuple(levels[:3])
    return stocks, {"source": payload.get("source"), "as_of": payload.get("as_of"), "stocks": len(stocks)}


def ms_at(day, hour, minute):
    d = datetime.strptime(str(day), "%Y%m%d").replace(tzinfo=BEIJING)
    return int(d.replace(hour=hour, minute=minute).timestamp() * 1000)


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, BEIJING).isoformat(timespec="minutes")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_jsonl(directory):
    items = []
    for path in sorted(Path(directory).glob("*.jsonl")):
        with path.open(encoding="utf-8") as handle:
            items.extend(json.loads(line) for line in handle if line.strip())
    return items


class Calendar:
    def __init__(self, sample_dates):
        self.days = sorted(set(CALENDAR_BEFORE) | set(sample_dates) | set(CALENDAR_AFTER))
        self.index = {d: i for i, d in enumerate(self.days)}

    def shift(self, day, offset):
        i = self.index[day] + offset
        return self.days[i] if 0 <= i < len(self.days) else None

    def windows(self, day):
        prev, nxt, p5 = self.shift(day, -1), self.shift(day, 1), self.shift(day, -5)
        if prev is None or nxt is None or p5 is None:
            return None
        return {
            "pre_open": (ms_at(prev, 15, 0), ms_at(day, 9, 30)),
            "intraday": (ms_at(day, 9, 30), ms_at(day, 15, 0)),
            "post_close": (ms_at(day, 15, 0), ms_at(nxt, 9, 30)),
            "prior": (ms_at(p5, 15, 0), ms_at(prev, 15, 0)),
        }


class Index:
    """Timestamp-sorted evidence per key with half-open window slicing."""

    def __init__(self):
        self.store = defaultdict(list)
        self.sorted = False

    def add(self, key, ts, item):
        self.store[key].append((ts, item))

    def finish(self):
        for key in self.store:
            self.store[key].sort(key=lambda pair: pair[0])
        self.times = {key: [t for t, _ in pairs] for key, pairs in self.store.items()}
        self.sorted = True

    def between(self, key, start, end):
        if key not in self.store:
            return []
        times = self.times[key]
        lo, hi = bisect_right(times, start), bisect_right(times, end)
        return [item for _, item in self.store[key][lo:hi]]


def fine_keywords(industry_map, titles):
    """keyword -> third-level industry names, for names that work as a headline keyword.

    The name loses a trailing class mark; names that start with 其他 or 综合 or are shorter than two characters
    are skipped, and so is a keyword found in more than KEYWORD_MAX_SHARE of all titles (too generic) or in none.
    """
    words = defaultdict(list)
    for name in sorted({levels[2] for levels in industry_map.values()}):
        word = re.sub(r"[ⅡⅢ]+$", "", name).strip()
        if len(word) >= 2 and not word.startswith(("其他", "综合")):
            words[word].append(name)
    counts = Counter(word for title in titles for word in words if word in title)
    limit = KEYWORD_MAX_SHARE * len(titles)
    return {word: names for word, names in sorted(words.items()) if 0 < counts[word] <= limit}


def build_evidence(evidence_dir, industry_map=None):
    announcements = load_jsonl(Path(evidence_dir) / "announcements")
    news = load_jsonl(Path(evidence_dir) / "news")
    names, industries = defaultdict(Counter), defaultdict(Counter)
    industry_map = industry_map or {}
    anno_index = Index()
    for item in announcements:
        code = str(item.get("stockId") or "").zfill(6)
        if not code.isdigit() or len(code) != 6 or not item.get("scannedTimestamp"):
            continue
        family, direction, informational = classify_announcement(item.get("zsAutoCategory"), item.get("autoCategory"), item.get("title"))
        record = {"id": item.get("id"), "ts": int(item["scannedTimestamp"]), "title": str(item.get("title") or "")[:90],
                  "family": family, "direction": direction, "informational": informational,
                  "category": item.get("zsAutoCategory") or item.get("autoCategory"), "important": int(item.get("isImportant") or 0)}
        anno_index.add(code, record["ts"], record)
        if item.get("stockName"):
            names[code][item["stockName"]] += 1
        if item.get("industry"):
            industries[code][item["industry"]] += 1
    anno_index.finish()
    stock_industry = {code: counter.most_common(1)[0][0] for code, counter in industries.items()}
    # The public classification, when supplied, is the industry source; announcement metadata only fills gaps.
    stock_industry.update({code: levels[0] for code, levels in industry_map.items()})
    stock_name = {code: counter.most_common(1)[0][0] for code, counter in names.items()}
    news_company, news_industry, news_macro, news_fine = Index(), Index(), Index(), Index()
    keywords = fine_keywords(industry_map, [str(item.get("title") or "") for item in news])
    links = defaultdict(dict)  # code -> other code -> earliest article tagging both
    for item in news:
        if not item.get("publishTime"):
            continue
        tags = classify_news(item.get("title"), item.get("tickers"), stock_industry)
        record = {"id": item.get("newsId"), "ts": int(item["publishTime"]), "title": str(item.get("title") or "")[:90],
                  "source": item.get("source"), "url": item.get("url"), "regulator": tags["regulator"],
                  "macro": tags["macro"], "direction": tags["direction"], "industries": tags["industries"]}
        if 2 <= len(tags["tickers"]) <= LINK_MAX_TICKERS:
            for a in tags["tickers"]:
                for b in tags["tickers"]:
                    if a != b and (b not in links[a] or record["ts"] < links[a][b]["ts"]):
                        links[a][b] = record
        for code in tags["tickers"]:
            news_company.add(code, record["ts"], record)
        for industry in tags["industries"]:
            news_industry.add(industry, record["ts"], record)
        full_title = str(item.get("title") or "")
        for word, fine_names in keywords.items():
            if word in full_title:
                for fine_name in fine_names:
                    news_fine.add(fine_name, record["ts"], record)
        if tags["macro"] or tags["market_wide"] or (tags["regulator"] and not tags["industries"]):
            news_macro.add("all", record["ts"], record)
    for index in (news_company, news_industry, news_macro, news_fine):
        index.finish()
    return {"anno": anno_index, "news_company": news_company, "news_industry": news_industry, "news_macro": news_macro,
            "news_fine": news_fine, "fine_keywords": keywords,
            "stock_industry": stock_industry, "stock_name": stock_name, "links": dict(links),
            "counts": {"announcements": len(announcements), "news": len(news), "stocks_with_industry": len(stock_industry),
                       "linked_pairs": sum(len(v) for v in links.values()) // 2, "linked_stocks": len(links)}}


def fine_groups(symbols, industry_map):
    """code -> (level, names...) of the narrowest classification group with enough other sample stocks."""
    third, second = defaultdict(set), defaultdict(set)
    for code in symbols:
        levels = industry_map.get(code)
        if levels:
            third[levels].add(code)
            second[levels[:2]].add(code)
    group_of = {}
    for code in symbols:
        levels = industry_map.get(code)
        if not levels:
            continue
        if len(third[levels]) - 1 >= MIN_FINE_PEERS:
            group_of[code] = ("L3",) + levels
        elif len(second[levels[:2]]) - 1 >= MIN_FINE_PEERS:
            group_of[code] = ("L2",) + levels[:2]
    return group_of


class Relations:
    """Same-day moves of fine-industry peers and of companies linked by earlier joint press coverage.

    A mover is a screened stock whose strict same-day move exceeds PEER_MOVE. Its own
    evidence is a same-direction informational announcement published in the pre-open
    or prior window, or an article naming it in the pre-open or intraday window.
    """

    def __init__(self, rows, group_of, evidence, calendar, chain=None, industry_map=None):
        self.group_of, self.evidence, self.calendar = group_of, evidence, calendar
        self.links = evidence.get("links", {})
        self.group_day = defaultdict(lambda: {"n": 0, -1: [], 1: []})
        self.movers = {}
        self.screened = set()
        self._windows = {}
        symbols = {row["symbol"] for row in rows}
        days = sorted({row["date"] for row in rows})
        self.prev_day = {day: (days[i - 1] if i else None) for i, day in enumerate(days)}
        # Second-level industry of each stock, its daily mover counts, and the disclosed partners that are in the sample.
        self.l2_of = {code: tuple(levels[:2]) for code, levels in (industry_map or {}).items() if code in symbols}
        self.levels = {code: tuple(levels[:3]) for code, levels in (industry_map or {}).items() if code in symbols}
        self.l2_day = defaultdict(lambda: {"n": 0, -1: 0, 1: 0})
        # Disclosed partners that are in the sample. A link labelled as a related party (subsidiary, associate, joint
        # venture) co-moves for ownership reasons: it never enters a feature or an industry link and is kept for a diagnostic only.
        in_sample = {code: {other: info for other, info in partners.items() if other in symbols}
                     for code, partners in (chain or {}).items() if code in symbols}
        self.chain_affiliated = {code: {o: i for o, i in partners.items() if i["rp"]} for code, partners in in_sample.items()}
        self.chain_affiliated = {code: partners for code, partners in self.chain_affiliated.items() if partners}
        self.chain = {code: {o: i for o, i in partners.items() if not i["rp"]} for code, partners in in_sample.items()}
        self.chain = {code: partners for code, partners in self.chain.items() if partners}
        self.returns = {}
        # A stock that falls back to its second-level industry has that whole industry as peers,
        # including the stocks that keep a third-level group of their own.
        fallback = {group for group in group_of.values() if group[0] == "L2"}
        for row in rows:
            r = row["return"]
            if not row["screened"] or r is None:
                continue
            code, day = row["symbol"], row["date"]
            self.screened.add((code, day))
            self.returns[(code, day)] = r
            group = group_of.get(code)
            l2 = self.l2_of.get(code)
            groups = [group] if group and group[0] == "L3" else []
            if l2 and ("L2",) + l2 in fallback:
                groups.append(("L2",) + l2)
            elif group and group[0] == "L2" and not l2:
                groups.append(group)
            for member_of in groups:
                self.group_day[(member_of, day)]["n"] += 1
            if l2:
                self.l2_day[(l2, day)]["n"] += 1
            if abs(r) > PEER_MOVE + TOLERANCE:
                sign = -1 if r < 0 else 1
                self.movers[(code, day)] = {"r": r, "sign": sign, **self._own_evidence(code, day, sign)}
                for member_of in groups:
                    self.group_day[(member_of, day)][sign].append(code)
                if l2:
                    self.l2_day[(l2, day)][sign] += 1
        for stats in self.group_day.values():
            for sign in (-1, 1):
                stats[sign].sort(key=lambda code: code)
        # Industry-level links: unordered pairs of different second-level industries joined by enough disclosed firm pairs.
        pair_count, sides = Counter(), defaultdict(lambda: (set(), set()))
        for code, partners in self.chain.items():
            for other in partners:
                a, b = self.l2_of.get(code), self.l2_of.get(other)
                if a and b and a != b and code < other:     # each unordered firm pair once
                    key = (a, b) if a < b else (b, a)
                    pair_count[key] += 1
                    sides[key][0].add(code if a < b else other)
                    sides[key][1].add(other if a < b else code)
        self.linked_l2 = defaultdict(dict)
        for (a, b), count in pair_count.items():
            if count >= CHAIN_INDUSTRY_MIN_LINKS and min(len(sides[(a, b)][0]), len(sides[(a, b)][1])) >= CHAIN_INDUSTRY_MIN_FIRMS:
                self.linked_l2[a][b] = count
                self.linked_l2[b][a] = count

    def chain_bin(self, code):
        """Partner-count bin of a stock, or None when it has no disclosed partner in the sample."""
        degree = len(self.chain.get(code, {}))
        if not degree:
            return None
        return next((label for limit, label in CHAIN_BINS if degree <= limit), "10+")

    def prev_state(self, code, day):
        """The stock's own previous sample day: down5 / up5 (beyond PEER_MOVE), down2 / up2 (beyond PREV_MID), flat,
        missing (no screened return that day), or na (the sample has no previous day)."""
        prev = self.prev_day.get(day)
        if prev is None:
            return "na"
        value = self.returns.get((code, prev))
        if value is None:
            return "missing"
        if abs(value) > PEER_MOVE + TOLERANCE:
            return "down5" if value < 0 else "up5"
        if abs(value) > PREV_MID + TOLERANCE:
            return "down2" if value < 0 else "up2"
        return "flat"

    def _chain_movers(self, code, day, chain=None):
        """{sign: [(partner, role)]} for partners that are movers on `day`; the link must be disclosed before that day.

        chain replaces the disclosed mapping, which lets a rewired (placebo) mapping reuse this method.
        """
        out = {-1: [], 1: []}
        for other, info in sorted((self.chain if chain is None else chain).get(code, {}).items()):
            mover = self.movers.get((other, day))
            if mover and info["first"] < day:
                out[mover["sign"]].append((other, info["role"]))
        return out

    def _chain_filings(self, code, day, windows, chain=None):
        """{sign: [(partner, role, record)]} for partners with a directional informational filing in the pre-open window of `day`.

        The window runs from the previous trading day's close to the open of `day`; the link must be disclosed before `day`.
        """
        out = {-1: [], 1: []}
        if not windows:
            return out
        start, end = windows["pre_open"]
        for other, info in sorted((self.chain if chain is None else chain).get(code, {}).items()):
            if info["first"] >= day:
                continue
            for record in self.evidence["anno"].between(other, start, end):
                if record["informational"] and record["direction"] in (-1, 1):
                    out[record["direction"]].append((other, info["role"], record))
        return out

    def _l2_cluster(self, l2, day, sign):
        stats = self.l2_day.get((l2, day))
        if not stats or stats["n"] < MIN_FINE_PEERS:
            return None
        count = stats[sign]
        return (stats["n"], count) if count >= 2 and count / stats["n"] >= PEER_CLUSTER_SHARE else None

    def _linked_clusters(self, code, day):
        """{sign: [(industry, stocks, movers, firm links)]} for linked second-level industries that cluster on `day`."""
        out = {-1: [], 1: []}
        own = self.l2_of.get(code)
        for other, links in sorted(self.linked_l2.get(own, {}).items()) if own else ():
            for sign in (-1, 1):
                cluster = self._l2_cluster(other, day, sign)
                if cluster:
                    out[sign].append((other, cluster[0], cluster[1], links))
        return out

    def _peers_on(self, code, day):
        """(peer count, {sign: movers excluding the stock itself}) for the stock's fine-industry group on `day`."""
        group = self.group_of.get(code)
        stats = self.group_day.get((group, day)) if group else None
        if not stats:
            return 0, {-1: [], 1: []}
        own = (code, day) in self.screened
        return stats["n"] - own, {sign: [c for c in stats[sign] if c != code] for sign in (-1, 1)}

    def _own_evidence(self, code, day, sign):
        if day not in self._windows:
            self._windows[day] = self.calendar.windows(day)
        windows = self._windows[day]
        annos, news = [], []
        if windows:
            for window in ("pre_open", "prior"):
                for record in self.evidence["anno"].between(code, *windows[window]):
                    if record["informational"] and record["direction"] == sign:
                        annos.append({"title": record["title"][:60], "time": iso(record["ts"]), "family": record["family"],
                                      "direction": record["direction"], "window": window})
            for window in ("pre_open", "intraday"):
                for record in self.evidence["news_company"].between(code, *windows[window]):
                    news.append({"id": str(record["id"]), "title": record["title"], "source": record["source"], "url": record["url"],
                                 "time": iso(record["ts"]), "window": window})
        return {"annos": annos[:2], "news": news[:2], "evidence": bool(annos or news)}

    def _peers(self, row):
        """(peer count, {sign: movers excluding the stock itself}) for the stock's fine-industry group."""
        group = self.group_of.get(row["symbol"])
        if not group:
            return 0, {-1: [], 1: []}
        stats = self.group_day.get((group, row["date"]))
        if not stats:
            return 0, {-1: [], 1: []}
        own = (row["symbol"], row["date"]) in self.screened
        return stats["n"] - own, {sign: [c for c in stats[sign] if c != row["symbol"]] for sign in (-1, 1)}

    def is_peer(self, code, other):
        """Whether `other` belongs to the fine-industry peer set of `code`: the same third-level industry, or the same
        second-level industry when `code` falls back to it (its peers then include stocks that keep a third-level group)."""
        group = self.group_of.get(code)
        if not group:
            return False
        mine, theirs = self.levels.get(code), self.levels.get(other)
        if mine and theirs:
            return mine == theirs if group[0] == "L3" else mine[:2] == theirs[:2]
        return self.group_of.get(other) == group

    def _related(self, row, windows):
        """Linked companies outside the stock's own fine-industry group that are movers today.

        Only links from articles published before the day's open count, so the link
        predates the move it is used to explain.
        """
        out = {-1: [], 1: []}
        if not windows:
            return out
        group, cutoff = self.group_of.get(row["symbol"]), windows["pre_open"][1]
        for other, record in sorted(self.links.get(row["symbol"], {}).items()):
            mover = self.movers.get((other, row["date"]))
            if not mover or record["ts"] > cutoff or self.is_peer(row["symbol"], other):
                continue
            out[mover["sign"]].append((other, record))
        return out

    def features(self, row, windows):
        feats = set()
        n, movers = self._peers(row)
        for sign, tag in ((-1, "down"), (1, "up")):
            count = len(movers[sign])
            if n >= MIN_FINE_PEERS and count >= 2 and count / n >= PEER_CLUSTER_SHARE:
                feats.add(f"peer_cluster:{tag}")
            if any(self.movers[(code, row["date"])]["evidence"] for code in movers[sign]):
                feats.add(f"peer_shock:{tag}")
        related = self._related(row, windows)
        for sign, tag in ((-1, "down"), (1, "up")):
            if related[sign]:
                feats.add(f"related_shock:{tag}")
        code, day = row["symbol"], row["date"]
        chain_today, industries_today = self._chain_movers(code, day), self._linked_clusters(code, day)
        for sign, tag in ((-1, "down"), (1, "up")):
            if chain_today[sign]:
                feats.add(f"chain_shock:{tag}")
            if industries_today[sign]:
                feats.add(f"chain_industry:{tag}")
        prev = self.prev_day.get(day)
        if prev is None:          # pre-open features need a previous sample day
            return feats
        chain_prev, industries_prev = self._chain_movers(code, prev), self._linked_clusters(code, prev)
        peers_prev, movers_prev = self._peers_on(code, prev)
        own_prev = self.movers.get((code, prev))
        filings = self._chain_filings(code, day, windows)
        for sign, tag in ((-1, "down"), (1, "up")):
            if chain_prev[sign]:
                feats.add(f"lead_chain_prev:{tag}")
            if industries_prev[sign]:
                feats.add(f"lead_chain_industry_prev:{tag}")
            count = len(movers_prev[sign])
            if peers_prev >= MIN_FINE_PEERS and count >= 2 and count / peers_prev >= PEER_CLUSTER_SHARE:
                feats.add(f"lead_peer_cluster_prev:{tag}")
            if own_prev and own_prev["sign"] == sign:
                feats.add(f"lead_own_prev:{tag}")
        for sign, tag in ((-1, "neg"), (1, "pos")):
            if filings[sign]:
                feats.add(f"lead_chain_filing:{tag}")
        return feats

    def items(self, row, windows, sign=None):
        """Evidence behind the relation features of one event: who moved, how far, and why.

        sign fixes the direction "same" refers to; by default it is the sign of the stock's own return.
        """
        if sign is None:
            sign = -1 if row["return"] < 0 else 1
        day = row["date"]
        n, movers = self._peers(row)

        def ranked(codes):
            return sorted(codes, key=lambda c: (not self.movers[(c, day)]["evidence"], -abs(self.movers[(c, day)]["r"]), c))
        same, opposite = ranked(movers[sign]), [c for c in ranked(movers[-sign]) if self.movers[(c, day)]["evidence"]]
        related = self._related(row, windows)
        related_same = sorted(related[sign], key=lambda pair: (-abs(self.movers[(pair[0], day)]["r"]), pair[0]))
        group = self.group_of.get(row["symbol"])
        code = row["symbol"]
        partners = {other: info for other, info in self.chain.get(code, {}).items() if info["first"] < day}
        chain = self._chain_movers(code, day)
        chain_same = sorted(chain[sign], key=lambda pair: (-abs(self.movers[(pair[0], day)]["r"]), pair[0]))
        prev = self.prev_day.get(day)
        chain_prev = self._chain_movers(code, prev)[sign] if prev is not None else []
        filings = self._chain_filings(code, day, windows)[sign] if prev is not None else []
        industries = sorted(self._linked_clusters(code, day)[sign], key=lambda item: (-item[2] / item[1], item[0]))
        own_l2 = self.l2_of.get(code)
        counts = lambda pairs: [sum(role in ("customer", "both") for _, role in pairs), sum(role in ("supplier", "both") for _, role in pairs)]
        return {"group": group, "n": n, "same": len(movers[sign]), "same_with_evidence": sum(self.movers[(c, day)]["evidence"] for c in movers[sign]),
                "opposite": len(movers[-sign]), "peers": same[:MAX_PEER_ITEMS], "peers_opposite": opposite[:MAX_OPPOSITE_ITEMS],
                "related": related_same[:MAX_RELATED_ITEMS],
                "chain": {"partners": counts([(other, info["role"]) for other, info in partners.items()]), "same": counts(chain_same),
                          "opposite": len(chain[-sign]), "previous_day": counts(chain_prev), "filings": counts(sorted({(o, r) for o, r, _ in filings})),
                          "linked_industries": len(self.linked_l2.get(own_l2, {})) if own_l2 else 0,
                          "industries": [{"name": "／".join(name), "stocks": stocks, "moved": moved, "links": links}
                                         for name, stocks, moved, links in industries[:MAX_CHAIN_INDUSTRIES]],
                          "movers": [{"code": other, "role": role, "year": partners[other]["last"] // 10000}
                                     for other, role in chain_same[:MAX_CHAIN_ITEMS]],
                          "filers": [{"code": other, "role": role, "year": partners[other]["last"] // 10000, "title": record["title"][:60], "time": iso(record["ts"]), "family": record["family"]}
                                     for other, role, record in filings[:MAX_CHAIN_ITEMS]]}}


def industry_medians(by_date, stock_industry, minimum=MIN_INDUSTRY_PEERS):
    """Leave-one-out same-group median of screened returns per stock-day."""
    out = {}
    for day, members in by_date.items():
        groups = defaultdict(list)
        for row in members:
            industry = stock_industry.get(row["symbol"])
            if row["screened"] and industry:
                groups[industry].append(row)
        for industry, rows in groups.items():
            rows.sort(key=lambda r: (r["return"], r["_key"]))
            values = [r["return"] for r in rows]
            n = len(values)
            for i, row in enumerate(rows):
                m = n - 1
                if m < minimum:
                    continue
                def without(index):
                    return values[index + (index >= i)]
                middle = m // 2
                center = without(middle) if m % 2 else (without(middle - 1) + without(middle)) / 2
                out[row["_key"]] = (center, m)
        for row in members:
            industry = stock_industry.get(row["symbol"])
            if industry and row["_key"] not in out:
                peers = [r for r in groups.get(industry, []) if r["_key"] != row["_key"]]
                if len(peers) >= minimum:
                    values = sorted(r["return"] for r in peers)
                    middle = len(values) // 2
                    center = values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2
                    out[row["_key"]] = (center, len(peers))
    return out


def flow_features(row, intraday):
    feats = set()
    vr = row.get("volume_ratio")
    if vr is not None and vr >= 2:
        feats.add("volume_ratio_ge2")
    if vr is not None and vr >= 4:
        feats.add("volume_ratio_ge4")
    sr = row.get("spread_ratio")
    if sr is not None and sr >= 1.5:
        feats.add("spread_ratio_ge1_5")
    ic = row.get("imbalance_change")
    if ic is not None and ic >= 0.1:
        feats.add("imbalance_up")
    if intraday:
        gap = intraday.get("gap_return")
        if gap is not None and gap >= 0.02:
            feats.add("gap_open_up")
        if gap is not None and gap <= -0.02:
            feats.add("gap_open_down")
        nb = intraday.get("net_buy_share")
        if nb is not None and nb <= -0.15:
            feats.add("net_sell_pressure")
        if nb is not None and nb >= 0.15:
            feats.add("net_buy_pressure")
        bp = intraday.get("big_print_share")
        if bp is not None and bp >= 0.4:
            feats.add("big_prints")
        if (intraday.get("at_low_limit_snaps") or 0) > 0:
            feats.add("limit_down_touched")
        if (intraday.get("at_high_limit_snaps") or 0) > 0:
            feats.add("limit_up_touched")
    return feats


def direction_tag(direction):
    return "neg" if direction < 0 else ("pos" if direction > 0 else "neu")


def stock_day_features(row, windows, evidence, industry, peers_by_day, industry_size, fine=None):
    """Boolean feature set and the evidence items for one stock-day; fine is the stock's third-level industry name."""
    feats, items = set(), {"announcements": [], "news_company": [], "news_industry": [], "news_fine": []}
    code = row["symbol"]
    for window, (start, end) in windows.items():
        for record in evidence["anno"].between(code, start, end):
            if record["informational"] or window in ("pre_open", "intraday"):
                items["announcements"].append({"id": record["id"], "title": record["title"][:70], "family": record["family"],
                                               "direction": record["direction"], "time": iso(record["ts"]), "window": window})
            if record["informational"] and window != "post_close":
                feats.add(f"anno:{record['family']}:{direction_tag(record['direction'])}:{window}")
            if window == "post_close":
                feats.add(f"explain:{record['family']}")
        if window == "post_close":
            continue
        for record in evidence["news_company"].between(code, start, end):
            if len(items["news_company"]) < 8:
                items["news_company"].append({"id": record["id"], "title": record["title"], "source": record["source"],
                                              "url": record["url"], "time": iso(record["ts"]), "window": window, "direction": record["direction"]})
            feats.add(f"news_company:{window}")
        if industry and window in ("pre_open", "intraday"):
            hits = evidence["news_industry"].between(industry, start, end)
            regulator = [h for h in hits if h["regulator"]]
            for tag, sign in (("neg", -1), ("pos", 1)):
                if any(h["direction"] == sign for h in regulator):
                    feats.add(f"news_industry_regulator:{tag}:{window}")
            if regulator:
                feats.add(f"news_industry_regulator:neu:{window}")
            if len(hits) >= 2:
                feats.add(f"news_industry:{window}")
            for record in (regulator or hits)[:4]:
                items["news_industry"].append({"id": record["id"], "title": record["title"], "source": record["source"],
                                               "url": record["url"], "time": iso(record["ts"]), "window": window,
                                               "regulator": record["regulator"]})
    fine_index = evidence.get("news_fine")
    if fine and fine_index is not None:
        for window in ("pre_open", "intraday"):
            hits = fine_index.between(fine, *windows[window])
            if not hits:
                continue
            feats.add(f"news_fine:neu:{window}")     # neu = a headline of any tone
            for tag, sign in (("neg", -1), ("pos", 1)):
                if any(h["direction"] == sign for h in hits):
                    feats.add(f"news_fine:{tag}:{window}")
            for record in hits[:4]:
                items["news_fine"].append({"id": record["id"], "title": record["title"], "source": record["source"], "url": record["url"],
                                           "time": iso(record["ts"]), "window": window, "direction": record["direction"]})
    items["news_fine"] = items["news_fine"][:4]
    if industry:
        needed = max(3, math.ceil(PEER_SHARE * industry_size.get(industry, 0)))
        for window in ("pre_open", "prior"):
            counts = peers_by_day.get((industry, row["date"], window), {})
            for tag in ("neg", "pos"):
                if len(counts.get(tag, set()) - {code}) >= needed:
                    feats.add(f"peer_announcements:{tag}:{window}")
    items["announcements"] = sorted(items["announcements"], key=lambda a: (a["family"] not in INFORMATIVE, a["time"]))[:8]
    items["news_industry"] = items["news_industry"][:4]
    return feats, items


def peer_counts(rows, calendar, evidence, stock_industry):
    """Per (industry, date, window): stocks with informational pos/neg announcements."""
    counts = defaultdict(lambda: defaultdict(set))
    cache = {}
    for row in rows:
        industry = stock_industry.get(row["symbol"])
        if not industry:
            continue
        windows = cache.setdefault(row["date"], calendar.windows(row["date"]))
        if not windows:
            continue
        for window in ("pre_open", "prior"):
            start, end = windows[window]
            for record in evidence["anno"].between(row["symbol"], start, end):
                if record["informational"] and record["direction"]:
                    counts[(industry, row["date"], window)][direction_tag(record["direction"])].add(row["symbol"])
    return counts


def feature_label(feature):
    kind, *parts = feature.split(":")
    if kind == "anno":
        family, tag, window = parts
        if family == "abnormal_trading":
            return f"此前已发布交易异常波动公告，波动延续（{WINDOW_LABELS[window]}）"
        return f"本公司公告：{FAMILIES[family][0]}（{WINDOW_LABELS[window]}）"
    if kind == "explain":
        return f"事后披露：{FAMILIES[parts[0]][0]}"
    if kind == "news_company":
        return f"{NEWS_LABELS['news_company']}（{WINDOW_LABELS[parts[0]]}）"
    if kind == "news_industry_regulator":
        tag, window = parts
        tone = {"neg": "，标题偏负面", "pos": "，标题偏正面", "neu": ""}[tag]
        return f"{NEWS_LABELS[kind]}{tone}（{WINDOW_LABELS[window]}）"
    if kind == "news_industry":
        return f"{NEWS_LABELS[kind]}（{WINDOW_LABELS[parts[0]]}）"
    if kind == "peer_announcements":
        return f"{NEWS_LABELS[kind]}（{WINDOW_LABELS[parts[1]]}）"
    if feature in RELATION_LABELS:
        return RELATION_LABELS[feature]
    if kind == "news_fine":
        tone = {"neg": "，标题偏负面", "pos": "，标题偏正面", "neu": ""}[parts[0]]
        return f"标题提及本股细分行业名称的报道{tone}（{WINDOW_LABELS[parts[1]]}）"
    return FLOW_LABELS.get(feature, feature)


def feature_consistent(feature, direction):
    """Whether a feature can explain a move in the given direction (-1 down, +1 up)."""
    kind, *parts = feature.split(":")
    if kind in ("anno", "peer_announcements", "news_industry_regulator"):
        tag = parts[1] if kind == "anno" else parts[0]
        return tag == "neu" or (tag == "neg") == (direction < 0)
    if kind in CROSS_SECTIONAL or kind in DIRECTION_TAGGED:
        # Same-direction moves of peers or linked companies only; an opposite move is listed as contrary evidence.
        return (parts[0] == "down") == (direction < 0)
    if kind == "lead_chain_filing":
        return (parts[0] == "neg") == (direction < 0)
    if kind == "news_fine":
        return parts[0] == "neu" or (parts[0] == "neg") == (direction < 0)
    if feature in ("net_sell_pressure", "limit_down_touched", "main_outflow_heavy", "xl_outflow_heavy", "retail_absorbing", "gap_open_down"):
        return direction < 0
    if feature in ("net_buy_pressure", "limit_up_touched", "main_inflow_heavy", "xl_inflow_heavy", "gap_open_up"):
        return direction > 0
    if kind == "explain":
        return False
    if kind in ("news_company", "news_industry") or feature in FLOW_LABELS:
        return True
    raise ValueError("Unregistered feature: " + feature)


def is_flow(feature):
    return feature in FLOW_LABELS


def stratified_ratio(strata, feature):
    """Stratified (Mantel-Haenszel) estimate of P(feature | event) / P(feature | no event).

    Each stratum contributes its own two-by-two table, so a feature that is merely
    common on days (or industry-days) when many stocks move gets no credit for the
    stratum itself. A stock is never its own peer, which biases the estimate
    slightly downward in small strata.
    """
    numerator = denominator = 0.0
    for n_event, n_other, with_event, with_other in strata.values():
        total = n_event + n_other
        if total:
            numerator += with_event[feature] * n_other / total
            denominator += with_other[feature] * n_event / total
    return numerator / denominator if denominator > 0 else None


# Every stratum key starts with the date, so date-level resampling can reuse the per-date sums.
STRATUM_KEYS = {
    "date": lambda row: (row.get("date"),),
    "date_industry": lambda row: (row.get("date"), row.get("_industry")),
    "date_prev": lambda row: (row.get("date"), row.get("_prev_state")),
    # Only stocks that have at least one disclosed supply-chain partner: a stock with many partners is not compared with one that has none.
    "linked_date_industry": lambda row: (row.get("date"), row.get("_industry")) if row.get("_chain_bin") else None,
    "colinked_date_industry": lambda row: (row.get("date"), row.get("_industry")) if row.get("_related_linked") else None,
    "date_industry_prev": lambda row: (row.get("date"), row.get("_industry"), row.get("_prev_state")),
    # Joint strata for supply-chain features: same date, same first-level industry, similar number of disclosed partners
    # (and, for pre-open features, the same own previous-day state), among stocks that have a disclosed partner.
    "chain_joint": lambda row: (row.get("date"), row.get("_industry"), row.get("_chain_bin")) if row.get("_chain_bin") else None,
    "chain_joint_prev": lambda row: ((row.get("date"), row.get("_industry"), row.get("_chain_bin"), row.get("_prev_state"))
                                     if row.get("_chain_bin") else None),
}


def _combine(parts, weights):
    """Pooled and stratified ratios of one feature from per-date sums; weights maps date -> multiplicity."""
    ev_with = n_event = oth_with = n_other = 0.0
    for day, w in weights.items():
        a, b, c, d = parts["pooled"].get(day, (0, 0, 0, 0))
        ev_with, n_event, oth_with, n_other = ev_with + w * a, n_event + w * b, oth_with + w * c, n_other + w * d
    out = {"pooled": None}
    if n_event > 0 and n_other > 0:
        out["pooled"] = ((ev_with + SMOOTHING) / (n_event + 2 * SMOOTHING)) / ((oth_with + SMOOTHING) / (n_other + 2 * SMOOTHING))
    for name, per_day in parts["strata"].items():
        numerator = sum(w * per_day[day][0] for day, w in weights.items() if day in per_day)
        denominator = sum(w * per_day[day][1] for day, w in weights.items() if day in per_day)
        out[name] = numerator / denominator if denominator > 0 else None
    return out


def _credit(ratios, basis):
    """Smallest of the pooled ratio and the stratified ratios that decide the credit.

    None when one of them cannot be computed: a control that has no within-stratum
    comparison is not identified, and the feature then gets no credit.
    """
    values = [ratios.get(name) for name in ("pooled",) + tuple(basis)]
    return None if any(value is None for value in values) else min(values)


def _percentile(values, q):
    ordered = sorted(values)
    if not ordered:
        return None
    position = q * (len(ordered) - 1)
    low = int(math.floor(position))
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def calibrate(population, direction, threshold, bootstrap=BOOTSTRAP_DRAWS, registered=()):
    """Likelihood ratio of each feature for events of one direction/threshold.

    Features listed in REPORT_STRATA also get stratified ratios, the credited ratio
    (smallest of the pooled ratio and the ratios named in CREDIT_STRATA), an interval
    from resampling whole trading dates, and, for pre-open (lead) features, the
    credited ratio in each half of the dates. Lead features are only defined on dates
    that have a previous sample date; their ratios use those dates only.
    """
    event_counter, other_counter = Counter(), Counter()
    n_event = n_other = n_event_lead = n_other_lead = 0
    strata = {name: defaultdict(lambda: [0, 0, Counter(), Counter()]) for name in STRATUM_KEYS}
    lead_dates = set()
    for row in population:
        r = row["return"]
        is_event = (r < -threshold - TOLERANCE) if direction < 0 else (r > threshold + TOLERANCE)
        tracked = [f for f in row["_features"] if f.split(":")[0] in REPORT_STRATA]
        if is_event:
            n_event += 1
            event_counter.update(row["_features"])
        else:
            n_other += 1
            other_counter.update(row["_features"])
        if row.get("_lead_defined"):
            lead_dates.add(row.get("date"))
            n_event_lead, n_other_lead = n_event_lead + is_event, n_other_lead + (not is_event)
        for name, key_of in STRATUM_KEYS.items():
            key = key_of(row)
            if key is None:
                continue
            stratum = strata[name][key]
            stratum[0 if is_event else 1] += 1
            stratum[2 if is_event else 3].update(tracked)
    all_dates = sorted(key[0] for key in strata["date"])
    lead_sorted = sorted(lead_dates)
    rng = random.Random(BOOTSTRAP_SEED)
    draws = {False: [Counter(rng.choices(all_dates, k=len(all_dates))) for _ in range(bootstrap)] if all_dates else [],
             True: [Counter(rng.choices(lead_sorted, k=len(lead_sorted))) for _ in range(bootstrap)] if lead_sorted else []}
    halves = (lead_sorted[:len(lead_sorted) // 2], lead_sorted[len(lead_sorted) // 2:])
    table = {}
    for feature in set(event_counter) | set(other_counter):
        kind = feature.split(":")[0]
        lead = kind in LEAD_KINDS
        events_total, others_total = (n_event_lead, n_other_lead) if lead else (n_event, n_other)
        p_event = (event_counter[feature] + SMOOTHING) / (events_total + 2 * SMOOTHING)
        p_other = (other_counter[feature] + SMOOTHING) / (others_total + 2 * SMOOTHING)
        entry = {"events_with": event_counter[feature], "others_with": other_counter[feature],
                 "p_given_event": p_event, "p_given_other": p_other,
                 "likelihood_ratio": p_event / p_other, "excess": p_event - p_other,
                 "event_rate_given_feature": (event_counter[feature] + SMOOTHING) / (event_counter[feature] + other_counter[feature] + 2 * SMOOTHING)}
        # Event rates with and without the feature: the likelihood ratio above compares how often the feature
        # appears, which is not the same as how much more often the event happens when the feature is present.
        without_events, without_all = events_total - event_counter[feature], events_total + others_total - event_counter[feature] - other_counter[feature]
        entry["event_rate_without_feature"] = (without_events + SMOOTHING) / (without_all + 2 * SMOOTHING)
        entry["risk_ratio"] = entry["event_rate_given_feature"] / entry["event_rate_without_feature"]
        entry["credit_ratio"] = entry["likelihood_ratio"]
        table[feature] = entry
        if kind not in REPORT_STRATA:
            continue
        dates = lead_sorted if lead else all_dates
        parts = {"pooled": {}, "strata": {}}
        for (day,), (day_events, day_others, with_event, with_other) in strata["date"].items():
            if day in dates:
                parts["pooled"][day] = (with_event[feature], day_events, with_other[feature], day_others)
        for name in REPORT_STRATA[kind]:
            per_day = defaultdict(lambda: [0.0, 0.0])
            for key, (stratum_events, stratum_others, with_event, with_other) in strata[name].items():
                total = stratum_events + stratum_others
                if total and key[0] in dates:
                    per_day[key[0]][0] += with_event[feature] * stratum_others / total
                    per_day[key[0]][1] += with_other[feature] * stratum_events / total
            parts["strata"][name] = dict(per_day)
        full = _combine(parts, {day: 1 for day in dates})
        basis = CREDIT_STRATA[kind]
        entry["ratios"] = {name: full[name] for name in REPORT_STRATA[kind]}
        entry["credit_basis"] = "+".join(basis)
        credit = _credit({**full, "pooled": entry["likelihood_ratio"]}, basis)
        entry["credit_ratio"] = credit
        if kind == "related_shock":     # the rule in force before the departure, kept beside the current one
            earlier = _credit({**full, "pooled": entry["likelihood_ratio"]}, RELATED_SHOCK_EARLIER_BASIS)
            entry["earlier_rule"] = {"basis": "+".join(RELATED_SHOCK_EARLIER_BASIS), "credit_ratio": earlier,
                                     "credited": earlier is not None and earlier >= MIN_LR}
        if "date" in entry["ratios"]:
            entry["within_date_ratio"] = entry["ratios"]["date"]
        if "date_industry" in entry["ratios"]:
            entry["within_industry_date_ratio"] = entry["ratios"]["date_industry"]
        outcomes = [_credit(_combine(parts, weights), basis) for weights in draws[lead]]
        replicates = [x if x is not None else 0.0 for x in outcomes]      # a replicate without a ratio counts as a failure
        entry["interval"] = [_percentile(replicates, 0.025), _percentile(replicates, 0.975)] if replicates else None
        entry["undefined_draws"] = sum(x is None for x in outcomes)
        # Support inside the strata that can compare: those of the deciding stratification that hold both events and non-events.
        informative_strata = informative_events = 0
        for key, (stratum_events, stratum_others, with_event, with_other) in strata[basis[-1]].items():
            if key[0] in dates and stratum_events and stratum_others:
                informative_strata += 1
                informative_events += with_event[feature]
        entry["informative"] = {"basis": basis[-1], "strata": informative_strata, "events_with": informative_events}
        dropped = [x for x in (_credit(_combine(parts, {day: 1 for day in dates if day != out}), basis) for out in dates) if x is not None]
        entry["leave_one_date_out"] = [min(dropped), max(dropped)] if len(dropped) == len(dates) and dropped else None
        entry["dates_with"] = sum(1 for day in dates if parts["pooled"].get(day, (0,))[0] > 0)
        if lead:
            # The ratio on the deciding (last) stratification in each half of the dates; halves_credit is the smallest of
            # the pooled and required ratios in each half.
            entry["halves"] = [_combine(parts, {day: 1 for day in half}).get(basis[-1]) for half in halves]
            entry["halves_credit"] = [_credit(_combine(parts, {day: 1 for day in half}), basis) for half in halves]
            entry["half_dates"] = [[half[0], half[-1]] if half else None for half in halves]
        # Admission: an unidentified or weak ratio gets no credit; kinds added in version 3 must also have an
        # interval that stays above one, and intraday fine-industry headlines only describe the day.
        reason = "not_identified" if credit is None else ("below_threshold" if credit < MIN_LR else None)
        if kind in BENCHMARK_KINDS:
            reason = "benchmark"
        elif kind in NEW_KINDS and reason is None:
            if kind == "news_fine" and feature.endswith(":intraday"):
                reason = "descriptive_window"
            elif not entry["interval"] or entry["interval"][0] is None or entry["interval"][0] < ADMIT_LOWER:
                reason = "interval_low"
            elif entry["dates_with"] < ADMIT_DATES:
                reason = "few_dates"
            elif not entry["leave_one_date_out"] or entry["leave_one_date_out"][0] < ADMIT_LOWER:
                reason = "one_date_drives"
            elif informative_events < MIN_SUPPORT:
                reason = "thin_support"
        entry["admitted"], entry["reason"] = reason is None, reason
    for feature in registered:      # a pre-specified feature that never occurs is still reported
        if feature not in table:
            lead = feature.split(":")[0] in LEAD_KINDS
            events_total, others_total = (n_event_lead, n_other_lead) if lead else (n_event, n_other)
            table[feature] = {"events_with": 0, "others_with": 0, "p_given_event": SMOOTHING / (events_total + 2 * SMOOTHING),
                              "p_given_other": SMOOTHING / (others_total + 2 * SMOOTHING), "likelihood_ratio": None, "excess": 0.0,
                              "event_rate_given_feature": None, "credit_ratio": None, "credit_basis": "+".join(CREDIT_STRATA[feature.split(":")[0]]),
                              "ratios": {}, "interval": None, "admitted": False, "reason": "no_support"}
    return {"direction": direction, "threshold": threshold, "events": n_event, "others": n_other,
            "events_lead": n_event_lead, "others_lead": n_other_lead, "lead_dates": len(lead_sorted),
            "base_rate": n_event / (n_event + n_other) if n_event + n_other else None,
            "base_rate_lead": n_event_lead / (n_event_lead + n_other_lead) if n_event_lead + n_other_lead else None, "features": table}


def clip01(x):
    return max(0.0, min(1.0, x))


def score_event(row, calibration):
    r = row["return"]
    direction = -1 if r < 0 else 1
    m = row.get("sample_median_return")
    industry_center = row.get("_industry_median")
    market_share = clip01(m / r) if m is not None and m * r > 0 else 0.0
    industry_share = 0.0
    if industry_center is not None and m is not None and (industry_center - m) * r > 0:
        industry_share = clip01((industry_center - m) / r)
    common = market_share + industry_share
    if common > 1:
        market_share, industry_share, common = market_share / common, industry_share / common, 1.0
    # Fine industry: the part of the move the peer median covers beyond market and industry.
    fine_center = row.get("_fine_median")
    fine_share = 0.0
    if fine_center is not None and fine_center * r > 0:
        fine_share = max(0.0, clip01(fine_center / r) - common)
    common += fine_share
    idio = 1.0 - common
    table = calibration["features"]
    candidates, contrary, explanations = [], [], []
    for feature in sorted(row["_features"]):
        kind = feature.split(":")[0]
        if kind == "explain":
            explanations.append({"f": feature, **_stats(table.get(feature))})
            continue
        if kind in BENCHMARK_KINDS:
            continue
        entry = {"f": feature, **_stats(table.get(feature))}
        if feature_consistent(feature, direction):
            candidates.append(entry)
        else:
            contrary.append(entry)
    flow_items = [c for c in candidates if is_flow(c["f"])]
    info_items = [c for c in candidates if not is_flow(c["f"]) and c["w"] > 0]
    weak = [c for c in candidates if not is_flow(c["f"]) and c["w"] <= 0]
    flow_weight = sum(c["w"] for c in flow_items) + FLOW_FLOOR
    # Members of one evidence family restate the same fact (for example a partner's fall, its industry's fall and
    # the peers' fall on one day): the family counts once, at its largest weight, split among members by weight.
    groups = defaultdict(list)
    for c in info_items:
        groups[FAMILY_OF.get(c["f"].split(":")[0], c["f"])].append(c)
    group_weight = {key: max(c["w"] for c in members) for key, members in groups.items()}
    total = flow_weight + sum(group_weight.values())
    causes = []
    for key, members in groups.items():
        member_sum = sum(c["w"] for c in members)
        for c in members:
            cause = {**c, "p": idio * group_weight[key] / total * c["w"] / member_sum}
            if len(members) > 1:
                cause["g"] = key
            causes.append(cause)
    causes.append({"f": "flow", "signals": flow_items, "w": flow_weight, "p": idio * flow_weight / total})
    causes.sort(key=lambda c: -c["p"])
    return {"direction": direction, "market_share": market_share, "industry_share": industry_share, "fine_share": fine_share,
            "stock_specific_share": idio, "causes": causes, "contrary": contrary, "explanations": explanations, "weak": weak}


def _stats(entry):
    """Weight = 1 - 1/LR, a heuristic measure of association strength (not an attributable fraction), shrunk at low support.

    Associations below MIN_LR are too weak to credit as causes and get weight 0.
    The ratio is the pooled likelihood ratio, except for features that many stocks
    share on a day (industry headlines, peer filings, peer and linked-company moves),
    which use the smallest of the pooled and the stratified ratios that apply to them
    (see calibrate).
    """
    if not entry:
        return {"w": 0.0, "lr": None, "er": None, "n": 0}
    support = entry["events_with"] + entry["others_with"]
    lr = entry["credit_ratio"] if "credit_basis" in entry else entry["likelihood_ratio"]
    admitted = entry.get("admitted", lr is not None and lr >= MIN_LR)
    weight = (1.0 - 1.0 / lr) * min(1.0, support / MIN_SUPPORT) if admitted and lr is not None and lr >= MIN_LR else 0.0
    out = {"w": weight, "lr": lr, "er": entry["event_rate_given_feature"], "n": entry["events_with"]}
    if "credit_basis" in entry:
        out["wd"] = BASIS_CODES.get(entry["credit_basis"], 0)
    if entry.get("reason") not in (None, "below_threshold"):
        out["why"] = entry["reason"]
    return out


def threshold_level(r):
    a = abs(r)
    for t in sorted(THRESHOLDS, reverse=True):
        if a > t + TOLERANCE:
            return t
    return None


def compact(number, digits=6):
    return None if number is None or not math.isfinite(number) else round(number, digits)


def cause_class(scored):
    """How an event is explained: company information, industry news, peer co-movement, linked companies,
    supply-chain partners, linked industries, common factors, or trading alone."""
    credited = [c["f"].split(":")[0] for c in scored["causes"] if c["f"] != "flow" and c["p"] > 0]
    flow = next(c for c in scored["causes"] if c["f"] == "flow")
    common = 1.0 - scored["stock_specific_share"]
    named = bool(credited)
    return {"company_information": any(kind in ("anno", "news_company") for kind in credited),
            "industry_news": any(kind in EVIDENCE_FAMILIES["industry_news"] for kind in credited),
            "peer_comovement": any(kind in ("peer_cluster", "lead_peer_cluster_prev") for kind in credited),
            "linked_company": any(kind in LINK_SPECIFIC for kind in credited),
            "supply_chain_partner": any(kind in PLACEBO_KINDS for kind in credited),
            "linked_industry": any(kind in ("chain_industry", "lead_chain_industry_prev") for kind in credited),
            "pre_open_signal": any(kind in LEAD_KINDS for kind in credited),
            "named_cause": named, "common_ge_half": common >= 0.5, "fine_share_ge_quarter": scored["fine_share"] >= 0.25,
            "trading_only": not named and common < 0.5,
            "trading_only_no_signal": not named and common < 0.5 and not flow["signals"]}


def load_inputs(daily, evidence_dir, intraday_path=None, moneyflow_dir=None, industry_map_path=None, supply_chain_path=None):
    """Read every input once; the result feeds featurize."""
    import pyarrow.parquet as pq
    records = pq.read_table(daily, columns=study.SOURCE_COLUMNS).to_pylist()
    rows, strict_events, market, _ = study.compute_study(records)
    industry_map, industry_meta = load_industry_map(industry_map_path)
    chain, chain_meta = load_supply_chain(supply_chain_path)
    intraday = {}
    if intraday_path:
        for item in pq.read_table(intraday_path).to_pylist():
            intraday[(str(item["symbol"]).zfill(6), int(item["date"]))] = item
    return {"rows": rows, "strict_events": strict_events, "market": market, "industry_map": industry_map, "industry_meta": industry_meta,
            "chain": chain, "chain_meta": chain_meta, "evidence": build_evidence(evidence_dir, industry_map),
            "moneyflow": load_moneyflow(moneyflow_dir), "intraday": intraday}


def registered_features(inputs, disabled=()):
    """Every feature added in version 3 that the supplied inputs can produce; all of them are reported, present or not."""
    out = []
    if inputs["industry_map"]:
        out += [f"{kind}:{tag}" for kind in ("lead_peer_cluster_prev", "lead_own_prev") for tag in ("down", "up")]
        out += [f"news_fine:{tone}:{window}" for tone in ("neg", "pos", "neu") for window in ("pre_open", "intraday")]
    if inputs["chain"]:
        out += [f"{kind}:{tag}" for kind in ("chain_shock", "chain_industry", "lead_chain_prev", "lead_chain_industry_prev") for tag in ("down", "up")]
        out += [f"lead_chain_filing:{tag}" for tag in ("neg", "pos")]
    return [feature for feature in out if feature.split(":")[0] not in disabled]


def featurize(inputs, disabled=(), extra_features=None):
    """Medians, relation layer and feature set of every stock-day.

    disabled drops feature kinds (used to isolate the effect of a change); extra_features(row, windows, relations)
    may add diagnostic features. Returns the context used by build and by the diagnostics tool.
    """
    rows, evidence, industry_map = inputs["rows"], inputs["evidence"], inputs["industry_map"]
    stock_industry = evidence["stock_industry"]
    symbols = {r["symbol"] for r in rows}
    calendar = Calendar(sorted({r["date"] for r in rows}))
    by_date = defaultdict(list)
    for row in rows:
        by_date[row["date"]].append(row)
    ind_med = industry_medians(by_date, stock_industry)
    group_of = fine_groups(symbols, industry_map)
    # Fine-industry median: the third-level group, or the whole second-level industry for a stock that falls back to it.
    third = {code: group for code, group in group_of.items() if group[0] == "L3"}
    second = {code: ("L2",) + tuple(industry_map[code][:2]) for code in symbols if code in industry_map}
    median_third, median_second = industry_medians(by_date, third, MIN_FINE_PEERS), industry_medians(by_date, second, MIN_FINE_PEERS)
    relations = Relations(rows, group_of, evidence, calendar, inputs["chain"], industry_map)
    peers = peer_counts(rows, calendar, evidence, stock_industry)
    industry_size = Counter(stock_industry.get(code) for code in symbols if stock_industry.get(code))
    intraday, moneyflow = inputs["intraday"], inputs["moneyflow"]
    windows_cache, population, fine_count = {}, [], 0
    for row in rows:
        code, day = row["symbol"], row["date"]
        row["_industry_median"], row["_industry_peers"] = ind_med.get(row["_key"], (None, 0))
        group = group_of.get(code)
        row["_fine_median"], row["_fine_peers"] = ((median_third if group[0] == "L3" else median_second).get(row["_key"], (None, 0))
                                                   if group else (None, 0))
        fine_count += row["_fine_median"] is not None
        row["_industry"] = stock_industry.get(code)
        row["_chain_bin"] = relations.chain_bin(code)
        row["_related_linked"] = bool(relations.links.get(code))
        row["_prev_state"] = relations.prev_state(code, day)
        row["_lead_defined"] = relations.prev_day.get(day) is not None
        windows = windows_cache.setdefault(day, calendar.windows(day))
        fine = industry_map[code][2] if code in industry_map else None
        feats, items = stock_day_features(row, windows, evidence, stock_industry.get(code), peers, industry_size, fine)
        feats |= relations.features(row, windows)
        if extra_features:
            feats |= extra_features(row, windows, relations)
        feats |= flow_features(row, intraday.get((code, day)))
        row["_mf"] = moneyflow.get((code, day))
        feats |= moneyflow_features(row["_mf"])
        if disabled:
            feats = {f for f in feats if f.split(":")[0] not in disabled}
        row["_features"], row["_items"] = feats, items
        if row["screened"] and row["return"] is not None:
            population.append(row)
    return {"rows": rows, "by_date": by_date, "population": population, "relations": relations, "calendar": calendar,
            "windows": windows_cache, "group_of": group_of, "stock_industry": stock_industry, "industry_medians": len(ind_med),
            "fine_medians": fine_count, "industry_map": industry_map, "size_tercile": size_terciles(moneyflow, symbols)}


def calibrate_all(population, registered=(), bootstrap=BOOTSTRAP_DRAWS):
    return {f"{'down' if direction < 0 else 'up'}:{threshold}": calibrate(population, direction, threshold, bootstrap, registered)
            for direction in (-1, 1) for threshold in THRESHOLDS}


def size_terciles(moneyflow, symbols):
    """code -> 0, 1 or 2 by the stock's median daily turnover value in the money-flow window; empty without money-flow data."""
    values = defaultdict(list)
    for (code, _), record in moneyflow.items():
        turnover = (record or {}).get("turnoverValue")
        if code in symbols and isinstance(turnover, (int, float)) and turnover > 0:
            values[code].append(turnover)
    medians = {code: statistics.median(v) for code, v in values.items()}     # days without turnover (suspensions) are left out
    if len(medians) < 3:
        return {}
    ordered = sorted(medians.values())
    low, high = ordered[len(ordered) // 3], ordered[2 * len(ordered) // 3]
    return {code: (0 if value < low else (1 if value < high else 2)) for code, value in medians.items()}


def placebo_pools(relations, industry_map, size):
    """partner -> ordered candidate tiers: (third level, same size tercile), (second level, same tercile), (third level),
    (second level), each without the partner itself. A partner without a classification has no tier."""
    tiers = [defaultdict(list) for _ in range(4)]
    stocks = sorted({code for code, _ in relations.screened if code in industry_map})

    def keys(code):
        levels, tercile = tuple(industry_map[code]), size.get(code)
        return (levels, tercile), (levels[:2], tercile), levels, levels[:2]
    for code in stocks:
        for tier, key in zip(tiers, keys(code)):
            tier[key].append(code)
    return {other: [[code for code in tier[key] if code != other] for tier, key in zip(tiers, keys(other))]
            for other in sorted({other for partners in relations.chain.values() for other in partners}) if other in industry_map}


def rewire(relations, pools, rng):
    """A placebo partner mapping and the number of partner slots it could not fill.

    Every disclosed partner is replaced by a random stock from the first tier of its pool that still holds at least
    three eligible stocks; eligible means not the stock itself, not one of its disclosed or affiliated partners, and
    not a replacement already drawn for it. When no tier holds three, any eligible stock of the broadest tier is used.
    Roles and disclosure dates are carried over, so the partner count is preserved unless no eligible stock exists.
    One mapping serves all dates of a draw.
    """
    pseudo, unfilled = {}, 0
    for code, partners in sorted(relations.chain.items()):
        taken = set(partners) | set(relations.chain_affiliated.get(code, ())) | {code}
        chosen = {}
        for other, info in sorted(partners.items()):
            pick = None
            tiers = pools.get(other, ())
            for tier in tiers:
                if len(tier) <= 40:                     # small tier: count the eligible stocks exactly
                    eligible = [c for c in tier if c not in taken]
                    if len(eligible) >= 3:
                        pick = rng.choice(eligible)
                        break
                elif len(tier) - len(taken) >= 3:       # large tier: at least three are eligible, draw by rejection
                    while pick is None:
                        candidate = rng.choice(tier)
                        if candidate not in taken:
                            pick = candidate
                    break
            if pick is None and tiers:
                eligible = [c for c in tiers[-1] if c not in taken]
                pick = rng.choice(eligible) if eligible else None
            if pick is None:
                unfilled += 1
                continue
            taken.add(pick)
            chosen[pick] = info
        pseudo[code] = chosen
    return pseudo, unfilled



def chain_exposure(relations, rows, windows, chain=None):
    """{(kind, sign): set of row positions} for the three firm-level supply-chain kinds under a partner mapping."""
    exposed = defaultdict(set)
    filing_cache = {}

    def filing_signs(other, day):
        if (other, day) not in filing_cache:
            start, end = windows[day]["pre_open"]
            filing_cache[(other, day)] = {record["direction"] for record in relations.evidence["anno"].between(other, start, end)
                                          if record["informational"] and record["direction"] in (-1, 1)}
        return filing_cache[(other, day)]
    mapping = relations.chain if chain is None else chain
    for position, row in enumerate(rows):
        code, day = row["symbol"], row["date"]
        prev = relations.prev_day.get(day)
        for other, info in mapping.get(code, {}).items():
            if info["first"] >= day:
                continue
            today = relations.movers.get((other, day))
            if today:
                exposed[("chain_shock", today["sign"])].add(position)
            if prev is None:
                continue
            before = relations.movers.get((other, prev)) if info["first"] < prev else None
            if before:
                exposed[("lead_chain_prev", before["sign"])].add(position)
            for sign in filing_signs(other, day):
                exposed[("lead_chain_filing", sign)].add(position)
    return exposed


def chain_placebo(context, calibrations, draws=PLACEBO_DRAWS, seed=PLACEBO_SEED):
    """Is the association specific to the disclosed links, or would any similar stock of the partner's industry do?

    For every calibration key and firm-level supply-chain feature the deciding joint ratio is recomputed under rewired
    partner mappings. The rank p-value (1 + placebo ratios at or above the true one) / (draws + 1) is written into the
    calibration entry; an admitted feature with a p-value above 0.05 loses its admission.
    """
    relations = context["relations"]
    rows = [row for row in context["population"] if row.get("_chain_bin")]
    if not rows or not relations.chain:
        return {}
    keys = {key: (table["direction"], table["threshold"]) for key, table in calibrations.items()}
    strata_names = sorted(set(PLACEBO_KINDS.values()))
    stratum_of = {name: [STRATUM_KEYS[name](row) for row in rows] for name in strata_names}
    is_event = {key: [(row["return"] < -t - TOLERANCE) if d < 0 else (row["return"] > t + TOLERANCE) for row in rows] for key, (d, t) in keys.items()}
    defined = [bool(row.get("_lead_defined")) for row in rows]
    totals = {}
    for key in keys:
        for name in strata_names:
            for lead_only in (False, True):
                counter = defaultdict(lambda: [0, 0])
                for position, stratum in enumerate(stratum_of[name]):
                    if stratum is not None and (defined[position] or not lead_only):
                        counter[stratum][0 if is_event[key][position] else 1] += 1
                totals[(key, name, lead_only)] = counter

    def ratio(key, kind, positions):
        name, lead_only = PLACEBO_KINDS[kind], kind in LEAD_KINDS
        with_event, with_other = Counter(), Counter()
        for position in positions:
            stratum = stratum_of[name][position]
            if stratum is not None and (defined[position] or not lead_only):
                (with_event if is_event[key][position] else with_other)[stratum] += 1
        numerator = denominator = 0.0
        for stratum, (n_event, n_other) in totals[(key, name, lead_only)].items():
            total = n_event + n_other
            numerator += with_event[stratum] * n_other / total
            denominator += with_other[stratum] * n_event / total
        return numerator / denominator if denominator > 0 else None

    def feature_of(kind, sign):
        return f"{kind}:{('neg' if sign < 0 else 'pos') if kind == 'lead_chain_filing' else ('down' if sign < 0 else 'up')}"

    true_exposure = chain_exposure(relations, rows, context["windows"])
    pools = placebo_pools(relations, context["industry_map"], context.get("size_tercile") or {})
    rng = random.Random(seed)
    placebo, unfilled = defaultdict(list), 0
    for _ in range(draws):
        mapping, missing = rewire(relations, pools, rng)
        unfilled += missing
        exposure = chain_exposure(relations, rows, context["windows"], mapping)
        for key, (direction, _) in keys.items():
            for kind in PLACEBO_KINDS:
                placebo[(key, kind)].append(ratio(key, kind, exposure[(kind, direction)]))
    report = {}
    slots = sum(len(v) for v in relations.chain.values())
    for key, (direction, _) in keys.items():
        for kind in PLACEBO_KINDS:
            feature = feature_of(kind, direction)
            entry = calibrations[key]["features"].get(feature)
            true = ratio(key, kind, true_exposure[(kind, direction)])
            values = [x for x in placebo[(key, kind)] if x is not None]
            undefined = len(placebo[(key, kind)]) - len(values)
            # A placebo draw without a ratio counts against the true links, so it can only raise the p-value.
            p_value = (1 + sum(x >= true for x in values) + undefined) / (len(placebo[(key, kind)]) + 1) if true is not None and placebo[(key, kind)] else None
            result = {"true": true, "draws": len(placebo[(key, kind)]), "undefined_draws": undefined,
                      "median": _percentile(values, 0.5), "p95": _percentile(values, 0.95), "p_value": p_value,
                      "partner_slots": slots, "slots_without_classification": sum(1 for v in relations.chain.values() for other in v if other not in pools),
                      "unfilled_slots_per_draw": unfilled / draws if draws else None}
            report[f"{key}|{feature}"] = result
            if entry is not None:
                entry["placebo"] = result
                if entry.get("admitted") and (p_value is None or p_value > 0.05):
                    entry["admitted"], entry["reason"] = False, "placebo"
    return report



def build(daily, evidence_dir, intraday_path, out_dir, moneyflow_dir=None, industry_map_path=None, supply_chain_path=None,
          disabled=(), placebo_draws=PLACEBO_DRAWS, publish_chain_names=False):
    inputs = load_inputs(daily, evidence_dir, intraday_path, moneyflow_dir, industry_map_path, supply_chain_path)
    context = featurize(inputs, disabled)
    rows, strict_events, market = inputs["rows"], inputs["strict_events"], inputs["market"]
    evidence, moneyflow, intraday = inputs["evidence"], inputs["moneyflow"], inputs["intraday"]
    industry_map, industry_meta = inputs["industry_map"], inputs["industry_meta"]
    stock_industry, calendar, by_date = context["stock_industry"], context["calendar"], context["by_date"]
    group_of, relations, windows_cache, population = context["group_of"], context["relations"], context["windows"], context["population"]
    calibrations = calibrate_all(population, registered_features(inputs, disabled))
    placebo_report = chain_placebo(context, calibrations, placebo_draws) if relations.chain and "chain_shock" not in disabled else {}
    event_keys = {r["_key"] for r in rows if r["return"] is not None and threshold_level(r["return"]) is not None}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "events").mkdir(exist_ok=True)
    shard_manifest, counts = {}, Counter()
    profile = defaultdict(Counter)
    market_by_day = {m["date"]: m for m in market}
    for day, members in sorted(by_date.items()):
        day_events = []
        for row in sorted((r for r in members if r["_key"] in event_keys), key=lambda r: r["return"]):
            level = threshold_level(row["return"])
            key = f"{'down' if row['return'] < 0 else 'up'}:{level}"
            scored = score_event(row, calibrations[key])
            counts[key] += 1
            profile[key].update({name: int(value) for name, value in cause_class(scored).items()})
            relation_items = relations.items(row, windows_cache[day])
            pre_open = sorted(f for f in row["_features"]
                              if f.split(":")[0] in LEAD_KINDS and feature_consistent(f, -1 if row["return"] < 0 else 1))
            flow = intraday.get((row["symbol"], row["date"])) or {}
            event = {
                "id": row["_key"], "symbol": row["symbol"], "date": row["date"], "r": compact(row["return"], 8),
                "price": compact(row["last_price"]), "prev_close": compact(row["prev_close"]), "t": level,
                "screened": row["screened"], "m": compact(row.get("sample_median_return"), 8),
                "i": compact(row["_industry_median"], 8), "peers": row["_industry_peers"],
                "breadth": compact(row.get("down5_breadth"), 4), "vr": compact(row.get("volume_ratio"), 3),
                "sr": compact(row.get("spread_ratio"), 3), "ic": compact(row.get("imbalance_change"), 4),
                "f": compact(row["_fine_median"], 8), "fp": row["_fine_peers"],
                "pg": [relation_items["n"], relation_items["same"], relation_items["same_with_evidence"], relation_items["opposite"]],
                "shares": [compact(scored["market_share"], 4), compact(scored["industry_share"], 4), compact(scored["fine_share"], 4),
                           compact(scored["stock_specific_share"], 4)],
                "causes": [_round_cause(c) for c in scored["causes"]],
                "contrary": [c["f"] for c in scored["contrary"]],
                "weak": [c["f"] for c in scored["weak"]],
                "explain": [c["f"] for c in scored["explanations"]],
                "ev": row["_items"], "_relations": relation_items,
            }
            if pre_open:
                event["pre"] = pre_open
            if row["flags"]:
                event["flags"] = row["flags"]
            if row.get("_mf"):
                mf = row["_mf"]
                event["mf"] = {k: (compact(float(v), 2) if isinstance(v, (int, float)) else None) for k, v in mf.items()
                               if k in ("turnoverValue", "dealAmount", "netFlow", "mainFlow", "smainFlow", "netFlowS", "netFlowM", "netFlowL", "netFlowXL")}
            if flow:
                event["flow"] = {k: (compact(v, 4) if isinstance(v, float) else v) for k, v in flow.items()
                                 if k in ("gap_return", "min_bar_return", "min_bar_at", "max_bar_return", "max_bar_at", "max_drawdown",
                                          "max_drawdown_at", "net_buy_share", "big_print_share", "avg_trade_value", "at_low_limit_snaps",
                                          "at_high_limit_snaps", "low_limit_queue_max", "high_limit_queue_max", "close_at_low_limit")}
            day_events.append(event)
        windows = windows_cache[day]
        macro_context = []
        if windows:
            start, end = windows["pre_open"][0], windows["intraday"][1]
            macro_context = [{"id": str(n["id"]), "title": n["title"][:70], "source": n["source"], "url": n["url"], "time": iso(n["ts"]), "regulator": n["regulator"], "macro": n["macro"]}
                             for n in evidence["news_macro"].between("all", start, end)][:12]
        day_market = market_by_day.get(day, {})
        # Articles repeat across events of the same industry; store each once per shard.
        news_dict = {}

        def ref(item):
            key = str(item["id"])
            news_dict.setdefault(key, {"title": item["title"][:70], "source": item.get("source"), "url": item.get("url"),
                                       "time": item["time"], "regulator": bool(item.get("regulator"))})
            out = {"id": key, "window": item["window"]}
            if item.get("direction"):
                out["direction"] = item["direction"]
            return out
        # Movers repeat across the events of one fine-industry group; store each once per shard.
        mover_dict = {}

        def mover(code):
            if code not in mover_dict:
                record = relations.movers[(code, day)]
                mover_dict[code] = {"r": compact(record["r"], 6),
                                    "a": [{"title": a["title"], "time": a["time"], "family": a["family"], "direction": a["direction"], "window": a["window"]}
                                          for a in record["annos"]],
                                    "n": [ref(item)["id"] for item in record["news"]]}
            return code
        by_level = defaultdict(list)
        for event in day_events:
            ev = event["ev"]
            ev["news_company"] = [ref(i) for i in ev["news_company"]]
            ev["news_industry"] = [ref(i) for i in ev["news_industry"]]
            ev["news_fine"] = [ref(i) for i in ev.get("news_fine", [])]
            for anno in ev["announcements"]:
                anno["title"] = anno["title"][:60]
            related = event.pop("_relations")
            ev["peers"] = [mover(code) for code in related["peers"]]
            ev["peers_opp"] = [mover(code) for code in related["peers_opposite"]]
            ev["related"] = [[mover(code), ref({"id": record["id"], "title": record["title"], "source": record["source"], "url": record["url"],
                                                "time": iso(record["ts"]), "window": "prior"})["id"]] for code, record in related["related"]]
            chain = related["chain"]
            if any(chain["partners"]) or chain["linked_industries"]:
                # Counts of disclosed partners, the partners that moved today (named, with role and disclosure year),
                # partners that filed before the open, and linked industries that clustered. The link table itself is not published.
                ev["chain"] = {"n": chain["partners"], "same": chain["same"], "opp": chain["opposite"], "prev": chain["previous_day"],
                               "fil": chain["filings"], "li": chain["linked_industries"],
                               "ind": [[i["name"], i["stocks"], i["moved"], i["links"]] for i in chain["industries"]],
                               # Named partners are published only on request: listed per event they add up to most of the licensed link table.
                               "mv": [[mover(m["code"]), m["role"], m["year"]] for m in chain["movers"]] if publish_chain_names else [],
                               "fl": ([[f["code"], f["role"], f["year"], f["title"], f["time"], f["family"]] for f in chain["filers"]]
                                      if publish_chain_names else [])}
            by_level[event["t"]].append(event)
        levels = {}
        for level in THRESHOLDS:
            members_at_level = by_level.get(level, [])
            moved = sorted({code for e in members_at_level
                            for code in e["ev"]["peers"] + e["ev"]["peers_opp"] + [pair[0] for pair in e["ev"]["related"]]
                            + [item[0] for item in e["ev"].get("chain", {}).get("mv", [])]})
            used = {r["id"] for e in members_at_level for r in e["ev"]["news_company"] + e["ev"]["news_industry"] + e["ev"]["news_fine"]}
            used |= {pair[1] for e in members_at_level for pair in e["ev"]["related"]} | {key for code in moved for key in mover_dict[code]["n"]}
            shard = {"schema_version": 3, "date": day, "level": level, "available_at": day_market.get("available_at"),
                     "market": {k: day_market.get(k) for k in ("sample_median_return", "baseline_n", "screened_event_rate", "raw_events", "screened_events")},
                     "macro_news": macro_context, "news": {k: news_dict[k] for k in sorted(used)},
                     "movers": {code: mover_dict[code] for code in moved}, "events": members_at_level}
            result = study.write_json(out_dir / "events" / f"{day}-{int(round(level * 100))}.json", shard)
            levels[str(level)] = {**result, "events": len(members_at_level)}
        shard_manifest[str(day)] = {"events": len(day_events), "levels": levels}
    feature_labels = {}
    for table in calibrations.values():
        for feature in table["features"]:
            feature_labels.setdefault(feature, feature_label(feature))
    index = {
        "schema_version": 3,
        "metadata": {
            "version": "attribution-v3", "calculation_type": "retrospective_in_sample_association",
            "timezone": "Asia/Shanghai", "thresholds": list(THRESHOLDS), "boundary_tolerance": TOLERANCE,
            "source_daily_sha256": sha(daily), "builder_sha256": sha(__file__),
            "taxonomy_sha256": sha(Path(__file__).with_name("attribution_taxonomy.py")),
            "evidence_counts": evidence["counts"], "intraday_rows": len(intraday), "moneyflow_rows": len(moneyflow),
            "moneyflow": "Provider daily money-flow splits (small/medium/large/extra-large orders by trade value); main = large + extra-large. Thresholds: main net flow at or beyond 10% of turnover, extra-large at or beyond 5%, retail absorbing = main net outflow with small-plus-medium net inflow of at least 5%. Shares are of the day's turnover value; they describe observed order sizes, not identified participants.",
            "calendar": {"days": calendar.days, "assumption": "Sample dates plus weekdays 2026-06-22..30 and 2026-08-03 treated as trading days for window construction."},
            "windows": WINDOW_LABELS, "min_industry_peers": MIN_INDUSTRY_PEERS, "smoothing": SMOOTHING, "flow_floor": FLOW_FLOOR,
            "industry_classification": industry_meta,
            "supply_chain": ({**inputs["chain_meta"], "citation": "本研究数据来源于中国研究数据服务平台（CNRDS）上市公司供应链研究数据库。",
                              "pairs_in_sample": sum(len(v) for v in relations.chain.values()) // 2, "stocks_with_partner": len(relations.chain),
                              "linked_industry_pairs": sum(len(v) for v in relations.linked_l2.values()) // 2,
                              "min_industry_links": CHAIN_INDUSTRY_MIN_LINKS, "min_industry_firms": CHAIN_INDUSTRY_MIN_FIRMS,
                              "partner_bins": [label for _, label in CHAIN_BINS] + ["10+"],
                              "names_published": bool(publish_chain_names),
                              "published": ("Derived statistics, counts per event and the partners that moved on the event day (code, role, year of latest disclosure). The link table, amounts and shares are not published."
                                            if publish_chain_names else
                                            "Derived statistics, counts per event and linked-industry summaries. Partner names, the link table, amounts and shares are not published: listed per event, the named partners would reproduce most of the licensed link table.")}
                             if inputs["chain_meta"] else None),
            "version_3": {
                "families": EVIDENCE_FAMILIES,
                "family_rule": "Evidence of one family restates one fact; in an event the family counts once at its largest weight, split among its credited members in proportion to their weights.",
                "admission": "A feature with stratified ratios is credited when its credited ratio (smallest of the pooled ratio and the ratios of its credit basis) is at least MIN_LR; a ratio that cannot be computed means not identified and no credit. Kinds added in version 3 must also have: a date-resampling interval whose lower end is at least ADMIT_LOWER (a draw without a ratio counts as zero); exposed events on at least ADMIT_DATES dates; a smallest leave-one-date-out ratio of at least ADMIT_LOWER; at least MIN_SUPPORT exposed events inside strata that hold both events and non-events; and, for firm-level supply-chain kinds, a rank p-value of at most 0.05 in a placebo that replaces each partner by a random stock of the partner's industry and size class. Intraday fine-industry headlines are descriptive only; the stock's own previous-day move is a benchmark, never a cause.",
                "admit_lower": ADMIT_LOWER, "admit_dates": ADMIT_DATES,
                "lead": "Pre-open (lead) kinds use only the previous sample day's returns and filings published between the previous close and the open (09:30 inclusive). They are defined on dates that have a previous sample date; ratios use those dates only. halves holds the credited ratio in the first and second half of those dates: a description of stability, not an out-of-sample test.",
                "interval": {"draws": BOOTSTRAP_DRAWS, "seed": BOOTSTRAP_SEED, "unit": "trading date", "note": "approximate with 22 to 23 dates"},
                "placebo": {"draws": placebo_draws, "seed": PLACEBO_SEED, "features": len(placebo_report)},
                "weight_note": "LR compares how often a feature appears on event and non-event days; it is not the ratio of event rates with and without the feature (risk_ratio in the calibration table), and 1 - 1/LR is a heuristic association weight, not an attributable fraction.",
                "fine_keywords": len(evidence.get("fine_keywords", {})), "disabled_kinds": sorted(disabled),
            },
            "relations": {
                "min_fine_peers": MIN_FINE_PEERS, "peer_move": PEER_MOVE, "peer_cluster_share": PEER_CLUSTER_SHARE, "link_max_tickers": LINK_MAX_TICKERS,
                "fine_group": "Third-level industry of the public classification when it holds at least MIN_FINE_PEERS other sample stocks, otherwise the second level under the same rule, otherwise none.",
                "mover": "A screened stock whose strict same-day move exceeds PEER_MOVE; its own evidence is a same-direction informational announcement in the pre-open or prior window or an article naming it in the pre-open or intraday window.",
                "peer_cluster": "At least two fine-industry peers and at least PEER_CLUSTER_SHARE of them are same-direction movers.",
                "peer_shock": "At least one fine-industry peer is a same-direction mover with its own evidence.",
                "related_shock": "At least one company outside the fine-industry group, tagged together with the stock in an article of two to LINK_MAX_TICKERS A-share codes published before the day's open, is a same-direction mover.",
                "calibration": "These features use other stocks' same-day returns. The cluster describes group co-movement and is credited with the smaller of the pooled likelihood ratio and the date-stratified (Mantel-Haenszel) ratio. peer_shock and related_shock point at one specific company, so they are credited with the smallest of the pooled, the date-stratified and the date-by-first-level-industry-stratified ratio; a ratio below MIN_LR leaves them listed as weak evidence without credit.",
                "day_shared": "Industry headlines, industry regulator headlines and peer filings are the same for every stock of a first-level industry on a day; from attribution-v2 they are credited with the smaller of the pooled and the date-stratified ratio as well.",
                "direction": "Only same-direction moves are credited. An opposite move of a peer is listed as contrary evidence; the sample does not support a substitution effect.",
                "fine_groups": dict(Counter(group[0] for group in group_of.values())), "stocks_without_group": len({r["symbol"] for r in rows}) - len(group_of),
            },
            "decomposition": "return = same-date screened sample median (market) + same-industry leave-one-out median minus market (industry) + the part of the fine-industry leave-one-out median not already covered (fine industry) + stock-specific remainder; shares are clipped same-sign fractions, and the fine-industry share is max(0, clip(fine median / return) - market share - industry share).",
            "scoring": "Stock-specific share is divided among direction-consistent present features in proportion to the heuristic weight 1 - 1/LR with LR = P(feature|event)/P(feature|no event) at the event's threshold and direction, shrunk linearly below MIN_SUPPORT observations; features with LR below MIN_LR are listed as weak evidence without credit; trading-flow evidence always receives a floor so every event has a stated reason. Features shared by many stocks on a day (industry headlines, peer filings, peer and linked-company moves) use the smallest of the pooled and stratified ratios described under relations.",
            "min_lr": MIN_LR,
            "shard_keys": {"r": "return", "t": "threshold level", "m": "market (sample median) return", "i": "industry leave-one-out median return",
                           "peers": "industry peers used", "breadth": "share of other screened stocks down more than 5%", "vr": "volume ratio",
                           "sr": "spread ratio", "ic": "imbalance change", "shares": "[market, industry, fine industry, stock-specific]",
                           "f": "fine-industry leave-one-out median return", "fp": "fine-industry peers used for the median",
                           "pg": "[fine-industry peers with a screened return, same-direction movers, of which with own evidence, opposite-direction movers]",
                           "causes": "list of {f: feature, p: probability, w: weight, lr: credited ratio, er: event rate given feature, n: events with feature, wd: 1 when the ratio is date-stratified}",
                           "ev": "evidence items: announcements inline; news_company and news_industry reference ids in the shard's news dictionary; peers, peers_opp (opposite-direction movers with own evidence) and related ([code, linking article id]) reference the shard's movers dictionary", "flow": "intraday order-flow summary when available",
                           "movers": "shard-level dictionary code -> {r: same-day return, a: own announcements, n: ids of articles naming it}",
                           "pre": "pre-open (lead) features present for the event and consistent with its direction, including the benchmark",
                           "chain": "ev.chain: n = disclosed [customers, suppliers]; same / prev / fil = of which moved beyond 5% the same way today / on the previous day / filed before the open; opp = moved the other way today; li = linked second-level industries; ind = [industry, stocks, moved, firm links] for linked industries that clustered; mv = [code, role, year of latest disclosure] referencing movers; fl = [code, role, year, filing title, time, family]",
                           "mf": "provider daily money flow in yuan/shares: netFlow, mainFlow (large+extra-large), smainFlow (small+medium), netFlowS/M/L/XL, inflow/outflow, mainInflow/mainOutflow, turnoverValue, turnoverVol, dealAmount"},
            "shard_files": "events/{date}-{level}.json holds the events whose strongest threshold level is 2, 3 or 5 percent; a view at 3 percent needs the 3 and 5 files, a view at 2 percent needs all three.",
            "limitations": [
                "概率是 2026 年 7 月样本内的经验关联，不是因果证明，也未在样本外验证。",
                "公告 99% 以上在收盘后发布，公告类原因主要通过前一交易日收盘后至当日开盘前的窗口起作用；当日收盘后的公告只作为事后解释列出。",
                "新闻来源为财经类公众号文章标题与关联股票标签，关键词识别行业与政策，可能漏判或误判。",
                "行业归属采用申万行业分类标准 2021 版的公开文件（一级、二级、三级）；细分同行组取三级行业，样本内同行不足 5 只时退到二级行业。",
                "同行与关联公司的证据使用其他股票的同日收益，只说明当日联动，不能区分是谁带动谁。同行集中异动按交易日分层后的似然比计权；指向具体公司的特征还须在同一交易日、同一一级行业内成立，否则只列为弱证据。",
                "行业报道、行业监管报道与同行业集中公告是同一行业当日所有股票共享的特征，本版起同样按交易日分层后的似然比计权，因此这类原因的似然比低于上一版。",
                "文章共同提及的关联公司不是经核实的供应链关系。披露的客户与供应商关系来自 CNRDS 上市公司供应链研究数据库：全市场的供应商表只覆盖 2018 至 2020 年的披露，客户表与另一份供应商表只含约 275 家披露公司，因此多数关系披露于数年之前，可能已经变化。",
                "供应链与行业链条的证据同样只说明联动。同一事实的多个证据（同行、关联公司、上下游、有往来的行业）在一个事件里只按最大权重计一次。",
                "开盘前信号是样本内的关联，只有 22 个交易日，没有做样本外预测检验。",
                "样本不支持“同行利空、本股受益”的替代效应：同行反向大幅波动只列为反向信息，不计入原因。",
                "成交与盘口证据来自快照代理指标（tick 规则、笔均额），不能识别交易者身份。",
                "日度观察在当日 16:00 后完整；本页不声称盘中可预测。",
            ],
        },
        "families": {k: {"label": v[0], "default_direction": v[1], "informational": v[2]} for k, v in FAMILIES.items()},
        "feature_labels": feature_labels, "window_labels": WINDOW_LABELS, "flow_labels": FLOW_LABELS,
        "industry_keywords": {k: list(v) for k, v in INDUSTRY_KEYWORDS.items()},
        "calibration": calibrations,
        "summary": {"stock_days": len(rows), "population": len(population), "events_by_key": dict(counts),
                    "events_total": sum(counts.values()), "strict_down5_events": len(strict_events),
                    "event_keys": len(event_keys), "cause_profile": {key: dict(value) for key, value in sorted(profile.items())},
                    "fine_medians": context["fine_medians"], "stocks_with_fine_group": len(group_of), "movers": len(relations.movers),
                    "movers_with_own_evidence": sum(1 for m in relations.movers.values() if m["evidence"]),
                    "stocks_with_industry": len(stock_industry), "stocks_with_name": len(evidence["stock_name"]),
                    "industry_medians": context["industry_medians"], "dates": sorted(by_date)},
        "stocks": {code: {"name": evidence["stock_name"].get(code), "industry": stock_industry.get(code),
                          **({"l2": industry_map[code][1], "l3": industry_map[code][2]} if code in industry_map else {}),
                          **({"g": group_of[code][0]} if code in group_of else {})}
                   for code in sorted({r["symbol"] for r in rows})},
        "relation_labels": RELATION_LABELS,
        "basis_labels": BASIS_LABELS, "family_labels": FAMILY_LABELS,
        "reason_labels": {"not_identified": "分层内没有可比的事件与非事件，无法识别", "interval_low": "按交易日重抽样的区间下限低于 1.2",
                          "few_dates": "有该证据的事件集中在不足 8 个交易日", "one_date_drives": "剔除某一个交易日后比值低于 1.2",
                          "thin_support": "可比分层内带该证据的事件不足 30 个", "placebo": "与把伙伴换成同行业、规模相近的随机股票没有区别",
                          "descriptive_window": "盘中文章可能是对行情的复述，只作描述",
                          "benchmark": "基准信号，不计为原因", "no_support": "样本内没有出现", "below_threshold": "计权比值低于 1.5"},
        "shards": shard_manifest, "market_by_date": market,
    }
    result = study.write_json(out_dir / "index.json", index)
    audit = {"index": result, "shards": shard_manifest, "summary": index["summary"], "metadata": index["metadata"]}
    study.write_json(ROOT / ".runtime" / "attribution-audit.json", audit)
    return index["summary"]


def _round_cause(c):
    out = {}
    for k, v in c.items():
        if k == "signals":
            out[k] = [_round_cause(s) for s in v]
        elif isinstance(v, float):
            out[k] = compact(v, 6)
        else:
            out[k] = v
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--intraday", type=Path)
    parser.add_argument("--moneyflow", type=Path, help="Directory of daily provider money-flow JSON files; not published")
    parser.add_argument("--industry-map", type=Path, help="JSON from tools/build_industry_map.py: stock -> [level 1, level 2, level 3]")
    parser.add_argument("--supply-chain", type=Path, help="Private link file from tools/build_supply_chain_map.py; never published")
    parser.add_argument("--disable", default="", help="Comma-separated feature kinds to drop, or 'new' for every kind added in version 3")
    parser.add_argument("--placebo-draws", type=int, default=PLACEBO_DRAWS)
    parser.add_argument("--publish-chain-names", action="store_true",
                        help="Name the supply-chain partners behind each event. Only with the data owner's permission to redistribute")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "attribution")
    args = parser.parse_args()
    out = args.out.resolve()
    if ROOT not in out.parents and out != ROOT:
        parser.error("Output directory must be inside the site checkout")
    disabled = tuple(NEW_KINDS) if args.disable == "new" else tuple(k for k in args.disable.split(",") if k)
    summary = build(args.daily, args.evidence, args.intraday, out, args.moneyflow, args.industry_map, args.supply_chain, disabled, args.placebo_draws, args.publish_chain_names)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
