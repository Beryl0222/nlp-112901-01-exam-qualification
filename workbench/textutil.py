"""原文定位与中文日期解析。

工作台的一切结论都必须能回指到资料包里的原文：``TextSpan`` 记录资料编号、
字符起止区间与原文摘录。换行是原文的一部分，因此区间按完整 ``text`` 计算，
不做折叠。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _cn_number(token: str) -> int | None:
    """解析“一、两、十、十二、二十”这类简单位数，不支持年份大写写法。"""
    if token.isdigit():
        return int(token)
    if not token:
        return None
    if token == "十":
        return 10
    if token.startswith("十"):
        rest = token[1:]
        if rest in _CN_DIGITS:
            return 10 + _CN_DIGITS[rest]
        return None
    if "十" in token:
        head, _, tail = token.partition("十")
        if head not in _CN_DIGITS or tail not in _CN_DIGITS:
            return None
        return _CN_DIGITS[head] * 10 + _CN_DIGITS[tail]
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    return None


@dataclass(frozen=True)
class TextSpan:
    """一段原文的可回看位置。"""

    record_id: str
    start: int
    end: int
    excerpt: str

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "start": self.start,
            "end": self.end,
            "excerpt": self.excerpt,
        }


@dataclass(frozen=True)
class DateRef:
    """原文中出现的日期（年份可能由上下文补全）。"""

    year: int
    month: int
    day: int
    span: TextSpan

    @property
    def iso(self) -> str:
        return f"{self.year:04d}-{self.month:02d}-{self.day:02d}"

    def to_dict(self) -> dict:
        return {"date": self.iso, **self.span.to_dict()}


def find_span(record_id: str, text: str, needle: str) -> TextSpan:
    """在原文中定位一段原话；找不到属于建模错误，直接抛出。"""
    index = text.find(needle)
    if index < 0:
        raise KeyError(f"{record_id} 原文中找不到：{needle!r}")
    return TextSpan(record_id, index, index + len(needle), needle)


_SENTENCE_BREAK = re.compile(r"(?<=[。！？；])")


def split_sentences(text: str) -> list[tuple[int, int, str]]:
    """按句末标点切句，返回每句的 (start, end, 原文)，保留换行。"""
    result: [] = []
    cursor = 0
    for part in _SENTENCE_BREAK.split(text):
        if not part:
            continue
        start = text.find(part, cursor)
        end = start + len(part)
        result.append((start, end, part))
        cursor = end
    return result


_FULL_DATE = re.compile(r"(?P<y>\d{4})年(?P<m>\d{1,2})月(?P<d>\d{1,2})日")
_MONTH_DAY = re.compile(r"(?<!\d)(?P<m>\d{1,2}|十[一二]?|[一二三四五六七八九十]{1,3})月(?P<d>\d{1,2}|十[一二]?|[一二三四五六七八九十]{1,3})日")
_MONTH_END = re.compile(r"(?<!\d)(?P<m>\d{1,2}|十[一二]?|[一二三四五六七八九十]{1,3})月底")


def parse_cn_date(
    record_id: str,
    text: str,
    needle: str,
    *,
    default_year: int,
) -> DateRef:
    """解析资料原话里的日期。

    只写“8月26日”“月底”时由 ``default_year`` 补全年份；带年份的写法以原文
    为准。``needle`` 是待解析的原话片段，区间仍落在整篇 ``text`` 上。
    """
    base = find_span(record_id, text, needle)

    full = _FULL_DATE.search(needle)
    if full:
        return DateRef(
            int(full.group("y")),
            int(full.group("m")),
            int(full.group("d")),
            base,
        )

    month_day = _MONTH_DAY.search(needle)
    if month_day:
        month = _cn_number(month_day.group("m"))
        day = _cn_number(month_day.group("d"))
        if month is None or day is None:
            raise ValueError(f"{record_id} 日期无法解析：{needle!r}")
        return DateRef(default_year, month, day, base)

    month_end = _MONTH_END.search(needle)
    if month_end:
        month = _cn_number(month_end.group("m"))
        if month is None:
            raise ValueError(f"{record_id} 日期无法解析：{needle!r}")
        # “月底”是预计拿证、预计毕业的口径，按该月最后一天落位。
        if month == 12:
            day = 31
        elif month in (1, 3, 5, 7, 8, 10):
            day = 31
        else:
            day = 30
        return DateRef(default_year, month, day, base)

    raise ValueError(f"{record_id} 中没有可识别的日期：{needle!r}")
