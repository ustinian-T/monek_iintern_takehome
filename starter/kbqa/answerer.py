"""组装回答：数字来自工具结果，文档事实来自检索到的原文。"""

from __future__ import annotations

import time
import re
from dataclasses import replace
from itertools import pairwise, product
from datetime import date
from typing import Optional

from . import render
from .docfacts import DocFacts, carries
from .entities import PAYMENT_WORDS, FACT_TOPICS, normalise, Catalog, expected_value_kind, focus_kinds
from .hybrid import HybridAnswers
from .planner import Plan
from .retriever import Retriever, SearchResult
from .schemas import Answer
from .tokenizer import content_tokens, tokenize

#: 拒答闸门。两个互补的信号：
#: `vocab` —— 问题里的词有多少在整个知识库的词表里出现过（“工资”“下雨”一个都找不到）；
#: `top_score` —— 检索最高分，衡量“有没有哪篇文档确实在谈这件事”。
#: 阈值是拿几十句话试出来的，偏保守，宁可少答也不要硬答。
VOCAB_HARD_GATE = 0.25
VOCAB_SOFT_GATE = 0.45
RETRIEVAL_SOFT_GATE = 12.0
#: 问得太泛时的反问阈值：检索连一个像样的命中都没有。
CLARIFY_SCORE = 8.0


class Answerer(HybridAnswers):
    def __init__(
        self,
        tools,
        retriever: Retriever,
        catalog: Catalog,
        today: date,
        data_period: dict,
        facts: Optional[DocFacts] = None,
    ):
        self.tools = tools
        self.retriever = retriever
        self.catalog = catalog
        self.today = today
        self.data_period = data_period
        self.facts = facts or DocFacts(retriever.index)

    # -- 基础设施 ---------------------------------------------------------------

    def _call(self, evidence: list[dict], name: str, **params) -> dict:
        result = getattr(self.tools, name)(**params)
        trimmed = result
        if name == "daily_metrics" and "metric" not in params and len(result.get("days", [])) > 31:
            trimmed = {"days": result["days"][:31], "days_total": len(result["days"])}
        evidence.append({"tool": name, "params": params, "result": trimmed})
        return result

    def _scope(self, plan: Plan, window=None) -> str:
        window = window or plan.window
        store = (
            "%s %s" % (plan.store_id, self.catalog.store_name(plan.store_id))
            if plan.store_id
            else "全部门店"
        )
        product = self.catalog.product_name(plan.product_id) if plan.product_id else ""
        return render.scope_label(window, store, product)

    def _doc_block(self, plan: Plan, result: SearchResult, limit: int = 2) -> tuple[str, list[dict], float]:
        """从检索结果里取事实：返回（正文、引用、置信度）。

        候选句在全部命中文档之间统一排序，分数接近时以生效日期更新的为准——
        营业时间总表和后来的调整通知会给出互相矛盾的时间，要用新的那一份。
        """
        candidates = self._candidates(plan, result, require_value=True)
        if not candidates:
            candidates = self._candidates(plan, result, require_value=False)
        candidates.sort(key=lambda item: (round(item["score"], 2), item["effective_from"]), reverse=True)
        lines: list[str] = []
        citations: list[dict] = []
        used_terms: set[str] = set()
        best_score = candidates[0]["raw"] if candidates else 0.0
        # 制度日期只用来选版，不能让仅重复日期的活动或通知成为补充引用。
        query_terms = set(content_tokens(result.policy_topic or plan.search_query))
        best = candidates[0]["score"] if candidates else 0.0
        # 同一制度可能分别写折率和叠加限制。每条结论独立核对原文，
        # 只为尚未回答的焦点追加引用，允许另一篇制度补充，避免拼接成原文中不存在的句子。
        pending = set(focus_kinds(plan.standalone)) & {"discount", "stack"}
        if len(pending) < 2:
            pending.clear()
        for candidate in candidates:
            same = any(candidate["doc_id"] == cited["doc_id"] for cited in citations)
            extra = {kind for kind in pending if carries(kind, candidate["sentence"])}
            if citations and pending and not extra:
                continue
            if same and not extra:
                continue
            # 第二条引用必须确实有分量，否则宁可只引一条，别“什么都引一遍”。
            if citations and not extra and candidate["score"] < 0.6 * best:
                continue
            new_terms = set(tokenize(candidate["sentence"])) & query_terms
            if citations and not extra and not (new_terms - used_terms):
                continue
            unit = candidate["unit"]
            if "reason" in focus_kinds(plan.standalone):
                unit = self.facts.extend_to_cause(unit)
            citation = self.facts.cite(candidate["doc_id"], unit.text)
            if citation is None:
                continue
            pending -= extra
            used_terms |= new_terms
            lines.append(
                "%s《%s》%s：%s"
                % (
                    candidate["doc_id"],
                    candidate["meta"].get("title", ""),
                    self.facts.version_note(candidate["meta"]),
                    self.facts.render(candidate["doc_id"], unit.text),
                )
            )
            citations.append(citation)
            if len(citations) >= limit:
                break
        if plan.slots.get("historical") and citations:
            # 多次换版后直接后继可能也已废止，只有核实适用性后才提示现行版。
            successor = self.retriever.current_successor(citations[0]["doc_id"], plan.store_id)
            if successor:
                lines.append(
                    "这一版已经废止，现行规定见 %s《%s》。"
                    % (successor, self.retriever.index.docs_meta.get(successor, {}).get("title", ""))
                )
        want = expected_value_kind(plan.standalone)
        if len(citations) > 1 and want and all(carries(want, c["quote"]) for c in citations):
            dates = [
                self.retriever.index.docs_meta.get(cited["doc_id"], {}).get("effective_from") or ""
                for cited in citations
            ]
            if dates[0] and dates[1] and dates[0] > dates[1]:
                lines.append("两份文档口径不一致时，以生效日期更新的 %s 为准。" % citations[0]["doc_id"])
        return "\n".join(lines), citations, best_score

    def _supports_fact(self, plan, hit, unit):
        topic = plan.slots.get("fact_topic")
        if not topic:
            return True
        _, markers, value_kind = FACT_TOPICS[topic]
        text = unit.text.lower()
        title = hit.meta.get("title", "").lower()
        context = " ".join([title, *unit.header, text]).lower()
        if not any(marker in context for marker in markers) or not carries(value_kind, unit.text):
            return False
        # 单一主体可以由标题或同篇正文给出（例如英文赔付邮件）；多主体表格必须核对本行。
        doc = self.retriever.index.texts[hit.doc_id]
        for kind, target in (("product", plan.product_id), ("store", plan.store_id)):
            if not target:
                continue
            row_ids, _ = self.catalog.selections(unit.text, kind)
            if row_ids:
                if target not in row_ids:
                    return False
                continue
            doc_ids, _ = self.catalog.selections(title + " " + doc, kind)
            if kind == "store" and not doc_ids and plan.product_id:
                continue  # 全店适用的商品说明可以回答带门店的商品问题。
            declared = hit.meta.get("stores") if kind == "store" and hit.meta.get("stores_explicit") else []
            if target not in (declared or []) and doc_ids != [target]:
                return False
        return True

    def _candidates(self, plan: Plan, result: SearchResult, require_value: bool) -> list[dict]:
        """把各文档的候选句放在一起比较，按检索分数的相对高低加权。"""
        candidates: list[dict] = []
        top_score = max((hit.score for hit in result.hits), default=0.0) or 1.0
        for hit in self.answerable_hits(plan, result):
            meta = self.retriever.index.docs_meta.get(hit.doc_id, {})
            ranked = self.facts.rank(
                result.policy_topic or plan.search_query, hit.doc_id, limit=3, require_value=require_value,
                accepts=lambda unit: self._supports_fact(plan, hit, unit)
            )
            # KB-001 §5.2：周报与纪要里的**数字**是估算，问经营数字时才让位；
            # 问决议、原因、日期时，纪要就是权威出处。
            numeric = bool(plan.slots.get("metric_explicit")) and plan.needs_data
            estimate_penalty = 0.5 if (numeric and meta.get("estimates_only")) else 1.0
            if plan.slots.get("historical"):
                # 问的就是旧版：被取代的那一版才是答案，现行版让位。
                estimate_penalty *= 1.5 if meta.get("superseded_by") else 0.6
            for score, unit in ranked:
                candidates.append(
                    {
                        "score": score * (max(hit.score, 0.0) / top_score) ** 0.5 * estimate_penalty,
                        "raw": score,
                        "doc_id": hit.doc_id,
                        "meta": meta,
                        "unit": unit,
                        "sentence": unit.text,
                        "effective_from": meta.get("effective_from") or "",
                    }
                )
        return candidates

    def answerable_hits(self, plan: Plan, result: SearchResult, limit: int = 5) -> list:
        """能拿来作答的命中。

        别名词典是用来把“味噌拉面”归一成“味增拉面”的工具书，不是事实出处：
        问过敏原、问价格、问停没停售，答案都不在词典里。只有问“这两个名字是不是
        一回事”时，它才是答案。
        """
        index = self.retriever.index
        dictionaries = index.aliases.source_docs
        # 门店名或时间单位重合不足以证明制度适用。若问题中的主题词只在
        # 其他门店的规定里出现，候选至少也要覆盖其中一个，不能拿无关时长作答。
        scoped_terms = set()
        # 目标和价格会按原文逐条核对主体与单位；另一门店被过滤的文档
        # 不应靠几个共有词挡住本店有效的数字条款。
        if plan.store_id and plan.kind not in ("target", "price", "anomaly"):
            query = plan.standalone
            for start, end, _ in reversed(list(self.catalog.mentions(query, "store"))):
                query = query[:start] + " " + query[end:]
            terms = {t for t in content_tokens(query) if len(t) >= 2}
            for entry in result.filtered:
                meta = index.docs_meta.get(entry["doc_id"], {})
                if meta.get("stores_explicit") and plan.store_id not in meta["stores"]:
                    scoped_terms.update(terms.intersection(tokenize(index.texts[entry["doc_id"]])))
        def supports(hit):
            if scoped_terms and scoped_terms.isdisjoint(tokenize(hit.text)):
                return False
            if plan.product_id and not plan.slots.get("about_names"):
                # 金额、时长等焦点可跨语言命中。若证据明确指向其他商品，禁止借用。
                products, _ = self.catalog.selections(hit.text, "product")
                if products and plan.product_id not in products:
                    return False
            return True
        hits = [
            hit
            for hit in result.ranked
            if (plan.slots.get("about_names") or hit.doc_id not in dictionaries) and supports(hit)
        ]
        return hits if plan.slots.get("fact_topic") else hits[:limit]

    def _search(self, plan: Plan, window=None, trace=None) -> SearchResult:
        started = time.perf_counter()
        result = self.retriever.search(
            plan.search_query,
            top_k=12 if plan.slots.get("fact_topic") or plan.kind in ("target", "price", "anomaly") else 5,
            as_of=plan.as_of,
            store_id=plan.store_id,
            year=plan.year,
            window=window,
            numeric=bool(plan.slots.get("metric_explicit")) and plan.needs_data,
            historical=bool(plan.slots.get("historical")),
        )
        if trace is not None:
            trace.step("search", result.as_trace(), started=started)
        return result

    # -- 入口 -------------------------------------------------------------------

    def answer(self, plan: Plan, trace=None) -> Answer:
        if plan.intent in ("refusal", "clarify"):
            return Answer(answer=plan.refusal or "无法回答这个问题。", answer_type=plan.intent)
        if plan.kind in ("target", "price", "anomaly"):
            return self._answer_hybrid(plan, trace)
        if plan.intent == "doc":
            answer = self._answer_doc(plan, trace)
            return self._merge_data_side(plan, answer, trace)
        answer = self._answer_data(plan, trace)
        return self._merge_doc_side(plan, answer, trace)

    def _merge_doc_side(self, plan: Plan, answer: Answer, trace=None) -> Answer:
        """一句话里既问了数字又问了规定时，把文档那一半也答上。"""
        if not plan.slots.get("two_part") or answer.answer_type != "data":
            return answer
        body, citations, confidence = self._doc_block(plan, self._search(plan, trace=trace))
        if not citations:
            return answer
        answer.answer = answer.answer + "\n" + body
        answer.citations = citations
        answer.answer_type = "hybrid"
        return answer

    def _merge_data_side(self, plan: Plan, answer: Answer, trace=None) -> Answer:
        """文档问题里还夹着一个能查的数字时，把数字也给出来。"""
        if not plan.slots.get("two_part") or answer.answer_type != "doc" or not plan.window:
            return answer
        evidence: list[dict] = []
        result = self._call(
            evidence,
            "query_metrics",
            start=plan.window[0],
            end=plan.window[1],
            store_id=plan.store_id,
            product_id=plan.product_id,
        )
        answer.answer = render.describe_metrics(result, self._scope(plan), plan.metric) + "\n" + answer.answer
        answer.data_evidence = evidence
        answer.answer_type = "hybrid"
        return answer

    # -- 纯数据 -----------------------------------------------------------------

    def _answer_data(self, plan: Plan, trace=None) -> Answer:
        if plan.slots.get("underspecified"):
            return Answer(
                answer="没太听明白要看哪个指标、哪段时间或者哪家店。"
                "可以说得具体一点，例如“7 月 S02 的净营业额是多少”。",
                answer_type="clarify",
            )
        # 并列条件分别取数并保留每次工具调用。连续日期范围已由时间解析合为一个窗口。
        stores = plan.slots.get("stores") or [plan.store_id]
        products = plan.slots.get("products") or [plan.product_id]
        windows = plan.slots.get("windows") or [plan.window]
        evidence, lines = [], []
        ascending = any(w in plan.standalone for w in ("最低", "最少", "谁低", "哪个低"))
        if plan.kind in ("payment", "daily") and not plan.store_id and "store" not in plan.slots["cleared_filters"]:
            if re.search(r"(?:所有门店|全部门店|各(?:门|家)?店|每家店)", plan.standalone):
                stores = self.catalog.store_ids()

        if plan.kind == "summary" and len(stores) * len(products) * len(windows) > 1 and any(
            word in plan.standalone for word in ("合计", "一共", "总计", "总净营业额", "总营业额", "总销量", "总订单数")
        ):
            # 合计的每个时间段都须可查，不能把完全缺失的月份计成零。
            missing = [render.window_label(*w) for w in windows if not self._covered(w)]
            if missing:
                return Answer(answer="、".join(missing) + "超出数据范围，无法给出完整合计。", answer_type="refusal")
            filters = {}
            for name, ids in (("store", stores), ("product", products)):
                if len(ids) > 1:
                    filters[name + "_ids"] = ids
                else:
                    filters[name + "_id"] = ids[0]
            result = self._call(evidence, "query_metrics", start=min(w[0] for w in windows),
                                end=max(w[1] for w in windows), windows=windows, **filters)
            names = [self.catalog.store_name(i) for i in stores if i] or ["全部门店"]
            names.extend(self.catalog.product_name(i) for i in products if i)
            scope = "、".join(render.window_label(*w) for w in windows) + "（" + "、".join(names) + "）合计"
            lines.append(render.describe_metrics(result, scope, plan.metric))
        else:
            if len(stores) * len(products) * len(windows) > 32:
                return Answer(answer="查询组合较多，请缩小门店、商品或日期范围后分次查询。", answer_type="clarify")
            # 逐个保留门店、商品与时段。跨期比较只在同一主体内部进行。
            for store, item in product(stores, products):
                scoped = replace(plan, store_id=store, product_id=item)
                if plan.kind == "compare":
                    lines.extend(self._compare_windows(scoped, windows, evidence))
                    continue
                for window in windows:
                    scope = self._scope(scoped, window)
                    if not self._covered(window):
                        lines.append(scope + "超出数据范围。")
                        continue
                    scoped.window = window
                    lines.append(self._data_window(scoped, scope, evidence, ascending))

            # 同一期列数之后明确赢家，保留所有并列主体和空客单价的含义。
            if plan.kind == "summary" and len(windows) == 1 and len(evidence) > 1 and re.search(
                r"谁[高低多少]|哪个[高低多少]|哪家|最高|最低|最多|最少|对比|相比|比较", plan.standalone
            ):
                candidates = []
                for event in evidence:
                    value = event["result"][plan.metric]
                    params = event["params"]
                    if value is not None:
                        subject = replace(plan, store_id=params["store_id"], product_id=params["product_id"])
                        candidates.append((value, self._scope(subject)))
                if candidates:
                    best = (min if ascending else max)(v for v, _ in candidates)
                    winners = [label for v, label in candidates if v == best]
                    lines.append("各对象持平。" if len(winners) == len(evidence) else
                                 "、".join(winners) + ("更低。" if ascending else "更高。"))
        text = "\n".join(lines)
        start, end = plan.window
        if plan.slots.get("asks_why"):
            cause, citations = self._cause_block(plan, start, end, trace)
            if citations:
                return Answer(
                    answer=text + cause,
                    answer_type="hybrid",
                    citations=citations,
                    data_evidence=evidence,
                )
            text += "知识库里没有找到能解释这段时间的通知或说明，所以只能给出数字本身。"
        return Answer(answer=text, answer_type="data", data_evidence=evidence)

    def _covered(self, window):
        return window[0] <= self.data_period["end"] and self.data_period["start"] <= window[1]

    def _compare_windows(self, plan, windows, evidence):
        lines = []
        # 用相邻窗口呈现完整趋势。缺失的窗口不送进聚合，区间内真实零值仍可比较。
        for first, second in pairwise(windows):
            if self._covered(first) and self._covered(second):
                result = self._call(evidence, "compare_periods", start_a=first[0], end_a=first[1],
                                    start_b=second[0], end_b=second[1], store_id=plan.store_id,
                                    product_id=plan.product_id, metric=plan.metric)
                lines.append(render.describe_compare(result, plan.metric, self._scope(plan, first),
                                                     self._scope(plan, second)))
            else:
                for window in (first, second):
                    scope = self._scope(plan, window)
                    if self._covered(window):
                        row = self._call(evidence, "query_metrics", start=window[0], end=window[1],
                                         store_id=plan.store_id, product_id=plan.product_id)
                        lines.append(f"{scope}的{render.METRIC_LABELS[plan.metric]}为 {render.metric_value(plan.metric, row)}。")
                    else:
                        lines.append(scope + "超出数据范围，无法比较。")
        if any(self._covered(w) and (w[0] < self.data_period["start"] or w[1] > self.data_period["end"]) for w in windows):
            lines.append(f"可用明细覆盖 {self.data_period['start']} 至 {self.data_period['end']}，部分区间仅含已记录日期。")
        return lines

    def _data_window(self, plan, scope, evidence, ascending):
        start, end = plan.window
        params = dict(start=start, end=end, store_id=plan.store_id, product_id=plan.product_id)
        rank = dict(metric=plan.metric, ascending=ascending)
        if plan.kind == "payment":
            result = self._call(evidence, "payment_mix", **params)
            # 零笔的支付方式不会出现在 GROUP BY 结果里，也要能回答其占比。
            channels = list(result["payments"]) + list(PAYMENT_WORDS[2:])
            focus = next((name for name in sorted(channels, key=len, reverse=True) if name in plan.standalone), "")
            return render.describe_payment(result, scope, focus)
        if plan.kind == "by_store":
            result = self._call(evidence, "by_store", start=start, end=end, product_id=plan.product_id, **rank)
            return render.describe_by_store(result, scope, plan.metric, ascending)
        if plan.kind == "top_products":
            result = self._call(evidence, "top_products", **params, **rank, limit=10)
            rows = result["products"][:3]
            names = [f"{r['product_name']}（{r['product_id']}）" for r in rows]
            return render.describe_rank(rows, scope, plan.metric, ascending, names, result["winners"])
        if plan.kind == "category":
            result = self._call(evidence, "by_store_category", **params, **rank)
            rows = result["categories"]
            names = [r["category"] for r in rows]
            winners = [r["category"] for r in rows if r[plan.metric] is not None and r[plan.metric] == rows[0][plan.metric]]
            return render.describe_rank(rows, scope, plan.metric, ascending, names, winners)
        if plan.kind == "daily":
            # 数据集之外的日期未知，不把未来几周展开为销量为零的日表。
            params.update(start=max(start, self.data_period["start"]), end=min(end, self.data_period["end"]))
            result = self._call(evidence, "daily_metrics", **params, metric=plan.metric)
            note = "（仅列数据覆盖日期）" if (params["start"], params["end"]) != plan.window else ""
            return render.describe_daily(result, scope, plan.metric) + note
        result = self._call(evidence, "query_metrics", **params)
        return render.describe_metrics(result, scope, plan.metric)

    # -- 纯文档 -----------------------------------------------------------------

    def _should_refuse(self, plan: Plan, confidence: float, top_score: float) -> Optional[str]:
        """三个信号一起判断“知识库里到底有没有这件事”。"""
        vocab = self.facts.vocab_coverage(plan.slots.get("clean_question") or plan.standalone)
        if vocab < VOCAB_HARD_GATE:
            return "问题里的关键词在知识库里一个都找不到（词表覆盖率 %.2f）" % vocab
        if vocab < VOCAB_SOFT_GATE and top_score < RETRIEVAL_SOFT_GATE:
            return "词表覆盖率 %.2f、检索最高分 %.1f 都偏低（最佳句子覆盖率 %.2f）" % (
                vocab,
                top_score,
                confidence,
            )
        return None

    def _answer_doc(self, plan: Plan, trace=None) -> Answer:
        stores = plan.slots.get("stores") or [plan.store_id]
        products = plan.slots.get("products") or [plan.product_id]
        # “四家店分别”按目录展开，具体店名和别名均来自换库后的维表。
        if not plan.store_id and re.search(r"(?:所有门店|全部门店|各(?:家|门)?店|每家店|[一二三四五六七八九十\d]+家店分别)", plan.standalone):
            stores = self.catalog.store_ids()
        if len(stores) * len(products) <= 1:
            return self._answer_single_doc(plan, trace)
        # 每个主体各自检索、核对原文。缺证的主体也在结果中明确标出。
        base = normalise(plan.standalone)
        for kind in ("store", "product"):
            for start, end, _ in reversed(list(self.catalog.mentions(base, kind))):
                base = base[:start] + " " + base[end:]
        lines, citations = [], []
        for store, item in product(stores, products):
            label = " ".join(filter(None, (self.catalog.store_name(store), self.catalog.product_name(item))))
            query = label + " " + base
            scoped = replace(plan, standalone=query, search_query=query, store_id=store, product_id=item,
                             slots={**plan.slots, "clean_question": query, "underspecified": False})
            answer = self._answer_single_doc(scoped, trace)
            lines.append(label + "：" + (answer.answer if answer.citations else "未找到适用条款。"))
            for citation in answer.citations:
                if citation not in citations:
                    citations.append(citation)
        return Answer(answer="\n".join(lines), answer_type="doc" if citations else "refusal", citations=citations)

    def _answer_single_doc(self, plan: Plan, trace=None) -> Answer:
        result = self._search(plan, trace=trace)
        body, citations, confidence = self._doc_block(plan, result)
        top_score = result.ranked[0].score if result.ranked else 0.0
        reason = self._should_refuse(plan, confidence, top_score)
        if not citations or reason:
            return Answer(
                answer="知识库里没有找到能回答这个问题的内容，我不能编。"
                "可以换个说法，或者确认这件事是否有成文规定。",
                answer_type="refusal",
                notes=[reason or "没有可以逐字引用的原文"],
            )
        if plan.slots.get("underspecified") and top_score < CLARIFY_SCORE:
            # 问得太泛、检索也没有明显命中：宁可反问，也不要拿一段不相干的原文充数。
            return Answer(
                answer="这个问题我没抓住重点：是想查某段时间的经营数字，还是想看某条规定？"
                "补一个指标、时间或者门店，我就能答。",
                answer_type="clarify",
                notes=["检索最高分 %.1f，且问题里没有指标、时间或门店" % top_score],
            )
        return Answer(answer=body, answer_type="doc", citations=citations)
