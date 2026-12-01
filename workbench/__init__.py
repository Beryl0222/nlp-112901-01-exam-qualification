"""招考咨询台工作台。

本包把来件资料包中的公告、附件、更正、申请叙述、补件凭证、座位与回执
组织成可反复办件的工作台。所有机器判断都保留可回看的文字位置（record id
与字符区间），规则实现集中在各子模块，不依赖第三方库。
"""

from .textutil import DateRef, TextSpan, find_span, parse_cn_date, split_sentences

__all__ = [
    "DateRef",
    "TextSpan",
    "find_span",
    "parse_cn_date",
    "split_sentences",
]
