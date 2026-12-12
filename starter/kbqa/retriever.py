"""检索：打分、按元数据过滤、取 top-k。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from .entities import wants_historical
from .evidence import Evidence, rerank
from .index import BM25Index, load_index
from .loader import ARCHIVED, RETIRED
from .sanitize import sanitize
from .timeparse import policy_context
from .tokenizer import content_tokens, month_terms, normalise, tokenize

ALIAS_WEIGHT = 0.6
#: 单字（“月”“日”“店”）在二元组的世界里基本是噪声，降权但不丢弃。
SINGLE_CHAR_WEIGHT = 0.3
YEAR_PENALTY = 0.25
FUTURE_PENALTY = 0.6
STORE_HINT_BOOST = 1.15
#: 问某个时间窗里“出了什么事”时，正好在这个窗里生效的文档最可能是答案。
WINDOW_BOOST = 1.8
#: 文档级先验：一篇文档整体命中得好，它的其它片段也更可能是答案所在。
#: 英文邮件里“赔了多少钱”的那一段本身不含任何中文查询词，靠的就是这一项。
DOC_PRIOR = 0.35
#: 别名词典本身不是答案，得压一压，不然它永远排第一。
ALIAS_DOC_PENALTY = 0.5
#: 周报、纪要里的数字是人工估的，问数字的时候给它们降点权。
ESTIMATE_DOC_PENALTY = 0.7
# Keep a second supporting section competitive while favouring source diversity.
REPEATED_DOC_DISCOUNT = 0.7


@dataclass
class Hit:
    doc_id: str
    chunk_id: str
    score: float
    text: str
    source_text: str
    meta: dict
    kind: str = "text"
    table_header: list[str] = field(default_factory=list)
    dropped_instructions: list[str] = field(default_factory=list)
    padded: bool = False
    """凑数补上的：契约 §4 要求恰好返回 top_k 条，但问答链路不会用它作答。"""

    def as_result(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            # 补位与版本状态相互独立，调用方可据此排除无证据的结果。
            "padded": self.padded,
            "status": self.meta.get("status") or "现行",
            "score": round(self.score, 4),
            "text": self.text,
        }


@dataclass
class SearchResult:
    hits: list[Hit]
    query: str
    terms: list[str]
    expansions: list[str]
    filtered: list[dict]
    coverage: float = 0.0
    # 选版后挑句也要匹配业务主题，不能再靠发布日期判定哪句话能作答。
    policy_topic: str = ""

    @property
    def ranked(self) -> list[Hit]:
        """真正命中的片段（不含为了凑满 top_k 补上的那些）。"""
        return [hit for hit in self.hits if not hit.padded]

    def as_trace(self) -> dict:
        return {
            "query": self.query,
            "expansions": self.expansions,
            "coverage": round(self.coverage, 3),
            "hits": [
                {
                    "doc_id": hit.doc_id,
                    "chunk_id": hit.chunk_id,
                    "score": round(hit.score, 4),
                    "padded": hit.padded,
                    "dropped_instructions": hit.dropped_instructions,
                }
                for hit in self.hits
            ],
            "filtered": self.filtered,
        }


class Retriever:
    def __init__(self, index: BM25Index, today: date) -> None:
        self.index = index
        self.today = today
        # 每次加载索引只提取一次证据，避免每个请求反复扫描整库正文。
        self._evidence = [Evidence.read(c) for c in index.chunks]
        self._effective_to: dict[str, Optional[str]] = {}
        self._in_chain: set[str] = set()
        for doc_id, meta in index.docs_meta.items():
            successor = meta.get("superseded_by")
            if successor and successor in index.docs_meta:
                self._effective_to[doc_id] = index.docs_meta[successor].get("effective_from")
                self._in_chain.add(doc_id)
                self._in_chain.add(successor)

    # -- 元数据过滤 -------------------------------------------------------------

    def _reports_on(self, doc_id: str, as_of: date) -> bool:
        """晚于统计月发布的回顾资料可以描述该月，制度的生效日不能这样回推。"""
        meta = self.index.docs_meta[doc_id]
        if doc_id in self._in_chain or meta.get("superseded_by") or meta.get("status") in RETIRED:
            return False
        title = meta.get("title", "")
        kind = meta.get("type")
        if kind == "参考资料":
            if not re.search(r"汇总|回顾|复盘|月报|周报|统计报告", title):
                return False
        elif kind not in {"周报", "月报", "复盘", "活动复盘", "统计报告"}:
            return False
        # 年和月都需要证据，避免同名跨年报告互相替代。
        return (
            meta.get("title_year") == as_of.year
            and f"month:{as_of.month}" in month_terms(normalise(title))
        )

    def _eligible(
        self, doc_id: str, as_of: date, store_id: Optional[str], historical: bool = False
    ) -> Optional[str]:
        """返回排除原因；返回 None 表示这篇文档可以进入打分。

        泛历史问法允许命中已废止的文件，仍然不能命中尚未生效的文件。
        """
        meta = self.index.docs_meta.get(doc_id, {})
        if store_id and meta.get("stores_explicit") and store_id not in (meta.get("stores") or []):
            if not meta.get("stores"):
                return "文档声明不适用任何门店"
            return "文档声明只适用于 %s，与问题里的 %s 不符" % (",".join(meta.get("stores") or []), store_id)
        starts = meta.get("effective_from")
        if starts and starts > as_of.isoformat():
            # 先检查生效下界，再允许查旧版。尚未发布的回顾资料也不能参与打分。
            if starts > self.today.isoformat() or not self._reports_on(doc_id, as_of):
                return "该版本自 %s 起才生效，晚于问题所指的 %s" % (starts, as_of.isoformat())
        if historical:
            return None
        ends = self._effective_to.get(doc_id)
        # 缺文件与已有接替文件但日期未知分开处理。明确废止始终不能恢复。
        if not ends and (doc_id in self._effective_to or meta.get("status") in RETIRED):
            return "文档已废止，缺少可核实的切换日期"
        if ends and as_of.isoformat() >= ends:
            return "该版本自 %s 起已被 %s 取代" % (ends, meta.get("superseded_by"))
        return None

    def current_successor(self, doc_id: str, store_id: str | None) -> str | None:
        """从历史引用沿已生效的替代关系找现行版。断链、缺日期或循环时不猜。"""
        seen = set()
        while doc_id not in seen:
            seen.add(doc_id)
            cutover = self._effective_to.get(doc_id)
            if not cutover or cutover > self.today.isoformat():
                break
            doc_id = self.index.docs_meta[doc_id]["superseded_by"]
            meta = self.index.docs_meta[doc_id]
            if meta.get("superseded_by") and not self._effective_to.get(doc_id):
                break
            if meta.get("status") not in ARCHIVED and not self._eligible(doc_id, self.today, store_id):
                return doc_id
        return None

    def _multiplier(
        self,
        doc_id: str,
        as_of: date,
        store_id: Optional[str],
        year: Optional[int],
        window: Optional[tuple[str, str]],
        numeric: bool = False,
    ) -> float:
        meta = self.index.docs_meta.get(doc_id, {})
        factor = 1.0
        # 两种不确定性分别折减，保留唯一可用资料，同时让可靠版本优先。
        if meta.get("status") in ARCHIVED:
            factor *= 0.8
        if meta.get("superseded_by") and meta["superseded_by"] not in self.index.docs_meta:
            factor *= 0.8
        title_year = meta.get("title_year")
        if year and title_year and int(title_year) != int(year):
            factor *= YEAR_PENALTY
        starts = meta.get("effective_from")
        if starts and starts > as_of.isoformat():
            factor *= FUTURE_PENALTY
        if store_id and store_id in (meta.get("stores") or []):
            factor *= STORE_HINT_BOOST
        if window and starts and window[0] <= starts <= window[1]:
            factor *= WINDOW_BOOST
        if doc_id in self.index.aliases.source_docs:
            factor *= ALIAS_DOC_PENALTY
        if numeric and meta.get("estimates_only"):
            factor *= ESTIMATE_DOC_PENALTY
        return factor

    # -- 检索 -------------------------------------------------------------------

    def _weights(self, query: str) -> dict[str, float]:
        weights: dict[str, float] = {}
        for token in tokenize(query):
            weight = SINGLE_CHAR_WEIGHT if len(token) == 1 else 1.0
            weights[token] = weights.get(token, 0.0) + weight
        return weights

    def _score_query(
        self, query: str, allowed: set[int], concepts: dict[int, float]
    ) -> dict[int, float]:
        scores = self.index.score_terms(self._weights(query), allowed)
        for position, score in concepts.items():
            scores[position] = scores.get(position, 0.0) + score
        return rerank(
            query, self.index.chunks, self._evidence, allowed, scores, self.index.aliases.source_docs
        )

    def _concept_scores(
        self, query: str, allowed: set[int]
    ) -> tuple[dict[int, float], list[str]]:
        """别名按“同一个东西”合并：一个概念只算它最像的那一种写法，不叠加。

        不这么做的话，同时列出全部写法的别名词典自己会永远排第一。
        """
        merged: dict[int, float] = {}
        expansions: list[str] = []
        for canonical in self.index.aliases.mentions(query) + self._store_concepts(query):
            variants = self.index.aliases.variants(canonical)
            best: dict[int, float] = {}
            for variant in variants:
                weights = {token: ALIAS_WEIGHT for token in tokenize(variant)}
                if not weights:
                    continue
                for position, score in self.index.score_terms(weights, allowed).items():
                    if score > best.get(position, 0.0):
                        best[position] = score
            for position, score in best.items():
                merged[position] = merged.get(position, 0.0) + score
            expansions.extend(variants)
        return merged, expansions

    def _history_factor(self, doc_id: str, historical: Optional[bool]) -> float:
        """问旧口径时，已废止的那一版才是答案，给它加权。"""
        if not historical:
            return 1.0
        meta = self.index.docs_meta.get(doc_id, {})
        # 已明确追问旧版时，让版本链中已被取代的材料优先于重复描述旧规则的现行文本。
        # 无版本链的档案仍可参加排序，历史问题不能一律过滤掉现行文件。
        return 2.4 if meta.get("superseded_by") else 0.8

    def _store_concepts(self, query: str) -> list[str]:
        found = []
        # 中文也是正则单词字符，普通单词边界会漏掉紧挨汉字的门店编号。
        for code in re.findall(r"(?<![a-z0-9])s\d{2}(?![a-z0-9])", query.lower()):
            canonical = self.index.aliases.by_store_code(code)
            if canonical:
                found.append(canonical)
        return found

    def _hit(self, position: int, score: float, filtered: list[dict], padded: bool = False) -> Hit:
        chunk = self.index.chunks[position]
        text, dropped = sanitize(chunk.text)
        if dropped:
            filtered.append(
                {
                    "doc_id": chunk.doc_id,
                    "chunk_id": chunk.chunk_id,
                    "reason": "剔除了 %d 句指令式内容，只保留资料" % len(dropped),
                    "dropped": dropped,
                }
            )
        return Hit(
            doc_id=chunk.doc_id,
            chunk_id=chunk.chunk_id,
            score=score,
            text=text,
            source_text=chunk.source_text,
            meta=self.index.docs_meta.get(chunk.doc_id, {}),
            kind=chunk.kind,
            table_header=chunk.table_header,
            dropped_instructions=dropped,
            padded=padded,
        )

    def search(
        self,
        query: str,
        top_k: int = 5,
        as_of: Optional[date] = None,
        store_id: Optional[str] = None,
        year: Optional[int] = None,
        window: Optional[tuple[str, str]] = None,
        numeric: bool = False,
        historical: Optional[bool] = None,
        fill_from_index: bool = False,
    ) -> SearchResult:
        # 公开检索不经过问答规划器。必须在构造 allowed 之前定时点，
        # 否则当时有效的旧版连打分机会都没有。调用方给定的日期优先。
        # 规划器给出日期时仍需识别主题，供检索和引用挑句使用。时点本身不覆盖。
        point, topic = policy_context(normalise(query), self.today)
        if historical is None:
            # 仅在两个入口都没有指定时点时，“当时的规定”才表示不限日期的旧版查询。
            historical = as_of is None and point is None and wants_historical(query)
        as_of = as_of or point or self.today
        if point and year is None:
            # “去年”已由日历解析过，不能再从查询时点减一年。
            year = as_of.year
        if year is None:
            years = {int(y) for y in re.findall(r"(?<!\d)(20\d{2})\s*年", query)}
            if "今年" in query or "本年" in query:
                years.add(as_of.year)
            if "去年" in query:
                years.add(as_of.year - 1)
            # A comparison needs both years. Do not suppress either side.
            if len(years) == 1:
                year = years.pop()
        allowed: set[int] = set()
        filtered: list[dict] = []
        excluded: set[str] = set()
        for doc_id in self.index.docs_meta:
            reason = self._eligible(doc_id, as_of, store_id, historical)
            if reason:
                excluded.add(doc_id)
                filtered.append({"doc_id": doc_id, "reason": reason})
        for position, chunk in enumerate(self.index.chunks):
            if chunk.doc_id not in excluded:
                allowed.add(position)

        concepts, expansions = self._concept_scores(query, allowed)
        scores = self._score_query(query, allowed, concepts)
        # 同名通知靠日期区分，制度则靠日期选版。保留所有原句分数，
        # 仅给版本链中的片段再按业务主题打分，防止周报靠重复年月盖过条款。
        policy_topic = ""
        if point and topic and self._in_chain and scores:
            topical = self._score_query(topic, allowed, concepts)
            if topical:
                # 仅当业务主题最匹配版本化制度时，引用挑句才去掉时间状语。
                # 查具体事件仍需要用日期区分同名通知。
                best = max(topical, key=topical.get)
                if self.index.chunks[best].doc_id in self._in_chain:
                    policy_topic = topic
                # 两次查询词数不同，按最高分对齐尺度。取大值避免相同词命中两次累加。
                scale = max(scores.values()) / max(topical.values())
                for pos, value in topical.items():
                    if self.index.chunks[pos].doc_id in self._in_chain:
                        scores[pos] = max(scores.get(pos, 0), value * scale)
        best_of_doc: dict[str, float] = {}
        for position, score in scores.items():
            doc_id = self.index.chunks[position].doc_id
            best_of_doc[doc_id] = max(best_of_doc.get(doc_id, 0.0), score)
        adjusted: list[tuple[float, int]] = []
        for position, score in scores.items():
            doc_id = self.index.chunks[position].doc_id
            total = score + DOC_PRIOR * best_of_doc.get(doc_id, 0.0)
            adjusted.append(
                (
                    total
                    * self._multiplier(doc_id, as_of, store_id, year, window, numeric)
                    * self._history_factor(doc_id, historical),
                    position,
                ),
            )
        # 明确查旧制度时，现行版本可能逐字复述提问。仅在同一替代链中
        # 有匹配旧段时限制后继分数，保留现行文本供对照，不影响无关文档。
        if historical:
            limits = {}
            for score, pos in adjusted:
                old = self.index.chunks[pos].doc_id
                successor = self.index.docs_meta[old].get("superseded_by")
                ends = self._effective_to.get(old)
                if successor and ends and ends <= as_of.isoformat():
                    limits[successor] = max(limits.get(successor, 0.0), score * 0.9)
            adjusted = [
                (min(score, limits.get(self.index.chunks[pos].doc_id, score)), pos)
                for score, pos in adjusted
            ]
        adjusted.sort(key=lambda item: (-item[0], item[1]))

        # 先对同篇后续片段递减权重，再统一排序截取。复合问题能保留第二段，
        # 改变 top_k 也不会改变已经展示的前缀。
        occurrences = {}
        diverse = []
        for score, position in adjusted:
            doc_id = self.index.chunks[position].doc_id
            previous = occurrences.get(doc_id, 0)
            score *= REPEATED_DOC_DISCOUNT ** previous
            occurrences[doc_id] = previous + 1
            diverse.append((score, position))
        diverse.sort(key=lambda item: (-item[0], item[1]))
        hits = [self._hit(pos, score, filtered) for score, pos in diverse[:top_k]]

        # 先用有效版本补齐。只有公开接口还缺结果时才补其他版本，零分不参与问答。
        if len(hits) < top_k:
            remaining = sorted(allowed.difference(scores))
            if fill_from_index:
                remaining.extend(pos for pos in range(len(self.index.chunks)) if pos not in allowed)
            for pos in remaining[:top_k - len(hits)]:
                hits.append(self._hit(pos, 0.0, filtered, padded=True))

        return SearchResult(
            hits=hits,
            policy_topic=policy_topic,
            query=query,
            terms=content_tokens(query),
            expansions=expansions,
            filtered=filtered,
            coverage=self._coverage(query, adjusted, top_k),
        )

    def _coverage(self, query: str, adjusted: list[tuple[float, int]], top_k: int) -> float:
        """问题被最好的那几个片段覆盖了多少。

        只看真正命中的片段：一个词都没命中时（“zzzqqq”），覆盖率就是 0，
        这是定义，不是异常——为了凑满 top_k 补上的片段不参与这个判断。
        """
        candidates = adjusted[: max(1, top_k)]
        if not candidates:
            return 0.0
        terms = content_tokens(query)
        return max(self.index.coverage(terms, position) for _, position in candidates)


def build_retriever(kb_dir: Path, index_path: Path, today: date, rebuild: bool = False) -> Retriever:
    return Retriever(load_index(kb_dir, index_path, rebuild=rebuild), today)
