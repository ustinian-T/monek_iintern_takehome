"""在可用版本内比较主题和答案证据。权重是排序经验值，实验与反例见根目录 RANKING.md。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .docfacts import carries, carries_any_reason
from .entities import focus_kinds
from .sanitize import sanitize
from .tokenizer import calendar_terms, content_tokens, normalise

_UNITS = "人杯份件个张碗家次条单折分"
_REQUESTED_UNIT = re.compile(r"(?:几|多少)\s*([" + _UNITS + "])")
_WRITTEN_UNIT = re.compile(r"(?<![a-z0-9])\d[\d,.]*\s*([" + _UNITS + "])")
_NAMING = re.compile(r"别名|名称|叫法|叫什么|怎么叫|写法|怎么写|对应哪个")
_REFERENCE = re.compile(r"KB-\d+", re.I)
_HAN = re.compile(r"[\u3400-\u9fff]+")
_PUBLICATION = re.compile(r"(?:发布|更新|打印|导出|生成)时间[^。；\n]*?\d{1,2}:\d{2}")
_TIME = re.compile(r"(?:[01]?\d|2[0-3]):[0-5]\d|\d{1,2}\s*点(?:半|\d+分?)?")
_PRICE = re.compile(r"(?:[$€£]|usd|eur|gbp|cny|rmb)\s*\d", re.I)


def phrases(text):
    # 只比较三至六字连续短语，避免长文枚举所有子串，重复短语只记一次。
    return {
        run[i : i + n]
        for run in _HAN.findall(normalise(text))
        for n in range(3, 7)
        for i in range(len(run) - n + 1)
    }


@dataclass(frozen=True)
class Evidence:
    phrases: set[str]
    terms: set[str]
    heading_terms: set[str]
    calendar: set[str]
    references: set[str]
    kinds: set[str]

    @classmethod
    def read(cls, chunk):
        # 标题用于识别主题，实际数值与引用必须来自清理后的正文，避免把文档指令当作线索。
        visible = sanitize(chunk.text)[0]
        body = normalise(sanitize(chunk.source_text)[0])
        kinds = {"count:" + unit for unit in _WRITTEN_UNIT.findall(body)}
        # 日期型截止日、折扣与原因分别识别，防止仅靠标题中的问句拿到证据分。
        if re.search(r"\d{1,2}\s*[日号]", body):
            kinds.add("day")
        if re.search(r"[0-9一二三四五六七八九]\s*折", body):
            kinds.add("discount")
        if carries_any_reason(body) or "整改" in body:
            kinds.add("reason")
        if carries("money", body):
            kinds.add("money")
        if re.search(
            r"\d+(?:\.\d+)?\s*(?:小时|分钟|天|工作日|周|个月|hours?|days?|minutes?)",
            body,
        ):
            kinds.add("duration")
        if _PRICE.search(body):
            kinds.add("money")
        if _TIME.search(_PUBLICATION.sub("", body)):
            kinds.add("time")
        return cls(
            phrases(visible),
            set(content_tokens(visible)),
            set(content_tokens(sanitize(chunk.heading)[0])),
            calendar_terms(body),
            {code.upper() for code in _REFERENCE.findall(body)},
            kinds,
        )


def _requested_kinds(query: str) -> set[str]:
    # 区分时间点、时长和带单位的数量。只判断“含数字”会误选发布日期或门店编号。
    wanted = set(focus_kinds(query)) & {"money", "duration"}
    if any(word in query for word in ("哪天", "几号", "哪日", "几日")):
        wanted.add("day")
    if "折扣" in query or "几折" in query:
        wanted.add("discount")
    if "几天" in query or "多少天" in query or "天数" in query:
        wanted.add("duration")
    if "几点" in query or "幾點" in query:
        wanted.add("time")
    wanted.update("count:" + unit for unit in _REQUESTED_UNIT.findall(query))
    return wanted


def rerank(query, chunks, evidence, allowed, scores, alias_docs):
    """只对已命中的片段及其直接引用打分，不能靠无关数值把陌生文档拉进结果。"""
    query = normalise(query)
    wanted = _requested_kinds(query)
    naming = bool(_NAMING.search(query))
    calendar = calendar_terms(query)
    terms = phrases(query)
    topic = {t for t in content_tokens(query) if len(t) > 1}
    numbers = {term for term in topic if term.isdecimal()}
    direct = {}
    links = {}
    for pos, score in scores.items():
        item = evidence[pos]
        longest = max(map(len, terms & item.phrases), default=0)
        # 别名表天然重复长名称。除非用户在问名称，否则避免给词典重复加分。
        # 同一知识库可能分多篇维护词典，所有词典采用相同的证据权重。
        if chunks[pos].doc_id in alias_docs and not naming:
            longest = 0
        # 同一个歧义词出现多次，不能替代多个独立线索。按不同词项覆盖数温和加权。
        overlap = len(topic & item.terms) if not wanted else 0
        # 平方根让第二个独立线索能打破近似平局，也限制长问句的累计增益。
        breadth = math.sqrt(max(1, min(overlap, 5)))
        direct[pos] = score * (1 + 0.2 * max(0, longest - 2)) * breadth
        # 金额档位等明确数字是区分相似规则的线索。单字数字和无关数字不给分。
        if not calendar and numbers & item.terms:
            direct[pos] *= 2
        if wanted:
            for target in item.references:
                if target != chunks[pos].doc_id:
                    links[target] = max(links.get(target, 0), direct[pos])
    if not wanted:
        return direct

    # 只走一跳。多条引用取最大值，避免循环引用或重复转述不断放大分数。
    matched = set()
    for pos in allowed:
        if not wanted.intersection(evidence[pos].kinds):
            continue
        linked = links.get(chunks[pos].doc_id, 0)
        if linked:
            direct[pos] = max(direct.get(pos, 0), linked * 0.8)
        if pos in direct:
            matched.add(pos)
    # 活动月日和价格常分列两节，允许同篇共享月日。单问星期或相对周期时要求段内匹配。
    dated_docs = {
        chunks[pos].doc_id
        for pos in allowed
        if any(t.startswith("monthday:") for t in calendar & evidence[pos].calendar)
    }
    peak = max(direct.values(), default=0)
    for pos in matched:
        # 同时覆盖两个所问量时优先展示，增益封顶，避免长表凭单位种类垄断结果。
        direct[pos] *= 2 ** min(2, len(wanted & evidence[pos].kinds))
        if calendar:
            if calendar & evidence[pos].calendar or chunks[pos].doc_id in dated_docs:
                direct[pos] *= 2.5
        # 指定日期时不再叠加标题奖励，否则常规档案容易盖过临时调整通知。
        elif topic & evidence[pos].heading_terms:
            direct[pos] += 1.2 * peak
    # 复合问题的原因有时在通知前言，具体时长在下一段。只补强首条同篇的
    # 解释段，不能把无关制度里碰巧出现“原因”的段落一起抬高。
    if "原因" in query and direct:
        best = max(direct, key=direct.get)
        if best in matched:
            for pos in direct:
                if (
                    pos != best
                    and chunks[pos].doc_id == chunks[best].doc_id
                    and "reason" in evidence[pos].kinds
                ):
                    direct[pos] = max(direct[pos], direct[best] * 0.9)
    return direct
