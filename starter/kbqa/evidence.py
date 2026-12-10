"""Small, corpus-independent signals for ranking evidence within eligible documents."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .docfacts import carries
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
    # Bound the work per character. A repeated phrase counts once.
    return {
        run[i : i + n]
        for run in _HAN.findall(normalise(text))
        for n in range(3, 7)
        for i in range(len(run) - n + 1)
    }


@dataclass(frozen=True)
class Evidence:
    phrases: set[str]
    heading_terms: set[str]
    calendar: set[str]
    references: set[str]
    kinds: set[str]

    @classmethod
    def read(cls, chunk):
        body = normalise(sanitize(chunk.source_text)[0])
        kinds = {"count:" + unit for unit in _WRITTEN_UNIT.findall(body)}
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
            phrases(sanitize(chunk.text)[0]),
            set(content_tokens(chunk.heading)),
            calendar_terms(body),
            {code.upper() for code in _REFERENCE.findall(body)},
            kinds,
        )


def rerank(query, chunks, evidence, allowed, scores, alias_doc):
    """Use explicit one-hop references only when the target supplies a requested value."""
    wanted = set(focus_kinds(query)) & {"money", "duration"}
    if "几天" in query or "多少天" in query:
        wanted.add("duration")
    if "几点" in query or "幾點" in query:
        wanted.add("time")
    wanted.update("count:" + unit for unit in _REQUESTED_UNIT.findall(query))
    naming = bool(_NAMING.search(query))
    calendar = calendar_terms(normalise(query))
    terms = phrases(query)
    topic = {t for t in content_tokens(query) if len(t) > 1}
    direct = {}
    links = {}
    for pos, score in scores.items():
        item = evidence[pos]
        longest = max(map(len, terms & item.phrases), default=0)
        # A glossary naturally repeats long aliases. Do not count those twice.
        if chunks[pos].doc_id == alias_doc and not naming:
            longest = 0
        direct[pos] = score * (1 + 0.2 * max(0, longest - 2))
        if wanted:
            for target in item.references:
                if target != chunks[pos].doc_id:
                    links[target] = max(links.get(target, 0), direct[pos])
    if not wanted:
        return direct

    # A value in an unrelated document must not create a hit. Only follow
    # links from original matches, never links from propagated scores.
    matched = set()
    for pos in allowed:
        if not wanted.intersection(evidence[pos].kinds):
            continue
        linked = links.get(chunks[pos].doc_id, 0)
        if linked:
            direct[pos] = max(direct.get(pos, 0), linked * 0.8)
        if pos in direct:
            matched.add(pos)
    # A month/day can be in a separate section of an event notice.
    # Weekdays and relative periods must appear in the actual evidence.
    dated_docs = {
        chunks[pos].doc_id
        for pos in allowed
        if any(t.startswith("monthday:") for t in calendar & evidence[pos].calendar)
    }
    peak = max(direct.values(), default=0)
    for pos in matched:
        direct[pos] *= 2.0
        if calendar:
            if calendar & evidence[pos].calendar or chunks[pos].doc_id in dated_docs:
                direct[pos] *= 2.5
        elif topic & evidence[pos].heading_terms:
            direct[pos] += 1.2 * peak
    return direct
