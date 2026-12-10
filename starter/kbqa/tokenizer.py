"""分词。"""

from __future__ import annotations

import re
import unicodedata

#: 分词规则变了，索引缓存必须失效。
TOKENIZER_VERSION = "tokenizer-6"

#: 中文里几乎不携带信息的字。只用在“查询覆盖率”上，索引照常保留全部词。
STOP_CHARS = frozenset(
    "的了吗呢是在有和与及或就都也还把被给对从向于个些这那哪什么怎样如何多少几请帮我你他它可以能要想会一下少吧啊呀们么样过得着为所"
)
STOP_WORDS = frozenset(
    "the a an of to in is are and or for on at it this that how what".split()
)


def normalise(text: str) -> str:
    """全角转半角、统一大小写，比较与分词都走这一层。"""
    return unicodedata.normalize("NFKC", text or "").lower()


_RUN = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:\.[0-9]+)*")


_WEEKDAY = re.compile(r"(?:星期|礼拜|周)([一二三四五六日天])")
_MONTH_DAY = re.compile(
    r"([0-9一二三四五六七八九十]{1,3})\s*月\s*([0-9一二三四五六七八九十]{1,3})\s*[日号]"
    r"|(?<!\d)\d{4}[-/](\d{1,2})[-/](\d{1,2})(?!\d)"
)


def _calendar_number(text: str) -> int:
    if text.isdecimal():
        return int(text)
    digits = "一二三四五六七八九"
    if len(text) == 1 and text in digits:
        return digits.index(text) + 1
    tens, sep, ones = text.partition("十")
    if (
        not sep
        or tens not in ("", "一", "二", "三")
        or (ones and (len(ones) != 1 or ones not in digits))
    ):
        return 0
    return (digits.index(tens) + 1 if tens else 1) * 10 + (
        digits.index(ones) + 1 if ones else 0
    )


def calendar_terms(text: str) -> set[str]:
    """Add shared calendar terms without replacing the original words or year."""
    terms = {"weekday:" + ("日" if d == "天" else d) for d in _WEEKDAY.findall(text)}
    for m, d, iso_m, iso_d in _MONTH_DAY.findall(text):
        month, day = _calendar_number(m or iso_m), _calendar_number(d or iso_d)
        if 1 <= month <= 12 and 1 <= day <= 31:
            terms.add(f"monthday:{month}-{day}")
    for period, patterns in (
        ("month", ("首月", "第一个月", "第1个月")),
        ("week", ("首周", "第一周", "第1周")),
    ):
        if any(word in text for word in patterns):
            terms.add("first:" + period)
    # 口语问下个月，制度常写次月。保留相对含义，不能把常规制度限定在某个年份。
    if any(word in text for word in ("次月", "下月", "下个月")):
        terms.add("relative:next-month")
    return terms


_CHINESE_NUMBER = re.compile(r"[零〇一二两三四五六七八九十百千]+")
_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIGITS.update({"两": 2, "〇": 0})


def written_numbers(text: str) -> set[str]:
    """补充常用中文整数写法，原词仍保留。避免把普通单字一、两当成金额。"""
    numbers = set()
    for raw in _CHINESE_NUMBER.findall(text):
        if not any(unit in raw for unit in "十百千"):
            continue
        total, digit, previous = 0, None, 10000
        for char in raw:
            if char in _DIGITS:
                digit = _DIGITS[char]
                continue
            unit = {"十": 10, "百": 100, "千": 1000}[char]
            if unit >= previous:
                break
            total += (digit if digit is not None else 1) * unit
            digit, previous = None, unit
        else:
            numbers.add(str(total + (digit or 0)))
    return numbers


def month_terms(text: str) -> set[str]:
    # 只问月份时也需要匹配标题中的阿拉伯数字。单独建词，不把月份当成精确日期。
    months = re.findall(r"([0-9一二三四五六七八九十]{1,2})\s*月", text)
    months.extend(re.findall(r"(?<!\d)\d{4}[-/](\d{1,2})[-/]\d{1,2}(?!\d)", text))
    return {f"month:{n}" for raw in months if 1 <= (n := _calendar_number(raw)) <= 12}


def tokenize(text: str) -> list[str]:
    """连续汉字取单字和相邻双字，保留英文词、编号和小数。"""
    # 同时保留原始词与等价词，避免中文数字或日期归一后丢失原文匹配机会。
    text = normalise(text)
    tokens = sorted(calendar_terms(text) | written_numbers(text) | month_terms(text))
    for run in _RUN.findall(text):
        if run.isascii():
            tokens.append(run)
        else:
            tokens.extend(run)
            tokens.extend(a + b for a, b in zip(run, run[1:]))
    return tokens


def content_tokens(text: str) -> list[str]:
    """去掉虚词之后的查询词，用来算“这个问题被文档覆盖了多少”。"""
    kept = []
    for token in tokenize(text):
        if token in STOP_WORDS:
            continue
        if all(char in STOP_CHARS for char in token):
            continue
        kept.append(token)
    return kept
