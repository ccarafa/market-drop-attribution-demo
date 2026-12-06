"""Write data/roadmap.json: recent updates, the make-up of the down-beyond-5% attribution, and a requirement-by-requirement
comparison between the early-warning research description and what this site already does.

Every number is read from the published attribution index and shards; nothing is estimated here. The two figures of the
earlier next-day warning study are quoted from the research site's price-volume page and labelled as such. The
requirement texts are a paraphrase in neutral words; no person or institution is named.

Usage: python tools/build_roadmap.py
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_real_study as study  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NEW_KINDS = ("chain_shock", "chain_industry", "news_fine", "lead_chain_prev", "lead_chain_filing", "lead_peer_cluster_prev",
             "lead_chain_industry_prev", "lead_own_prev")
EARLIER_WARNING = {"source": "研究站点“量价前兆”页（2026 年 9 月）", "precision_fixed_threshold": 0.1756, "recall_fixed_threshold": 0.0903,
                   "precision_top5": 0.2478, "recall_top5": 0.1809, "test_dates": 7}


def same_direction(feature, direction):
    tag = feature.split(":")[1]
    return tag == "neu" or (tag in ("down", "neg")) == (direction < 0)


def makeup(index):
    """Mean share of each component over the down-beyond-5% events; each event's components add to one."""
    families = {k: v["label"] for k, v in index["families"].items()}
    mass, credited, by_date = Counter(), Counter(), Counter()
    events = 0
    for path in sorted((ROOT / "data/attribution/events").glob("2026????-5.json")):
        shard = json.loads(path.read_text(encoding="utf-8"))
        for event in shard["events"]:
            if event["r"] >= 0:
                continue
            events += 1
            by_date[event["date"]] += 1
            shares = event["shares"]
            parts = Counter({"全市场共同因素": shares[0], "行业共同因素": shares[1], "细分同行共同因素": shares[2]})
            seen = set()
            for cause in event["causes"]:
                kind = cause["f"].split(":")[0]
                if cause["f"] == "flow":
                    name = "成交与盘口，有异常信号" if cause.get("signals") else "成交与盘口，没有任何信号"
                elif kind == "anno":
                    name = "本公司公告"
                else:
                    name = {"peer_cluster": "细分同行集中大跌", "news_industry_regulator": "行业监管或政策报道", "news_company": "直接提及本股的文章"}.get(kind, kind)
                parts[name] += cause["p"]
                if cause["p"] > 0:
                    seen.add(name)
            credited.update(seen)      # one count per event, however many causes of that kind it has
            mass.update(parts)
    rows = [{"name": name, "share": value / events, "credited_in": credited[name] / events if name in credited else None}
            for name, value in mass.most_common()]
    market = {m["date"]: m["sample_median_return"] for m in index["market_by_date"]}
    top = [{"date": day, "events": count, "share": count / events, "market_median": market.get(day)} for day, count in by_date.most_common(2)]
    return {"events": events, "rows": rows, "total": sum(r["share"] for r in rows), "top_dates": top, "top_dates_share": sum(t["share"] for t in top)}


def tests(index):
    """The version-3 tests as published in the calibration tables."""
    labels = index["feature_labels"]
    tested = admitted = 0
    for table in index["calibration"].values():
        for feature, entry in table["features"].items():
            if feature.split(":")[0] in NEW_KINDS and same_direction(feature, table["direction"]):
                tested += 1
                admitted += bool(entry.get("admitted"))
    rows = []
    for kind, down, up in (("chain_shock", "down", "up"), ("chain_industry", "down", "up"), ("lead_chain_prev", "down", "up"),
                           ("lead_chain_filing", "neg", "pos"), ("lead_peer_cluster_prev", "down", "up"),
                           ("lead_chain_industry_prev", "down", "up"), ("lead_own_prev", "down", "up")):
        cells = {}
        for key, tag in (("down:0.05", down), ("up:0.05", up)):
            entry = index["calibration"][key]["features"][f"{kind}:{tag}"]
            cells[key.split(":")[0]] = {"pooled": entry["likelihood_ratio"], "credit": entry["credit_ratio"], "interval": entry.get("interval"),
                                        "admitted": bool(entry.get("admitted")), "reason": entry.get("reason")}
        rows.append({"feature": kind, "label": labels[f"{kind}:{down}"], **cells})
    related = {key.split(":")[0]: {"earlier": entry["earlier_rule"]["credit_ratio"], "now": entry["credit_ratio"], "admitted": bool(entry["admitted"])}
               for key, name in (("down:0.05", "related_shock:down"), ("up:0.05", "related_shock:up"))
               for entry in [index["calibration"][key]["features"][name]]}
    return {"tested": tested, "admitted": admitted, "rows": rows, "related_company": related}


def requirements(numbers):
    """Paraphrase of what the early-warning research description asks for, set against the present state of this site."""
    sample, earlier = numbers["sample"], EARLIER_WARNING
    return [
        {"topic": "研究对象与样本", "asks": "沪深两市全部 A 股，不含北交所；保留研究期间后来退市的股票；结果按年份报告。",
         "now": (f"只有 2026 年 7 月的 {sample['dates']} 个交易日、{sample['stocks']:,} 个股票代码，"
                 + (f"其中 {sample['beijing']:,} 个是北交所代码。" if sample["beijing"] else "都是沪深两市的代码，没有北交所。")
                 + "没有其他月份，也没有退市股票的历史。"),
         "can_do": "从样本中去掉北交所代码，重算现有统计。" if sample["beijing"] else "股票范围已经符合；时间跨度是缺口。", "needs": "多年的复权日行情（含已退市股票）和历史时点的行业分类。", "status": "missing"},
        {"topic": "急跌事件的定义", "asks": "观察期内任一段若干个交易日的收盘跌幅超过门槛即为急跌，同一轮下跌只计一次；单日暴跌可以作为补充事件类型。跌幅按复权收盘价计算，后续行情不足以判定的样本单独列出，不当作没有事件。",
         "now": "本站的事件是单日涨跌严格超过 2%、3%、5%，以及盘中五分钟回撤穿越 5%，相当于补充类型。没有多日窗口事件，没有起跌日，价格也没有复权。",
         "can_do": "写出多日窗口事件、起跌日和“同一轮只计一次”的识别程序，在 7 月样本上试跑，只用来验证程序。", "needs": "门槛的校准需要多年历史和复权价格。", "status": "partial"},
        {"topic": "两种跌幅门槛", "asks": "主口径是个股自适应门槛：按每只股票自身过去的波动和跌幅逐日确定，只用到前一交易日为止的历史，一条预警在整个观察期内锁定当日的门槛。对照口径是全市场统一的固定门槛，在训练期确定后不变。两种口径分别报告。两种门槛校准的都是历史上发生急跌的观察期所占的比例，与模型的命中率无关。",
         "now": "只有 2%、3%、5% 三个统一的单日门槛，没有自适应门槛，也没有按“发生急跌的观察期占比”做过校准。",
         "can_do": "写出自适应门槛的计算程序，并用单元测试保证它只用到前一交易日为止的数据。", "needs": "校准两种门槛需要多年历史。", "status": "missing"},
        {"topic": "预警时点与可用信息", "asks": "每天在收盘前的固定时点确定并保存预警名单，只用那一刻已经公开的信息；当日收盘价不作输入。",
         "now": "早先的日度模型在 16:00 之后出结果，用了当日全天数据。归因证据已经按发布时间分成开盘前、盘中、收盘后三段。",
         "can_do": "用现有的五分钟 K 线把特征截到收盘前的固定时点，名单改在收盘前生成并存档。", "needs": "不需要新数据。", "status": "partial"},
        {"topic": "两个简单基准与等量比较", "asks": "新方法要在同一时点、同一股票池、每日预警数量完全相同的条件下，与“历史波动率最高”和“近期跌幅最大”两份名单比较。",
         "now": "没有做过这项比较。", "can_do": "在现有样本上生成两份基准名单和同等数量的模型名单，把比较程序写定。", "needs": "要得出结论需要多年数据。", "status": "missing"},
        {"topic": "提前发现的认定", "asks": "一条预警同时满足三项才算提前发现：早于起跌日至少 5 个交易日；预警时股票尚未明显走弱且可以卖出；事后结果确实是晚些时候才发生的急跌。提前天数从起跌日倒推，不从首次超过门槛的日期倒推。短周期的预测也有帮助，但不算提前发现。停牌、封跌停或无法核实能否卖出的预警单独列出。",
         "now": "早先的模型预测次日或未来 30 分钟是否大跌，属于短周期任务。版本 3 的开盘前信号显示，扣掉本股自己前一日的涨跌后，同行与上下游的信息没有提前量。",
         "can_do": f"{sample['dates']} 个交易日放不下“提前 5 日再加数周观察期”的检验，现有样本做不了。", "needs": "多年数据。", "status": "missing"},
        {"topic": "区分方向", "asks": "被预警的股票如果同样经常大涨，说明信号可能只是筛出了高波动股票，而不是识别了下跌方向。",
         "now": "归因系统对上涨和下跌分别统计，但没有检查过预警名单里大涨的比例。", "can_do": "对现有的日度预警名单统计随后大涨与大跌各占多少。", "needs": "不需要新数据。", "status": "partial"},
        {"topic": "风险归因与风险说明", "asks": "识别急跌的主导因素，例如市场情绪突变、流动性枯竭、基本面恶化、交易踩踏、政策监管冲击；给出风险报告样例。",
         "now": "归因系统版本 3 把每次异动分解为全市场、行业、细分同行和个股特有部分，并列出公告、文章、同行联动、资金流向与盘口证据。",
         "can_do": "把现有证据归并到这五类驱动因素，按市值和行业分组报告；为预警名单里的股票生成风险说明样例。", "needs": "基本面一类还需要财务与业绩预告数据。", "status": "partial"},
        {"topic": "跨股票的线索", "asks": "可以考察跨股票的信息，例如不含本股的同行流动性，并比较同一模型加入这类信息前后的表现。",
         "now": "版本 3 检验了细分同行、披露的上下游公司和有往来行业的联动，包括它们在前一交易日和开盘前的版本。", "can_do": "计算不含本股的同行价差与盘口失衡，作为新特征做加入前后的对比。", "needs": "不需要新数据。", "status": "partial"},
        {"topic": "检验设计", "asks": "训练、验证、测试按时间先后划分，规则和参数在验证期确定，进入测试期后不再改动；不用前视信息；先独立列出急跌事件，再核对预警，没被预警的记为漏报，不事后挪动预警日期；按年份报告；估计不确定性时考虑相邻交易日的相关性。",
         "now": f"早先的量价研究按时间划分了训练、验证和测试，但测试期只有 {earlier['test_dates']} 个交易日。归因检验用了按交易日分层和按交易日整群重抽样。",
         "can_do": "把“先列事件、再核对预警、漏报计入”的流程写成固定程序，规则在看结果之前写定并交独立复核。", "needs": "多年数据。", "status": "partial"},
        {"topic": "预警准确率", "asks": "课题说明提出预警准确率 80% 以上，并注明有待评估；同时写明“相对基准没有稳定改善”也是可以接受的结论。",
         "now": f"早先预测次日跌超 5% 的日度模型，命中率是 {earlier['precision_fixed_threshold']:.2%}，每日只取排序最前 5% 时是 {earlier['precision_top5']:.2%}。事件定义与课题说明不同，两者不能直接比较。",
         "can_do": "命中率取决于急跌有多常见和每天预警多少只，应当与两个基准在同等数量下的命中率一起报告。", "needs": "多年数据。", "status": "missing"},
        {"topic": "方法方向", "asks": "方向包括文本与时序数据的融合、从高噪声数据里提取有前瞻性的弱信号，以及稀有事件的建模，例如深度时序网络、时序基础模型、极值理论、代价敏感学习和动态阈值。具体因子、模型和参数由课题组决定。",
         "now": "归因系统用了公告与文章的标题、发布时间和分类，没有用正文。早先的量价研究用的是日度与五分钟的量价特征和常规的分类模型。",
         "can_do": "把公告与文章的分类特征按预警时点截断后并入量价特征，比较加入前后的表现。", "needs": "文章与公告正文；多年数据。", "status": "partial"},
        {"topic": "交付成果", "asks": "个股急跌事件的定义说明和历史事件库；预警方法及可复现的实现；每日预警名单和对应的基准名单；实证报告，含与基准的对比、逐年结果、稳健性检验、适用边界和失效情形；风险归因分析和风险报告样例。",
         "now": "已有的是 2026 年 7 月的单日事件库、归因方法说明和可复现的构建程序。没有多日急跌事件库，没有按课题口径生成的每日预警名单和基准名单。",
         "can_do": "先把事件库、名单和基准名单的文件格式定下来，在 7 月样本上生成样例。", "needs": "多年数据。", "status": "missing"},
        {"topic": "二期：主要指数与市场整体", "asks": "把框架扩展到主要指数和市场整体，研究风险在个股、指数和市场之间的传导。",
         "now": f"归因中的全市场共同因素平均占跌超 5% 事件的 {numbers['market_share']:.1%}；事件最多的两个交易日合计占 {numbers['top_dates_share']:.1%}。这些大跌日为什么跌，目前只有文章标题给出的线索。",
         "can_do": "改进大跌日宏观背景的选取，按标题中的行情用语挑出当日的市场评述。", "needs": "指数、股指期货与海外市场行情，文章正文。", "status": "missing"},
    ]


def build():
    index = json.loads((ROOT / "data/attribution/index.json").read_text(encoding="utf-8"))
    composition, tested = makeup(index), tests(index)
    codes = list(index["stocks"])
    market_share = next(r["share"] for r in composition["rows"] if r["name"] == "全市场共同因素")
    numbers = {"sample": {"stocks": len(codes), "dates": len(index["summary"]["dates"]), "beijing": sum(code[0] in "489" for code in codes)},
               "market_share": market_share, "top_dates_share": composition["top_dates_share"]}
    chain = index["metadata"]["supply_chain"]
    document = {
        "schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attribution_version": index["metadata"]["version"], "numbers": numbers,
        "updates": [
            {"date": "2026-12-07", "title": "对照预警研究的课题说明，列出现状与可做的更新", "text": "本页新增。课题要研究的是：在股票尚未明显走弱、持有人仍能卖出时，提前指出它在未来几周更可能急跌，并与两个简单基准在同等预警数量下比较。早于起跌日至少 5 个交易日，是认定“提前发现”的三项条件之一。"},
            {"date": "2026-12-02", "title": "归因系统版本 3：检验上下游与开盘前信号",
             "text": f"接入披露的上市客户与供应商关系 {chain['pairs_in_sample']:,} 对，覆盖 {chain['stocks_with_partner']:,} 只样本股。规则在看结果之前写定，含基准在内的 {tested['tested']} 项检验中，{'没有一项' if not tested['admitted'] else str(tested['admitted']) + ' 项'}达到计入标准。"},
            {"date": "2026-12-02", "title": "对上一版的更正", "text": "文章共同提及的关联公司改为只在有同类关系的股票之间比较，不再计入原因；退到二级行业的股票改用整个二级行业作同行；同一件事的多个证据只计一次。"},
            {"date": "2026-11-12", "title": "归因系统版本 2：细分同行", "text": "采用申万行业分类的公开文件，收益分解增加细分同行一层，同行集中异动计为联动原因。"},
        ],
        "makeup": composition, "tests": tested, "earlier_warning": EARLIER_WARNING,
        "requirements": requirements(numbers),
        "doable_now": [
            "把预警名单改在收盘前的固定时点生成并存档，特征只用到那一刻。",
            "生成“历史波动率最高”和“近期跌幅最大”两份基准名单，与模型名单保持每日数量相同。",
            "写出多日窗口急跌、起跌日和“同一轮只计一次”的识别程序，先列事件清单，再核对预警。",
            "检查预警名单里随后大涨与大跌的比例，判断信号有没有方向。",
            "加入不含本股的同行流动性，做加入前后的对比。",
            "把归因证据归并到五类驱动因素，生成风险说明样例。",
        ] + (["从样本中去掉北交所代码。"] if numbers["sample"]["beijing"] else []),
        "needs_data": [
            {"item": "多年的复权日行情，含已退市股票", "why": "事件门槛的校准、提前 5 个交易日的检验、按年份报告都依赖它。现有样本只有一个月。"},
            {"item": "历史时点的行业分类", "why": "避免用后来的行业归属解释以前的事件。"},
            {"item": "完整的供应链数据", "why": "现有关系多数披露于 2018 至 2020 年；“客户大幅波动、供应商跟随”的探索性发现需要在新数据上事先登记再检验。"},
            {"item": "财务与业绩预告数据", "why": "用于“基本面恶化”这一类驱动因素。"},
            {"item": "指数、股指期货与海外市场行情，文章正文", "why": "用于二期，以及解释全市场大跌日。"},
        ],
        "boundaries": [
            "本页的数字全部来自 2026 年 7 月一个月的样本，是样本内的统计，不是预警能力的证据。",
            "“现在能做”的各项在一个月的样本上只能验证程序是否正确，得不出方法好坏的结论。",
            "课题说明不要求预知某个负面消息何时出现，也不要求证明某个因素导致了下跌；它要求只用预警当时已公开的信息事先标出风险，事后用明确、可复现的价格标准检验。",
            "课题说明的内容在这里是转述，以原文为准。",
        ],
    }
    return study.write_json(ROOT / "data" / "roadmap.json", document), document


def main():
    result, document = build()
    print(json.dumps({**result, "requirements": len(document["requirements"]), "tested": document["tests"]["tested"],
                      "admitted": document["tests"]["admitted"], "events": document["makeup"]["events"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
