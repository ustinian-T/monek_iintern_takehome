"""时间表达式解析。相对日期使用服务配置的业务基准日。"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
              "七": 7, "八": 8, "九": 9, "十": 10}

_NUM = r"\d{1,2}|[一二两三四五六七八九十]{1,3}"
_MONTH = re.compile(r"(%s)\s*月(?:份)?" % _NUM)
_YEAR = re.compile(r"(20\d{2})\s*年")
_FULL_DATE = re.compile(r"(20\d{2})[-/年]\s*(\d{1,2})[-/月]\s*(\d{1,2})\s*[日号]?")
_DAY = re.compile(r"(%s)\s*[日号]" % _NUM)
_WEEK = re.compile(r"第\s*(%s)\s*周" % _NUM)
_RANGE = r"(?:到|至|~|～|-|—|–)"

#: 成段的说法。先匹配这些，匹配到的片段从文本里抠掉，避免被当成两个孤立日期。
_DATE_RANGE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月\s*(%s)\s*[日号]?\s*%s\s*(?:(20\d{2})\s*年)?\s*(?:(%s)\s*月)?\s*(%s)\s*[日号]"
    % (_NUM, _NUM, _RANGE, _NUM, _NUM)
)
_MONTH_RANGE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?\s*%s\s*(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?" % (_NUM, _RANGE, _NUM)
)
_DAY_RANGE = re.compile(r"(%s)\s*[日号]\s*%s\s*(%s)\s*[日号]" % (_NUM, _RANGE, _NUM))

RELATIVE_WHOLE = ("最近", "近期", "这段时间", "整体", "总体", "目前为止", "至今", "累计", "全部时间")
#: 指向未来的说法：数据区间之外，只能如实说没有数据。
RELATIVE_FUTURE = {
    "明天": 1, "后天": 2, "下周": 7, "下个星期": 7, "下星期": 7, "未来": 7,
    "接下来": 7, "下个月": 30, "下月": 30, "明年": 365, "以后": 30, "之后": 7,
}


def cn_number(text: str) -> Optional[int]:
    text = (text or "").strip()
    if text.isdigit():
        return int(text)
    if not text or any(char not in _CN_DIGITS for char in text):
        return None
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    match = re.fullmatch(r"([一二两三四五六七八九]?)十([一二三四五六七八九]?)", text)
    if match:
        return _CN_DIGITS.get(match[1], 1) * 10 + _CN_DIGITS.get(match[2], 0)
    return None


def month_window(year: int, month: int) -> tuple[str, str]:
    last = monthrange(year, month)[1]
    return date(year, month, 1).isoformat(), date(year, month, last).isoformat()


@dataclass
class TimeSpec:
    windows: list[tuple[str, str]] = field(default_factory=list)
    as_of: Optional[date] = None
    year: Optional[int] = None
    explicit: bool = False
    whole_period: bool = False
    first_month: bool = False
    unresolved: bool = False
    future: bool = False
    relative_now: bool = False
    """问的是“今天/现在/目前”。它只决定按哪天判生效，不产生数据区间。"""
    labels: list[str] = field(default_factory=list)

    @property
    def window(self) -> Optional[tuple[str, str]]:
        return self.windows[0] if self.windows else None

    @property
    def compare(self) -> Optional[tuple[str, str]]:
        return self.windows[1] if len(self.windows) > 1 else None


def _clamp_day(year: int, month: int, day: int) -> date:
    month = min(max(month, 1), 12)
    last = monthrange(year, month)[1]
    return date(year, month, min(max(day, 1), last))


def _time_text(text: str) -> str:
    # 先隔离门店和商品编号，避免去空格后把编号末位读成月份十位。
    without_ids = re.sub(r"(?<![A-Za-z0-9])[SP]\s*[0-9]+(?![0-9])", " ", text, flags=re.I)
    return re.sub(r"\s+", "", without_ids)


def parse_time(text: str, today: date) -> TimeSpec:
    """把问句里的时间说法解析成闭区间。找不到时间就返回空的 TimeSpec。"""
    spec = TimeSpec()
    cleaned = _time_text(text)
    # 独立的 YYYY-MM 是自然月。完整日期继续交给下面的严格日历校验。
    iso_month = re.compile(r"(?<![0-9])(20[0-9]{2})[-/]([0-9]+)(?![0-9]|[-/][0-9])")
    def chinese_month(match):
        spec.labels.append(match[0])
        return f"{match[1]}年{match[2]}月"
    cleaned = iso_month.sub(chinese_month, cleaned)
    # 现有中文年份解析支持 20xx。其他世纪不能被误解为基准年。
    if re.search(r"(?<![0-9])(?!20)[0-9]{4}[-/年][0-9]", cleaned):
        spec.unresolved = True
    year_match = _YEAR.search(cleaned)
    year = int(year_match.group(1)) if year_match else None
    if "去年" in cleaned:
        year = today.year - 1
    elif "今年" in cleaned or "本年" in cleaned:
        year = today.year
    spec.year = year or (today.year if _has_relative_now(cleaned) else None)
    base_year = year or today.year

    windows: list[tuple[str, str]] = []
    # 季度与离散月份可以并列，先摘出独立区间，再交给原有月份解析。
    rest = cleaned
    quarter = re.compile(r"(?<![零一二两三四五六七八九十\d])(?:(20\d{2})年)?第?([一二三四1-4])季度")
    for match in quarter.finditer(cleaned):
        qyear = int(match[1]) if match[1] else base_year
        first = 3 * cn_number(match[2]) - 2
        windows.append((month_window(qyear, first)[0], month_window(qyear, first + 2)[1]))
        spec.labels.append(match[0])
        rest = rest.replace(match[0], " ")
    # 最近 N 个月指基准日前 N 个完整自然月，跨年用年月序号换算。
    for match in re.finditer(r"(?:最近|过去|近|前)(" + _NUM + r")个月", cleaned):
        count = cn_number(match[1])
        if count:
            y, m = divmod(today.year * 12 + today.month - 1 - count, 12)
            last = today.replace(day=1) - timedelta(days=1)
            windows.append((date(y, m + 1, 1).isoformat(), last.isoformat()))
            spec.labels.append(match[0])
            rest = rest.replace(match[0], " ")

    # 尚未解析的季度或不确定月数即使与合法月份并列，也不能丢掉。
    spec.unresolved |= bool(re.search(r"(?:(?<![零一二两三四五六七八九十\d])第?[零一二两三四五六七八九十\d]+季度|(?:最近|过去|近|前)(?:几|若干|[零一二两三四五六七八九十\d]+)个月)", rest))
    # 校验原句中的完整数词，避免把“十三月”或“三十二日”的后半截当成合法字段。
    for match in re.finditer(r"(?<![零一二两三四五六七八九十0-9])([零一二两三四五六七八九十0-9]+)(月|日|号)", rest):
        number = cn_number(match[1]) if len(match[1]) <= 3 else None
        upper = 12 if match[2] == "月" else 31
        if number is None or not 1 <= number <= upper:
            spec.unresolved = True
    if re.search(r"20\d{2}[-/]\d{3,}[-/]|20\d{2}[-/]\d+[-/]\d{3,}", rest):
        spec.unresolved = True
    # 先解析闭区间再消费单点，否则带年份的起点会被提前摘走。
    def full_span(match):
        try:
            bounds = [date(*map(int, match.groups()[i:i + 3])).isoformat() for i in (0, 3)]
        except ValueError:
            spec.unresolved = True
        else:
            windows.append(tuple(sorted(bounds)))
            spec.labels.append(match[0])
        return " "

    rest = re.sub(_FULL_DATE.pattern + _RANGE + _FULL_DATE.pattern, full_span, rest)
    rest, ranged = _ranges(rest, base_year, spec)
    windows.extend(ranged)
    for match in list(_FULL_DATE.finditer(rest)):
        try:
            day = date(*map(int, match.groups()))
        except ValueError:
            spec.unresolved = True
        else:
            windows.append((day.isoformat(), day.isoformat()))
            spec.labels.append(match[0])
        rest = rest.replace(match[0], " ", 1)
    # 最近 N 天含基准日。保留输入中的其他区间，无法解析时交由规划器澄清。
    days_pattern = r"(?:最近|过去|近|前)([零一二两三四五六七八九十0-9几若干]+)天"
    for match in list(re.finditer(days_pattern, rest)):
        count = cn_number(match[1]) if len(match[1]) <= 6 else None
        if count and 0 < count <= today.toordinal():
            windows.append(((today - timedelta(days=count - 1)).isoformat(), today.isoformat()))
            spec.labels.append(match[0])
        else:
            spec.unresolved = True
        rest = rest.replace(match[0], " ", 1)
    if re.search(r"(?:最近|过去|近|前)(?:[零一二两三四五六七八九十百0-9几若干]+)(?:个?星期|周|年|天|个月)", rest):
        spec.unresolved = True
    windows.extend(_month_and_day_windows(rest, base_year, today, spec))

    windows.extend(_relative_windows(rest, today, spec, bool(windows)))
    if not windows:
        # 多个独立年份分别建窗，不让第一个年份覆盖其余年份。
        for match in _YEAR.finditer(rest):
            y = int(match[1])
            windows.append((date(y, 1, 1).isoformat(), date(y, 12, 31).isoformat()))
            spec.labels.append(match[0])

    spec.relative_now = any(word in cleaned for word in ("今天", "现在", "目前", "当前", "此刻"))
    if any(word in cleaned for word in RELATIVE_WHOLE) and not windows:
        spec.whole_period = True
    if "首月" in cleaned or "第一个月" in cleaned or "上市第一个月" in cleaned:
        spec.first_month = True

    unique: list[tuple[str, str]] = []
    for window in windows:
        if window not in unique:
            unique.append(window)
    unique.sort()
    spec.windows = unique
    if spec.year is None:
        # 没写年份时按契约的“今天”定年：问“618”指的是今年的 618，不是去年的。
        spec.year = int(unique[0][0][:4]) if unique else today.year
    spec.explicit = bool(unique) or spec.whole_period or spec.first_month
    spec.as_of = _as_of(spec, today)
    return spec


def _has_relative_now(text: str) -> bool:
    return any(word in text for word in ("现在", "目前", "当前", "今天", "最近", "今年"))


def _ranges(cleaned: str, year: int, spec: TimeSpec) -> tuple[str, list[tuple[str, str]]]:
    """先吃掉成段的说法，返回（剩余文本，区间）。"""
    windows: list[tuple[str, str]] = []

    def take(pattern, handler) -> None:
        nonlocal cleaned
        for match in list(pattern.finditer(cleaned)):
            window = handler(match)
            if window is None:
                continue
            windows.append(window)
            spec.labels.append(match.group(0))
            cleaned = cleaned.replace(match.group(0), "", 1)

    def date_range(match):
        y = int(match.group(1)) if match.group(1) else year
        month = cn_number(match.group(2))
        day = cn_number(match.group(3))
        end_month = cn_number(match[5]) if match[5] else month
        end_year = int(match[4]) if match[4] else y + int(end_month is not None and month is not None and end_month < month)
        end_day = cn_number(match[6])
        if not (month and day and end_month and end_day):
            return None
        if not (1 <= month <= 12 and 1 <= end_month <= 12):
            return None
        try:
            start, end = date(y, month, day), date(end_year, end_month, end_day)
        except ValueError:
            spec.unresolved = True
            return None
        return (min(start, end).isoformat(), max(start, end).isoformat())

    def month_range(match):
        y = int(match.group(1)) if match.group(1) else year
        first, last = cn_number(match[2]), cn_number(match[4])
        if not (first and last and 1 <= first <= 12 and 1 <= last <= 12):
            return None
        end_year = int(match[3]) if match[3] else y + int(last < first)
        if (end_year, last) < (y, first):
            spec.unresolved = True
            return None
        return (month_window(y, first)[0], month_window(end_year, last)[1])

    def day_range(match):
        # 月份从同一句里最近的“X 月”取；“S03 6 月”这种前面粘着编号的写法不能连着数字一起吃。
        month = None
        for candidate in _MONTH.finditer(cleaned):
            number = cn_number(candidate.group(1))
            if number and 1 <= number <= 12:
                month = number
        if not month:
            return None
        first, last = cn_number(match.group(1)), cn_number(match.group(2))
        if not (first and last):
            return None
        try:
            start, end = date(year, month, first), date(year, month, last)
        except ValueError:
            spec.unresolved = True
            return None
        return (min(start, end).isoformat(), max(start, end).isoformat())

    take(_DATE_RANGE, date_range)
    take(_MONTH_RANGE, month_range)
    take(_DAY_RANGE, day_range)
    return cleaned, windows


def _relative_windows(cleaned: str, today: date, spec: TimeSpec, has_windows: bool) -> list[tuple[str, str]]:
    windows: list[tuple[str, str]] = []
    # 自然周统一从周一开始。先匹配整段，防止“上周二”误算成整周。
    week = r"(?:上上|上|本|这|下下|下)(?:个?(?:星期|礼拜)|周)(?:[一二三四五六日天末八0-9])?"
    token = rf"(?:大前天|前天|前日|昨天|昨日|今天|今日|明天|后天|{week})"

    def calendar_bounds(label):
        offsets = {"大前天": -3, "前天": -2, "前日": -2, "昨天": -1, "昨日": -1,
                   "今天": 0, "今日": 0, "明天": 1, "后天": 2}
        if label in offsets:
            day = today + timedelta(days=offsets[label])
            return day, day
        match = re.fullmatch(r"(上上|上|本|这|下下|下)(?:个?(?:星期|礼拜)|周)(.*)", label)
        shift = {"上上":-2, "上":-1, "本":0, "这":0, "下":1, "下下":2}[match[1]]
        monday = today + timedelta(days=7*shift - today.weekday())
        if not match[2]:
            return monday, monday + timedelta(days=6)
        if match[2] == "末":
            return monday + timedelta(days=5), monday + timedelta(days=6)
        if match[2] not in "一二三四五六日天1234567":
            raise ValueError("无效星期")
        n = "一二三四五六日".find(match[2].replace("天","日"))
        day = monday + timedelta(days=n if n >= 0 else int(match[2])-1)
        return day, day

    matches = list(re.finditer(rf"({token})(?:{_RANGE}({token}))?", cleaned))
    for match in matches:
        # 单独的“今天”也用于询问现行规定；与其他窗口并列时则需要保留。
        if match[0] == "今天" and not has_windows and len(matches) == 1:
            continue
        try:
            start, end = calendar_bounds(match[1])
            if match[2]:
                end = calendar_bounds(match[2])[1]
            if end < start:
                raise ValueError("日期顺序倒置")
            windows.append((start.isoformat(), end.isoformat()))
        except (ValueError, OverflowError):
            spec.unresolved = True
        spec.labels.append(match[0])
        cleaned = cleaned.replace(match[0], " ", 1)
    for word, offset in RELATIVE_FUTURE.items():
        if word in cleaned:
            # 未来的问题落在数据区间之外，交给上层如实拒答。
            start = today + timedelta(days=1)
            windows.append((start.isoformat(), (today + timedelta(days=offset)).isoformat()))
            spec.labels.append(word)
            spec.future = True
            return windows
    if "上个月" in cleaned or "上月" in cleaned:
        anchor = today.replace(day=1) - timedelta(days=1)
        windows.append(month_window(anchor.year, anchor.month))
        spec.labels.append("上个月")
    if "本月" in cleaned or "这个月" in cleaned:
        windows.append(month_window(today.year, today.month))
        spec.labels.append("本月")
    if not has_windows and not windows:
        if "今年" in cleaned:
            windows.append((date(today.year, 1, 1).isoformat(), date(today.year, 12, 31).isoformat()))
            spec.labels.append("今年")
        if "去年" in cleaned:
            last_year = today.year - 1
            windows.append((date(last_year, 1, 1).isoformat(), date(last_year, 12, 31).isoformat()))
            spec.labels.append("去年")
    return windows


def _month_and_day_windows(
    cleaned: str, year: int, today: date, spec: TimeSpec
) -> list[tuple[str, str]]:
    """处理“6 月”“6 月 18 日”“六月第二周”“618”这类零散写法。"""
    windows: list[tuple[str, str]] = []
    months = [
        (match.start(), cn_number(match.group(1)))
        for match in _MONTH.finditer(cleaned)
        if cn_number(match.group(1)) and 1 <= (cn_number(match.group(1)) or 0) <= 12
    ]
    if not months:
        if "618" in cleaned:
            day = date(year, 6, 18)
            spec.labels.append("618")
            return [(day.isoformat(), day.isoformat())]
        for match in _DAY.finditer(cleaned):
            # “8 号那天”这种只说日、不说月的写法，留给追问继承月份。
            _ = match
        return windows

    for position, month in months:
        # 各个月份采用其前面最近的年份，处理跨年并列月份。
        prefix_years = list(re.finditer(r"20\d{2}年|去年|今年|本年", cleaned[:position]))
        if prefix_years:
            label = prefix_years[-1][0]
            year = int(label[:4]) if label[0].isdigit() else today.year - int(label == "去年")
        next_month = next((p for p, _ in months if p > position), len(cleaned))
        segment = cleaned[position:next_month]
        week = _WEEK.search(segment)
        if week:
            number = cn_number(week.group(1))
            if not number or (number - 1) * 7 >= monthrange(year, month)[1]:
                spec.unresolved = True
                continue
            start = _clamp_day(year, month, (number - 1) * 7 + 1)
            end = _clamp_day(year, month, number * 7)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月第%d周" % (month, number))
            continue
        days = [cn_number(match.group(1)) for match in _DAY.finditer(segment)]
        days = [day for day in days if day and 1 <= day <= 31]
        if not days:
            windows.append(month_window(year, month))
            spec.labels.append("%d月" % month)
            continue
        for day in days:
            try:
                point = date(year, month, day)
            except ValueError:
                spec.unresolved = True
                continue
            windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append("%d月%d日" % (month, day))
    return windows


def loose_days(text: str) -> list[int]:
    """只说了“8 号”没说月份时，把日号拿出来，交给追问用上一轮的月份补全。"""
    cleaned = _time_text(text)
    if _MONTH.search(cleaned):
        return []
    days = [cn_number(match.group(1)) for match in _DAY.finditer(cleaned)]
    return [day for day in days if day and 1 <= day <= 31]


def _as_of(spec: TimeSpec, today: date) -> date:
    """“当时有效”的判定时点：问的是过去，就用那段时间的最后一天。"""
    if not spec.windows:
        return today
    latest = max(window[1] for window in spec.windows)
    asked = date.fromisoformat(latest)
    return min(asked, today)


# 检索只需要一个可定位的日历时点。金额、活动编号和“过去一个月”均不指定制度版本。
# 先找出日期原文，再交给问答的日历校验，避免把大段检索文本当成多窗口统计题。
_POLICY_DATE = re.compile(
    rf"(?<![\d零一二两三四五六七八九十])(?:"
    rf"(?:(?:20\d{{2}}\s*年|今年|本年|去年)\s*)?(?:{_NUM})\s*月份?"
    rf"(?:\s*(?:{_NUM})\s*[日号])?"
    r"|20\d{2}[-/]\d{1,2}(?:[-/]\d{1,2})?(?!\d|[-/]\d)"
    r"|上个月|上月|本月|这个月)"
)


def policy_context(text: str, today: date) -> tuple[date | None, str]:
    """返回单一判定时点和去掉时间状语的主题。多个日期不能擅自选最后一个。"""
    matches = _POLICY_DATE.finditer(text)
    point = next(matches, None)
    if not point or next(matches, None):
        return None, text
    spec = parse_time(point[0], today)
    if spec.unresolved or len(spec.windows) != 1:
        return None, text
    suffix = text[point.end() :].lstrip()
    start, end = map(date.fromisoformat, spec.windows[0])
    # “切换日之前”不包含当天。月初指月首，整月及上中下旬按各段末日判定。
    boundary = re.match(r"(?:之前|以前|前(?!台)|初|上旬|中旬|下旬|末|底)", suffix)
    if boundary:
        label = boundary[0]
        if label.endswith("前"):
            end = start - timedelta(days=1)
        elif start != end:
            end = start.replace(day={"初": 1, "上旬": 10, "中旬": 20}.get(label, end.day))
        suffix = suffix[boundary.end() :]
    # “的时候”与周报措辞重合。只移除日期后缀，保留其余金额、商品名和门店编号。
    suffix = re.sub(r"^\s*(?:的时候|那时候|那时|当时)", "", suffix)
    return min(end, today), (text[: point.start()] + " " + suffix).strip()
