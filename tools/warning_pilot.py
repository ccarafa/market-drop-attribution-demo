"""Core of the early-warning pilot: sharp-fall events on multi-day windows, the start of a decline, lists fixed before
the close from information up to the previous day, two baselines at equal counts, and the classification of each warning.

Everything here is a pure function of a Panel, so the rules can be tested on constructed prices. The parameters were
written down before any outcome was computed (see docs/WARNING_PILOT.md) and nothing is fitted.

Day indexes run over the trading days of the sample month. Index -1 is the reference close before the first day, so a
window may start there. All day counts are market trading days.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import math
import random
import statistics

TOLERANCE = 1e-12
PARAMS = {
    "window": 3,            # N: a sharp fall is judged on the close-to-close move over this many trading days
    "horizon": 10,          # H: the observation period is T+1 .. T+H
    "uniform": 0.10,        # control threshold, the same for every stock
    "adaptive_k": 2.0,      # main threshold: k * sigma * sqrt(N), kept within [floor, cap]
    "adaptive_floor": 0.06,
    "adaptive_cap": 0.20,
    "min_history": 8,       # daily returns needed before a stock enters the pool
    "list_size": 100,       # K: every list holds exactly this many stocks each day
    "lead": 5,              # early detection needs the decline to start at least this many trading days after T
    "weak_days": 5, "weak_cumulative": -0.05, "weak_last_day": -0.03,
    "onset_lookback": 10,   # the start of a decline is searched in this many trading days before the first crossing
    "flow_days": 3,
}
ST_LIMIT_CHANGE = 20260706   # main-board risk-warning stocks: 5% daily limit before this date, 10% from it
CLASSES = ("early", "late", "none", "undetermined", "unsellable")   # also the order of precedence, last to first


def limit_width(code, name, day):
    """Daily price-limit width of a Shanghai or Shenzhen A share on a date."""
    if code[:2] in ("30", "68"):
        return 0.20
    if "ST" in str(name or "").upper() and int(day) < ST_LIMIT_CHANGE:
        return 0.05
    return 0.10


def limit_down_price(prev_close, width):
    """Lower limit price: the reference close less the width, rounded half up to the cent."""
    return float((Decimal(str(prev_close)) * (Decimal(1) - Decimal(str(width)))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def clean_history(returns, widths):
    """Earlier average-price returns without those beyond the day's limit width (presumed ex-rights); (kept, dropped)."""
    kept = [r for r, width in zip(returns, widths) if r is not None and abs(r) <= width + TOLERANCE]
    return kept, sum(r is not None for r in returns) - len(kept)


def tie_key(code, day):
    return hashlib.sha256(f"{code}:{day}".encode()).hexdigest()


class Panel:
    """Daily data of the sample month, by stock and day index.

    returns[code][t] is the usable daily return or None (no row that day: the price carries); broken[code] holds the day
    indexes whose row cannot be chained, which cuts the adjusted price index. history[code] holds earlier daily returns
    (oldest first) that count only for volatility. locked holds (code, t) closed at the lower price limit.
    """

    def __init__(self, days, returns, broken=None, history=None, volume=None, locked=None, spread=None, imbalance=None,
                 flow=None, filings=None, industry=None, params=None):
        self.days, self.n = list(days), len(days)
        self.returns = returns
        self.broken = broken or {}
        self.history = history or {}
        self.volume, self.spread, self.imbalance = volume or {}, spread or {}, imbalance or {}
        self.locked = locked or set()
        self.flow = flow or {}          # code -> list over [earlier days + sample days] of (main net flow, turnover) or None
        self.flow_offset = max((len(v) for v in self.flow.values()), default=self.n) - self.n
        self.filings = filings or {}    # (code, t) -> True when a negative informational filing was public before the open of t
        self.industry = industry or {}  # code -> (level 1, level 2, level 3)
        self.p = {**PARAMS, **(params or {})}
        self.codes = sorted(returns)
        self._index, self._segment = {}, {}
        for code in self.codes:
            level, segment, index, segments = 1.0, 0, [1.0], [0]     # position 0 is day -1
            cut = self.broken.get(code, ())
            for t in range(self.n):
                r = self.returns[code][t]
                if t in cut:
                    segment += 1
                    level = 1.0
                    index.append(None)
                    segments.append(None)
                    continue
                if r is not None:
                    level *= 1.0 + r
                index.append(level)
                segments.append(segment)
            self._index[code], self._segment[code] = index, segments
        self._peers = None
        self._rounds = {}

    # ---- prices -------------------------------------------------------------------------------------------------
    def level(self, code, t):
        """(adjusted index, chain segment) at the close of day t; (None, None) outside the sample or on a broken day."""
        if t < -1 or t >= self.n:
            return None, None
        return self._index[code][t + 1], self._segment[code][t + 1]

    def move(self, code, start, end):
        """Adjusted close-to-close move from day `start` to day `end`, or None when it cannot be determined."""
        (a, sa), (b, sb) = self.level(code, start), self.level(code, end)
        if a is None or b is None or sa != sb:
            return None
        return b / a - 1.0

    def valid(self, code, t):
        return 0 <= t < self.n and self.returns[code][t] is not None and t not in self.broken.get(code, ())

    def sigma(self, code, t):
        values = list(self.history.get(code, ())) + [self.returns[code][u] for u in range(max(t, 0)) if self.valid(code, u)]
        return statistics.stdev(values) if len(values) >= self.p["min_history"] else None

    def adaptive(self, code, t):
        """Stock-specific threshold from data up to the day before t; None when the history is too short."""
        sigma = self.sigma(code, t)
        if sigma is None:
            return None
        return min(self.p["adaptive_cap"], max(self.p["adaptive_floor"], self.p["adaptive_k"] * sigma * math.sqrt(self.p["window"])))

    # ---- events -------------------------------------------------------------------------------------------------
    def onset(self, code, crossing):
        """Start of the decline: the day after the highest adjusted close in the look-back days before the first crossing
        (the latest such day on a tie). None when the look-back meets a break in the price chain."""
        _, segment = self.level(code, crossing)
        best, peak = None, None
        for t in range(max(-1, crossing - self.p["onset_lookback"]), crossing):
            level, seg = self.level(code, t)
            if level is None or seg != segment:
                return None
            if best is None or level >= best:
                best, peak = level, t
        return None if peak is None else peak + 1

    def rounds(self, code, threshold=None, threshold_at=None, window=None):
        """Every decline of the month as one event, on the whole series.

        A window ending on day e starts at the close of day e - N (from day -1 on). With threshold_at(code, start) the
        threshold in force on the window's start day is used, otherwise the constant `threshold` (default: uniform).
        Crossing days no more than N days apart are one decline. Each event carries first, last, depth, onset, theta
        (at the first crossing), censored (may continue a decline from before the sample) and truncated (the look-back
        for the start leaves the sample).
        """
        n = window or self.p["window"]
        constant = self.p["uniform"] if threshold is None else threshold
        key = (code, constant, n) if threshold_at is None else None
        if key in self._rounds:
            return self._rounds[key]
        out = []
        for end in range(n - 1, self.n):
            theta = constant if threshold_at is None else threshold_at(code, end - n)
            move = self.move(code, end - n, end)
            if theta is None or move is None or not -move > theta + TOLERANCE:
                continue
            if out and end - out[-1]["last"] <= n:
                out[-1]["last"] = end
                out[-1]["depth"] = min(out[-1]["depth"], move)
            else:
                out.append({"code": code, "first": end, "last": end, "depth": move, "theta": theta})
        for event in out:
            event["onset"] = self.onset(code, event["first"])
            event["censored"] = event["first"] <= 2 * n - 2      # a crossing just before the sample could belong to the same decline
            event["truncated"] = event["first"] - self.p["onset_lookback"] < -1
        if key is not None:
            self._rounds[key] = out
        return out

    # ---- state known before the close of T ------------------------------------------------------------------------
    def recent(self, code, t):
        """Move over the five trading days up to the close of the day before t."""
        return self.move(code, t - 1 - self.p["weak_days"], t - 1)

    def weak(self, code, t):
        """Visibly weak on the evidence up to the day before t; a stock whose recent move is unknown counts as weak."""
        recent = self.recent(code, t)
        last = self.returns[code][t - 1] if self.valid(code, t - 1) else None
        # "Above -5%" and "above -3%" are strict: a move that equals the bound up to rounding error counts as weak.
        return (recent is None or recent <= self.p["weak_cumulative"] + TOLERANCE
                or (last is not None and last <= self.p["weak_last_day"] + TOLERANCE))

    def pool(self, t):
        return [code for code in self.codes if self.valid(code, t - 1) and self.sigma(code, t) is not None
                and code in self.industry and self.recent(code, t) is not None]

    def sellable(self, code, t):
        """Checked after the fact: the stock traded on t and did not close at its lower limit."""
        return self.valid(code, t) and (self.volume.get(code, {}).get(t) or 0) > 0 and (code, t) not in self.locked

    def determinable(self, code, t, window=None):
        """Whether every window of the observation period after t can be judged."""
        n = window or self.p["window"]
        last = t + self.p["horizon"]
        return last <= self.n - 1 and all(self.move(code, end - n, end) is not None for end in range(t + n, last + 1))

    # ---- features, all from the day before t or earlier ------------------------------------------------------------
    def _ratio_to_past(self, series, code, t, difference=False):
        values = series.get(code, {})
        current = values.get(t - 1)
        before = [values[u] for u in range(t - 1) if values.get(u) is not None]
        if current is None or not before:
            return None
        center = statistics.median(before)
        if difference:
            return current - center
        return current / center if center > 0 else None

    def outflow(self, code, t):
        rows = self.flow.get(code)
        if not rows:
            return None
        stop = self.flow_offset + t        # position of day t in the flow list
        picked = [row for row in rows[max(0, stop - self.p["flow_days"]):stop] if row]
        turnover = sum(row[1] for row in picked)
        return -sum(row[0] for row in picked) / turnover if picked and turnover > 0 else None

    def peers(self, code):
        """Fine-industry peers without the stock itself: the third-level industry, or the second level when it has fewer than five others."""
        if self._peers is None:
            third, second = defaultdict(list), defaultdict(list)
            for other, levels in self.industry.items():
                if other in self.returns:
                    third[tuple(levels[:3])].append(other)
                    second[tuple(levels[:2])].append(other)
            self._peers = (third, second)
        levels = self.industry.get(code)
        if not levels:
            return []
        group = self._peers[0][tuple(levels[:3])]
        if len(group) - 1 < 5:
            group = self._peers[1][tuple(levels[:2])]
        return [other for other in group if other != code] if len(group) - 1 >= 5 else []

    def features(self, t, pool):
        spread = {code: self._ratio_to_past(self.spread, code, t) for code in pool}
        flow = {code: self.outflow(code, t) for code in pool}
        imbalance = {code: self._ratio_to_past(self.imbalance, code, t, difference=True) for code in pool}
        in_pool = set(pool)

        def peer_median(values, code):
            seen = [values[other] for other in self.peers(code) if other in in_pool and values.get(other) is not None]
            return statistics.median(seen) if len(seen) >= 5 else None
        return {"spread": spread, "outflow": flow, "imbalance": imbalance,
                "filing": {code: 1.0 if self.filings.get((code, t)) else 0.5 for code in pool},
                "peer_spread": {code: peer_median(spread, code) for code in pool},
                "peer_outflow": {code: peer_median(flow, code) for code in pool}}

    @staticmethod
    def percentile(values):
        """Rank in (0, 1] among the stocks that have the value; 0.5 for a stock without it."""
        present = sorted((value, code) for code, value in values.items() if value is not None)
        ranks, position = {}, 0
        while position < len(present):     # ties share the mean rank
            stop = position
            while stop + 1 < len(present) and present[stop + 1][0] == present[position][0]:
                stop += 1
            for i in range(position, stop + 1):
                ranks[present[i][1]] = ((position + stop) / 2 + 1) / len(present)
            position = stop + 1
        return {code: ranks.get(code, 0.5) for code in values}

    def lists(self, t, depth=None):
        """The day's rankings from information up to the day before t; a list of size K is the first K of a ranking.

        Ties are ordered by a fixed hash of the code and the date. `ties` gives, per ranking and for the default K, how
        many candidates share the score at the cut-off.
        """
        depth = depth or self.p["list_size"]
        pool = self.pool(t)
        sigma = {code: self.sigma(code, t) for code in pool}
        recent = {code: self.recent(code, t) for code in pool}
        strong = [code for code in pool if not self.weak(code, t)]
        feats = self.features(t, pool)
        rank = {name: self.percentile(values) for name, values in feats.items() if name != "filing"}
        own = {code: (rank["spread"][code] + rank["outflow"][code] + rank["imbalance"][code] + feats["filing"][code]) / 4 for code in pool}
        cross = {code: (4 * own[code] + rank["peer_spread"][code] + rank["peer_outflow"][code]) / 6 for code in pool}
        day = self.days[t]
        size = self.p["list_size"]
        rankings, ties = {}, {}

        def add(name, codes, key, reverse=True):
            ordered = sorted(codes, key=lambda c: ((-key[c] if reverse else key[c]), tie_key(c, day)))
            rankings[name] = ordered[:depth]
            ties[name] = sum(1 for c in codes if key[c] == key[ordered[size - 1]]) if len(ordered) >= size else None
        add("volatility", pool, sigma)
        add("recent_fall", pool, recent, reverse=False)
        add("own", strong, own)
        add("cross", strong, cross)
        add("volatility_strong", strong, sigma)
        add("recent_fall_strong", strong, recent, reverse=False)
        return {"pool": pool, "strong": strong, "lists": rankings, "ties": ties,
                "scores": {"own": own, "cross": cross, "sigma": sigma, "recent": recent}, "ranks": rank, "features": feats}

    # ---- outcome of one warning ----------------------------------------------------------------------------------
    def outcome(self, code, t, threshold, window=None):
        """Class of a warning on day t judged with a threshold locked on that day.

        Precedence: unsellable, undetermined, early, late, none. The decline that decides is the one, on the whole
        series, that holds the earliest crossing window starting no earlier than t; its first crossing and its start are
        taken from the whole series, so a decline under way before t is never early.
        """
        n = window or self.p["window"]
        if threshold is None:
            return {"class": "undetermined", "fall_seen": False}
        if not self.sellable(code, t):
            return {"class": "unsellable"}
        last = t + self.p["horizon"]
        unknown, falls, rise = last > self.n - 1, [], False
        for end in range(t + n, min(last, self.n - 1) + 1):
            move = self.move(code, end - n, end)
            if move is None:
                unknown = True
            elif -move > threshold + TOLERANCE:
                falls.append(end)
            elif move > threshold + TOLERANCE:
                rise = True
        out = {"rise": rise, "fall_seen": bool(falls), "t_return": self.returns[code][t]}
        if unknown:
            return {"class": "undetermined", **out}
        if not falls:
            return {"class": "none", **out}
        event = next(e for e in self.rounds(code, threshold=threshold, window=n) if e["first"] <= falls[0] <= e["last"])
        if event["onset"] is None:
            return {"class": "undetermined", **out}
        weak = self.weak(code, t)
        lead = event["onset"] - t
        early = lead >= self.p["lead"] and not weak
        return {"class": "early" if early else "late", "first": event["first"], "onset": event["onset"], "lead": lead, "weak": weak,
                "strict": early and out["t_return"] > self.p["weak_last_day"] + TOLERANCE, **out}

    # ---- events against lists ------------------------------------------------------------------------------------
    def admissible(self, event, warning_days):
        """Warning days on which a warning for this event would be early: at least `lead` days before the start, with
        the first crossing inside the observation period."""
        if event["onset"] is None:
            return []
        return [t for t in warning_days if t <= event["onset"] - self.p["lead"] and event["first"] <= t + self.p["horizon"]]

    def eligible(self, event, warning_days, strong, window=None):
        """Admissible days on which the stock was in the pool, not weak, sellable and determinable; strong[t] is a set."""
        code = event["code"]
        return [t for t in self.admissible(event, warning_days)
                if code in strong[t] and self.sellable(code, t) and self.determinable(code, t, window)]


def tally(outcomes):
    """Counts by class and rates. `judged` holds the warnings that are sellable and determinable.

    *_rate uses judged warnings, *_all every warning. The *_wide rates add the undeterminable warnings back: one with a
    fall seen counts as a fall that is not early, one without counts as no fall.
    """
    counts = Counter(o["class"] for o in outcomes)
    judged = counts["early"] + counts["late"] + counts["none"]
    decided = [o for o in outcomes if o["class"] in ("early", "late", "none")]
    rises = sum(1 for o in decided if o.get("rise"))
    strict = sum(1 for o in decided if o.get("strict"))
    lead = {k: sum(1 for o in decided if o["class"] in ("early", "late") and not o["weak"] and o["lead"] >= k) for k in (1, 3)}
    seen = sum(1 for o in outcomes if o["class"] == "undetermined" and o.get("fall_seen"))
    wide = judged + counts["undetermined"]
    total = len(outcomes)

    def share(a, b):
        return a / b if b else None
    return {"warnings": total, **{name: counts[name] for name in CLASSES}, "judged": judged,
            "early_rate": share(counts["early"], judged), "fall_rate": share(counts["early"] + counts["late"], judged),
            "rise_rate": share(rises, judged), "strict": strict, "strict_rate": share(strict, judged),
            "lead1": lead[1], "lead3": lead[3], "lead1_rate": share(lead[1], judged), "lead3_rate": share(lead[3], judged),
            "early_all": share(counts["early"], total), "fall_all": share(counts["early"] + counts["late"], total),
            "early_wide": share(counts["early"], wide), "fall_wide": share(counts["early"] + counts["late"] + seen, wide)}


def resampling_spread(per_day_a, per_day_b, draws=1000, seed=20261207):
    """Spread of the difference in a rate between two lists when whole warning days are redrawn, the same days for both.

    per_day_x maps a warning day to (hits, judged). With few days whose observation periods overlap this is not a
    confidence interval.
    """
    days = sorted(per_day_a)
    rng = random.Random(seed)
    values = []
    for _ in range(draws):
        picked = [rng.choice(days) for _ in days]
        rate = []
        for table in (per_day_a, per_day_b):
            hits, judged = sum(table[d][0] for d in picked), sum(table[d][1] for d in picked)
            rate.append(hits / judged if judged else None)
        if None not in rate:
            values.append(rate[0] - rate[1])
    values.sort()
    if not values:
        return None
    return [values[int(0.025 * (len(values) - 1))], values[int(0.975 * (len(values) - 1))]]
