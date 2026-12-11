"""混合问答的三条路子：达标、现价、异常解释。单独放一个文件，不然作答那边太长。"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import product
from typing import Optional

from . import render
from .planner import Plan
from .retriever import SearchResult
from .timeparse import parse_time
from .schemas import Answer
from .tokenizer import normalise

_TARGET = re.compile(
    r"目标\s*(?:销量|净营业额|营业额|销售额|订单数|数量)?\s*(?:达到|为|是|[:：])?\s*(\d[\d,]*(?:\.\d+)?)\s*(份|杯|单|件|元|%)"
)
_PRICE = re.compile(
    r"(?:调整为|调为|现价|活动价|售价为|售价|价格为)\s*[¥￥]?\s*(\d+(?:\.\d+)?)"
)
#: 解释异常时优先挑带因果说明的句子，而不是标题或整改措施。分两级。
_CAUSE_EXPLICIT = re.compile(r"(原因|因为|由于|导致|受.{0,4}影响)")
_CAUSE_EVENT = re.compile(r"(故障|停业|整改|暂停|闭店|停售|检查|预警|停电|施工)")


class HybridAnswers:
    """混合路径。依赖 Answerer 提供的 `_call`/`_scope`/`_search`/`facts`。"""

    # -- 混合：达标 -------------------------------------------------------------

    def _answer_hybrid(self, plan, trace):
        # 三条混合路径都按主体、时段分别查数和取证，拒绝把第一家的解释复制给其他店。
        stores = plan.slots.get("stores") or [plan.store_id]
        items = plan.slots.get("products") or [plan.product_id]
        windows = (
            plan.slots.get("windows") if plan.slots.get("time_explicit") else None
        ) or [plan.window]
        if not plan.store_id and re.search(
            r"各(?:家|门)?店|每家店|所有门店分别", plan.standalone
        ):
            stores = self.catalog.store_ids()
        if len(stores) * len(items) * len(windows) > 32:
            return Answer(
                answer="请缩小门店、商品或日期范围后分次查询。", answer_type="clarify"
            )
        base = normalise(plan.search_query)
        for kind in ("store", "product"):
            for left, right, _ in reversed(list(self.catalog.mentions(base, kind))):
                base = base[:left] + " " + base[right:]
        answers = []
        for store, item, window in product(stores, items, windows):
            names = " ".join(
                filter(
                    None,
                    (self.catalog.store_name(store), self.catalog.product_name(item)),
                )
            )
            scoped = replace(
                plan,
                store_id=store,
                product_id=item,
                window=window,
                search_query=names + " " + base,
            )
            if plan.kind == "target":
                launch = self._first_month_window(scoped)
                if launch:
                    scoped.window = launch
            if not self._covered(scoped.window):
                answers.append(
                    Answer(
                        answer=self._scope(scoped) + "超出数据范围。",
                        answer_type="refusal",
                    )
                )
                continue
            if scoped.slots.get("time_explicit") or scoped.window != window:
                scoped.as_of = min(self.today, date.fromisoformat(scoped.window[1]))
                scoped.year = scoped.as_of.year
            answers.append(getattr(self, "_answer_" + plan.kind)(scoped, trace))
        if len(answers) == 1:
            return answers[0]
        citations = []
        for answer in answers:
            for citation in answer.citations:
                if citation not in citations:
                    citations.append(citation)
        evidence = [e for answer in answers for e in answer.data_evidence]
        return Answer(
            answer="\n".join(a.answer for a in answers),
            citations=citations,
            data_evidence=evidence,
            answer_type="hybrid" if citations else "data" if evidence else "clarify",
        )

    def _hybrid_hits(self, plan, result):
        # 下游逐条扫描文档，多个命中片段共享同一篇正文，只读一次。
        seen = set()
        for hit in self.answerable_hits(plan, result, limit=len(result.ranked)):
            if hit.doc_id not in seen and not hit.meta.get("estimates_only"):
                seen.add(hit.doc_id)
                yield hit

    def _subjects(self, doc_id, clause, kind):
        # 先读具体条款，再读标题，最后才用全文识别主体。多主体且无法归属的条款不能借用。
        meta = self.retriever.index.docs_meta[doc_id]
        for text in (clause, meta["title"], self.retriever.index.texts[doc_id]):
            ids, _ = self.catalog.selections(text, kind)
            if ids:
                return set(ids)
        return set()

    def _answer_target(self, plan: Plan, trace=None) -> Answer:
        start, end = plan.window
        scope = self._scope(plan)
        found = self._find_target(
            plan, self._search(plan, window=plan.window, trace=trace)
        )
        if found is None:
            return Answer(
                answer=scope
                + "没有找到主体、期间和单位都适用的唯一目标，无法判断是否达标。请明确目标或适用对象。",
                answer_type="clarify",
            )
        target, unit, citation = found
        metric = {"元": "net_revenue", "单": "orders"}.get(unit, "qty")
        # 只比较业务基准日之前的已发生交易，即使源库预载了下半月记录。
        cutoff = min(end, self.today.isoformat(), self.data_period["end"])
        if cutoff < start:
            return Answer(
                answer=scope + "尚无可比较的已发生期间。", answer_type="refusal"
            )
        evidence = []
        row = self._call(
            evidence,
            "query_metrics",
            start=start,
            end=cutoff,
            store_id=plan.store_id,
            product_id=plan.product_id,
        )
        actual = Decimal(str(row[metric]))

        def fmt(value):
            return (
                render.money(value) if unit == "元" else format(value.normalize(), "f")
            )

        gap = actual - target
        incomplete = start < self.data_period["start"] or cutoff < end
        verdict = (
            ("已达标，超出" if gap > 0 else "恰好达标")
            if gap >= 0
            else ("目前距目标还差" if incomplete else "未达标，差")
        )
        delta = f" {fmt(abs(gap))} {unit}" if gap else ""
        return Answer(
            answer=f"{scope}目标为 {fmt(target)} {unit}（{citation['doc_id']}），"
            f"截至 {cutoff} 已记录 {fmt(actual)} {unit}，{verdict}{delta}。",
            answer_type="hybrid",
            citations=[citation],
            data_evidence=evidence,
        )

    def _find_target(self, plan: Plan, result: SearchResult):
        candidates = {}
        start, end = (date.fromisoformat(d) for d in plan.window)
        for hit in self._hybrid_hits(plan, result):
            meta = hit.meta
            if (meta.get("effective_from") or "") > plan.as_of.isoformat():
                continue
            for sentence in self.facts.sentences(hit.doc_id):
                for clause in re.split(r"[；;。]", sentence):
                    match = _TARGET.search(clause)
                    if (
                        not match
                        or match[2] == "%"
                        or len(list(_TARGET.finditer(clause))) != 1
                    ):
                        continue
                    products = self._subjects(hit.doc_id, clause, "product")
                    if products != ({plan.product_id} if plan.product_id else set()):
                        continue
                    stores = self._subjects(hit.doc_id, clause, "store")
                    if meta.get("stores_explicit"):
                        declared = set(meta.get("stores") or [])
                        if not declared or (
                            plan.store_id and plan.store_id not in declared
                        ):
                            continue
                        stores = stores or declared
                    # “全门店合计”明确覆盖全链，正文里的 S01 至 S05 只是范围的两个端点。
                    chain_total = bool(re.search(r"全(?:部|体)?门店合计", clause))
                    if chain_total and not meta.get("stores_explicit"):
                        stores = set(self.catalog.store_ids())
                    per_store = any(
                        word in clause for word in ("每店", "每家店", "每家门店")
                    )
                    if per_store:
                        if not plan.store_id or (
                            stores and plan.store_id not in stores
                        ):
                            continue
                    elif plan.store_id:
                        if stores != {plan.store_id} or chain_total:
                            continue
                    elif stores and not (
                        stores == set(self.catalog.store_ids()) and chain_total
                    ):
                        continue
                    # “九月目标”只适用于九月；生效日期仅为版本界线，不会让目标滚到下月。
                    anchor = date.fromisoformat(
                        meta.get("effective_from") or start.isoformat()
                    )
                    period = parse_time(clause, anchor)
                    if not period.explicit and not period.unresolved:
                        period = parse_time(meta["title"], anchor)
                    if period.unresolved or (
                        period.windows and plan.window not in period.windows
                    ):
                        continue
                    if "每月" in clause or "月度" in clause or "首月" in clause:
                        if start.day != 1 or end != start.replace(
                            day=monthrange(start.year, start.month)[1]
                        ):
                            continue
                    if "首月" in clause and plan.window != self._launch_month(
                        plan.product_id
                    ):
                        continue
                    if "当天" in clause and (
                        start != end or start.isoformat() != meta.get("effective_from")
                    ):
                        continue
                    citation = self.facts.cite(hit.doc_id, clause.strip())
                    if citation:
                        key = (Decimal(match[1].replace(",", "")), match[2])
                        candidates[key] = citation
        if len(candidates) == 1:
            (value, unit), citation = next(iter(candidates.items()))
            return value, unit, citation
        return None

    def _first_month_window(self, plan: Plan) -> Optional[tuple[str, str]]:
        if "首月" not in plan.standalone and "第一个月" not in plan.standalone:
            return None
        return self._launch_month(plan.product_id)

    def _launch_month(self, product_id):
        if not product_id:
            return None
        first = self.tools.first_sale_date(product_id)
        if not first:
            return None
        start = date.fromisoformat(first).replace(day=1)
        nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return start.isoformat(), (nxt - timedelta(days=1)).isoformat()

    # -- 混合：现价 -------------------------------------------------------------

    def _answer_price(self, plan: Plan, trace=None) -> Answer:
        """现价，或者“某天卖多少钱”。

        问到具体某一天时，以数据库里那天真实的实收单价为准（活动价只在一家店发生过，
        所以按门店分开说），再配上那天生效的那份文档。
        """
        if plan.slots.get("time_explicit"):
            return self._answer_price_as_of(plan, trace)
        evidence = []
        price, citation = self._price_notice(plan, trace)
        check = self._call(
            evidence,
            "unit_price_check",
            product_id=plan.product_id,
            store_id=plan.store_id,
            start=self.data_period["start"],
            end=min(self.today.isoformat(), self.data_period["end"]),
        )
        name = " ".join(
            filter(
                None,
                (
                    self.catalog.store_name(plan.store_id),
                    self.catalog.product_name(plan.product_id),
                ),
            )
        )
        latest = check["latest_prices"]
        pieces = []
        if citation:
            pieces.append(
                f"{name}的通知售价为 {render.money(price)} 元（{citation['doc_id']}）。"
            )
        else:
            pieces.append(f"没有找到适用于{name}的生效售价通知。")
        table_price = check.get("table_unit_price")
        if price is not None and table_price is not None and table_price != price:
            pieces.append(f"维表建档价为 {render.money(table_price)} 元。")
        if latest:
            prices = "、".join(render.money(p) + " 元" for p in latest)
            pieces.append(f"最近成交日 {check['latest_date']} 的实收单价为 {prices}。")
            if citation:
                # 同日可能多价，只有每个实际价格都相同时才能写一致。
                pieces.append(
                    "实收与通知一致。"
                    if all(p == price for p in latest)
                    else "实收与通知价有不同。"
                )
        else:
            pieces.append("所选范围内没有成交记录。")
        return Answer(
            answer="".join(pieces),
            answer_type="hybrid" if citation else "data" if latest else "refusal",
            citations=[citation] if citation else [],
            data_evidence=evidence,
        )

    def _price_notice(self, plan, trace):
        result = self._search(plan, trace=trace)
        candidates = []
        for hit in self._hybrid_hits(plan, result):
            meta = hit.meta
            effective = meta.get("effective_from") or ""
            if effective > plan.as_of.isoformat():
                continue
            if (
                meta.get("stores_explicit")
                and not plan.store_id
                and set(meta["stores"]) != set(self.catalog.store_ids())
            ):
                continue
            for sentence in self.facts.sentences(hit.doc_id):
                for clause in re.split(r"[；;。]", sentence):
                    matches = list(_PRICE.finditer(clause))
                    if len(matches) != 1 or self._subjects(
                        hit.doc_id, clause, "product"
                    ) != {plan.product_id}:
                        continue
                    # “目标调整为 100 件”不能作为调价证据；调整动作必须明确指向价格。
                    if matches[0][0].startswith(("调整为", "调为")) and not re.search(
                        r"售价|单价|价格|现价|调价|活动价", clause + meta["title"]
                    ):
                        continue
                    if "仅限当天" in sentence or "仅限当日" in sentence:
                        if effective != plan.as_of.isoformat():
                            continue
                    store_ids, _ = self.catalog.selections(
                        clause + " " + meta["title"], "store"
                    )
                    if store_ids and plan.store_id not in store_ids:
                        continue
                    citation = self.facts.cite(hit.doc_id, clause.strip())
                    if citation:
                        candidates.append((effective, float(matches[0][1]), citation))
        if candidates:
            newest = max(effective for effective, _, _ in candidates)
            choices = {v: c for effective, v, c in candidates if effective == newest}
            if len(choices) == 1:
                return next(iter(choices.items()))
        return None, None

    def _answer_price_as_of(self, plan: Plan, trace=None) -> Answer:
        evidence: list[dict] = []
        start, end = plan.window
        check = self._call(
            evidence,
            "unit_price_check",
            product_id=plan.product_id,
            start=start,
            end=end,
            store_id=plan.store_id,
        )
        name = " ".join(
            filter(
                None,
                (
                    self.catalog.store_name(plan.store_id),
                    self.catalog.product_name(plan.product_id),
                ),
            )
        )
        label = render.window_label(start, end)
        prices = check.get("observed_unit_prices") or {}
        if not prices:
            return Answer(
                answer="%s %s 在数据库里没有成交记录，没法给出那天的实收单价。"
                % (label, name),
                answer_type="data",
                data_evidence=evidence,
            )
        pieces = []
        if len(prices) == 1:
            only = next(iter(prices))
            pieces.append(
                "%s %s 的实收单价是 %s 元（%d 行成交）。"
                % (label, name, only, check["rows"])
            )
        else:
            detail = "；".join(
                f"{store} {price} 元（{n} 行）"
                for store, bucket in sorted(check["by_store"].items())
                for price, n in sorted(
                    bucket.items(), key=lambda pair: Decimal(pair[0])
                )
            )
            pieces.append(f"{label} {name} 的实收单价明细为 {detail}。")
        _, citation = self._price_notice(plan, trace)
        citations = [citation] if citation else []
        if citation:
            pieces.append(
                f"区间末生效的说明见 {citation['doc_id']}：{citation['quote']}。"
            )
        table_price = check.get("table_unit_price")
        if table_price is not None and "%.2f" % table_price not in prices:
            pieces.append(
                "products 维表里的建档价是 %s 元，与当天实收不一致，以实收为准。"
                % render.money(table_price)
            )
        return Answer(
            answer="".join(pieces),
            answer_type="hybrid" if citations else "data",
            citations=citations,
            data_evidence=evidence,
        )

    # -- 混合：异常解释 ---------------------------------------------------------

    def _answer_anomaly(self, plan: Plan, trace=None) -> Answer:
        evidence: list[dict] = []
        start, end = plan.window
        metrics = self._call(
            evidence,
            "query_metrics",
            start=start,
            end=end,
            store_id=plan.store_id,
            product_id=plan.product_id,
        )
        scope = self._scope(plan)
        head = render.describe_metrics(metrics, scope, plan.metric)
        # 先核对“没有营业额”这个前提。有正销售或非零净额时不能把停业当成事实。
        claims_zero = re.search(
            r"(?:没有|毫无)(?:任何)?(?:净)?营业额|(?:净)?营业额为零", plan.question
        )
        if claims_zero and (metrics["net_revenue"] != 0 or metrics["orders"] > 0):
            if not re.search(r"哪[些几]天|有[几些]天|部分日期", plan.question):
                return Answer(
                    answer=head + "账本在这个范围内有交易。",
                    answer_type="data",
                    data_evidence=evidence,
                )
        head += self._zero_days(plan, evidence, start, end)
        baseline = self._baseline(plan, evidence)
        body, citations = self._cause_block(plan, start, end, trace)
        if not citations:
            return Answer(
                answer=head + baseline + "知识库里没有找到能解释这段时间的通知或说明，"
                "所以只能确认数字本身，不能给出原因。",
                answer_type="data",
                data_evidence=evidence,
                notes=["异常解释：窗口内没有可引用的文档"],
            )
        return Answer(
            answer=head + baseline + body,
            answer_type="hybrid",
            citations=citations,
            data_evidence=evidence,
        )

    def _cause_block(
        self, plan: Plan, start: str, end: str, trace=None
    ) -> tuple[str, list[dict]]:
        """找“这段时间出了什么事”的文档：只认真正覆盖这个时间窗的文档。

        找不到就返回空——公开知识库里没有解释的异常，必须如实说没找到，不能拿
        相邻时间的通知硬凑一个原因。
        """
        result = self._search(plan, window=(start, end), trace=trace)
        for hit in self._hybrid_hits(plan, result):
            if not self._covers_window(hit.doc_id, start, end):
                continue
            ranked = self.facts.rank(plan.search_query, hit.doc_id, limit=40)
            headings = {
                unit.text
                for unit in self.facts.units(hit.doc_id)
                if unit.kind == "heading"
            }
            body = [unit for _, unit in ranked if unit.text not in headings]
            explicit = [unit for unit in body if _CAUSE_EXPLICIT.search(unit.text)]
            event = [unit for unit in body if _CAUSE_EVENT.search(unit.text)]
            citation = None
            for chosen in explicit + event:
                # 优先使用同一句的原因。扩引前核对文本涉及的所有主体，避免带入另一家店。
                for sentence in (
                    self.facts.extend_to_cause(chosen, prefer=body).text,
                    chosen.text,
                ):
                    own_stores, _ = self.catalog.selections(sentence, "store")
                    if len(own_stores) > 1 and not re.search(
                        r"全部门店|各店|共同", sentence
                    ):
                        continue
                    stores = self._subjects(hit.doc_id, sentence, "store")
                    items = self._subjects(hit.doc_id, sentence, "product")
                    if (stores and plan.store_id not in stores) or (
                        items and plan.product_id not in items
                    ):
                        continue
                    citation = self.facts.cite(hit.doc_id, sentence)
                    if citation:
                        break
                if citation:
                    break
            if not citation:
                continue
            meta = self.retriever.index.docs_meta.get(hit.doc_id, {})
            return (
                "原因见 %s《%s》%s：%s"
                % (
                    hit.doc_id,
                    meta.get("title", ""),
                    self.facts.version_note(meta),
                    self.facts.render(hit.doc_id, sentence),
                ),
                [citation],
            )
        return "", []

    def _zero_days(self, plan: Plan, evidence: list[dict], start: str, end: str) -> str:
        """区间不止一天时，指出里面到底是哪几天不对。"""
        if start == end:
            return ""
        daily = self._call(
            evidence,
            "daily_metrics",
            start=max(start, self.data_period["start"]),
            end=min(end, self.data_period["end"], self.today.isoformat()),
            store_id=plan.store_id,
            product_id=plan.product_id,
        )
        days = daily.get("days") or []
        zero = [day["date"] for day in days if day["net_revenue"] == 0]
        if not zero:
            return ""
        return "其中 %s 共 %d 天净营业额为零。" % ("、".join(zero), len(zero))

    def _baseline(self, plan: Plan, evidence: list[dict]) -> str:
        """给异常一个参照：同样长度的上一个区间。"""
        start, end = plan.window
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        span = (last - first).days + 1
        previous = (
            (first - timedelta(days=span)).isoformat(),
            (first - timedelta(days=1)).isoformat(),
        )
        if previous[0] < self.data_period["start"]:
            return ""
        result = self._call(
            evidence,
            "query_metrics",
            start=previous[0],
            end=previous[1],
            store_id=plan.store_id,
            product_id=plan.product_id,
        )
        return "作为对照，上一个同样长度的区间（%s 至 %s）净营业额为 %s 元。" % (
            previous[0],
            previous[1],
            render.money(result["net_revenue"]),
        )

    def _covers_window(self, doc_id: str, start: str, end: str) -> bool:
        """这篇文档是不是在说这段时间的事：生效日在窗口内，或标题里的日期落在窗口内。"""
        meta = self.retriever.index.docs_meta.get(doc_id, {})
        effective = meta.get("effective_from")
        # 事件可持续到发布日之后；只有正文明确的停业区间才延长覆盖期。
        anchor = date.fromisoformat(effective or start)
        spans = []
        for sentence in self.facts.sentences(doc_id):
            if re.search(r"停业|停电|停售|暂停营业|不营业|提前闭店", sentence):
                spans.extend(parse_time(sentence, anchor).windows)
        if spans:
            return any(a <= end and start <= b for a, b in spans)
        if effective and start <= effective <= end:
            return True
        for match in re.finditer(
            r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", meta.get("title", "")
        ):
            try:
                found = date(*(int(part) for part in match.groups())).isoformat()
            except ValueError:
                continue
            if start <= found <= end:
                return True
        return False
