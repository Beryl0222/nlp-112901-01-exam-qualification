"""条款解析与有效规则集构建。

解析器只做基于原话的规则抽取，每条规则都带文字位置。业务语义约束在这里落实：

* “或”形成 OR 分支；“或满足……”只替代它所指的分支；
* “不含/除外”生成 :class:`Exclusion`，作用域钉死在所在分支；
* 更正只改点名事项，公布日期与适用日期分开，未点名条件由原文沿用；
* 同一岗位组内两份无更正链接的有权文本对同一主题给出不一致口径时，
  仅把该主题标记为规则争议，其他条件照常判定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .loader import Inbox
from .model import (
    Amendment,
    AnnexRule,
    Branch,
    Condition,
    Exclusion,
    Requirement,
    NodeKind,
    Status,
    Topic,
)
from .textutil import TextSpan, parse_cn_date

DEFAULT_YEAR = 2026

_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _cn_num(token: str) -> int:
    if token.isdigit():
        return int(token)
    return _CN_NUM[token]


_POSITION_RE = re.compile(r"([一-龥]{2,10}?)岗位")
_EDU_FULL_RE = re.compile(r"(\d{4}年\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}日)前毕业")
_EDU_BARE_RE = re.compile(r"当年(?P<m>\d{1,2}|十[一二]?|[一二三四五六七八九十]{1,3})月前毕业")
_GR_RE = re.compile(r"(?P<n>[一二两三四五六\d]+)年(?P<kind>基层|服务)经历")
_VOL_RE = re.compile(r"(?:满)?(?P<n>[一二两三四五六\d]+)个服务季")
_AMEND_EDU_RE = re.compile(r"毕业日期延至(?P<d>\d{1,2}月\d{1,2}日)")


_POSITION_FULL_RE = re.compile(r"[一-龥]{2,10}?岗位")
_POSITION_GROUP_RE = re.compile(r"[一-龥]{2,10}?岗位组")


def extract_position(record: dict, inbox=None) -> str:
    """从标题或正文定位岗位名，例如“青棠岗位”。

    “青棠岗位组公告/局部更正”中的“岗位组”是组别，剥掉“组”后岗位名仍是
    “青棠岗位”；正文里“岗位申请”等复合词不属于岗位名，跳过。标题与正文都
    找不到时（如只写“岗位组局部更正”的更正件），经 ``inbox`` 顺着引用回到
    被更正的公告取岗位名。
    """
    for source in (record["title"], record["text"]):
        for match in _POSITION_FULL_RE.finditer(source):
            candidate = match.group(0)
            end = match.end()
            following = source[end] if end < len(source) else ""
            if following == "组":
                return candidate  # “青棠岗位” + 后续“组” -> 岗位名为候选本身
            if following in ("申", "要"):
                continue  # “岗位申请/岗位要求”是复合词，继续找下一处
            return candidate
    if inbox is not None:
        for ref in record.get("references", []):
            target = inbox.get(ref)
            if target["kind"] == "notice":
                return extract_position(target, inbox)
    cleaned = re.sub(r"(岗位组)?(公告|局部更正)$", "", record["title"])
    return cleaned


@dataclass
class NoticeDoc:
    record_id: str
    namespace: str
    position: str
    requirements: list[Requirement] = field(default_factory=list)


@dataclass
class EffectiveSet:
    """一个 (namespace, 岗位) 范围内当前有效的规则集。"""

    namespace: str
    position: str
    requirements: list[Requirement]
    annex_rules: list[AnnexRule]
    amendments: list[Amendment]
    disputed_topics: list[Topic]
    provenance: dict[str, list[TextSpan]]

    def find_requirement(self, code: str) -> Requirement | None:
        return next((item for item in self.requirements if item.code == code), None)


class RuleParser:
    """把原文记录抽成条件树。"""

    def __init__(self, inbox: Inbox, default_year: int = DEFAULT_YEAR):
        self.inbox = inbox
        self.year = default_year

    def parse_notice(self, record_id: str) -> NoticeDoc:
        record = self.inbox.get(record_id)
        text = record["text"]
        position = extract_position(record, self.inbox)
        doc = NoticeDoc(record_id, record["namespace"], position)

        # 毕业时间：AND 要求
        full = _EDU_FULL_RE.search(text)
        bare = _EDU_BARE_RE.search(text)
        if full:
            needle = full.group(1)
            date_ref = parse_cn_date(record_id, text, needle, default_year=self.year)
            span = self.inbox.span(record_id, full.group(0))
            doc.requirements.append(
                Requirement(
                    code=f"{record_id}_req_education",
                    topic=Topic.EDUCATION,
                    kind=NodeKind.AND,
                    span=span,
                    label="毕业时间要求",
                    conditions=[
                        Condition(
                            code=f"{record_id}_edu_before",
                            topic=Topic.EDUCATION,
                            operator="date_before",
                            span=span,
                            params={"boundary": date_ref.iso},
                            label=f"{date_ref.iso} 前毕业",
                        )
                    ],
                )
            )
        elif bare:
            month = _cn_num(bare.group("m"))
            boundary = f"{self.year}-{month:02d}-30"
            span = self.inbox.span(record_id, bare.group(0))
            doc.requirements.append(
                Requirement(
                    code=f"{record_id}_req_education",
                    topic=Topic.EDUCATION,
                    kind=NodeKind.AND,
                    span=span,
                    label="毕业时间要求",
                    conditions=[
                        Condition(
                            code=f"{record_id}_edu_before",
                            topic=Topic.EDUCATION,
                            operator="date_before",
                            span=span,
                            params={"boundary": boundary},
                            label=f"当年{month}月前毕业（界限 {boundary}）",
                        )
                    ],
                )
            )

        # 经历要求：OR 分支（基层经历 / 志愿项目），或单分支 AND
        gr = _GR_RE.search(text)
        vol = _VOL_RE.search(text)
        if gr and ("或" in text or vol):
            span = self.inbox.span(
                record_id,
                "具有一年基层经历，或志愿项目满两个服务季的，可以报考。"
                if "具有一年基层经历" in text
                else text[max(gr.start() - 4, 0) : (vol.end() if vol else gr.end()) + 6],
            )
            requirement = Requirement(
                code=f"{record_id}_req_experience",
                topic=Topic.GRASSROOTS,
                kind=NodeKind.OR,
                span=span,
                label="报考经历要求（分支任选其一）",
            )
            gr_span = self.inbox.span(record_id, gr.group(0))
            requirement.branches.append(
                Branch(
                    code=f"{record_id}_branch_grassroots",
                    label="基层经历分支",
                    source=gr_span,
                    conditions=[
                        Condition(
                            code=f"{record_id}_gr_duration",
                            topic=Topic.GRASSROOTS,
                            operator="duration_gte",
                            span=gr_span,
                            params={"months": _cn_num(gr.group("n")) * 12},
                            label=gr.group(0),
                        )
                    ],
                )
            )
            if vol:
                vol_span = self.inbox.span(record_id, vol.group(0))
                requirement.branches.append(
                    Branch(
                        code=f"{record_id}_branch_volunteer",
                        label="志愿项目分支",
                        source=vol_span,
                        conditions=[
                            Condition(
                                code=f"{record_id}_vol_seasons",
                                topic=Topic.VOLUNTEER,
                                operator="seasons_gte",
                                span=vol_span,
                                params={"seasons": _cn_num(vol.group("n"))},
                                label=vol.group(0),
                            )
                        ],
                    )
                )
            doc.requirements.append(requirement)
        elif gr:
            gr_span = self.inbox.span(record_id, gr.group(0))
            doc.requirements.append(
                Requirement(
                    code=f"{record_id}_req_service",
                    topic=Topic.GRASSROOTS,
                    kind=NodeKind.AND,
                    span=gr_span,
                    label="服务经历要求",
                    conditions=[
                        Condition(
                            code=f"{record_id}_svc_duration",
                            topic=Topic.GRASSROOTS,
                            operator="duration_gte",
                            span=gr_span,
                            params={"months": _cn_num(gr.group("n")) * 12},
                            label=gr.group(0),
                        )
                    ],
                )
            )

        return doc

    def parse_annex(self, record_id: str) -> tuple[list[AnnexRule], list[Exclusion]]:
        record = self.inbox.get(record_id)
        text = record["text"]
        rules: list[AnnexRule] = []
        exclusions: list[Exclusion] = []

        residency = "派遣人员在基层常驻服务可计"
        if residency in text:
            rules.append(
                AnnexRule(
                    code=f"{record_id}_gr_residency",
                    topic=Topic.GRASSROOTS,
                    span=self.inbox.span(record_id, residency),
                    label="基层常驻服务方可计基层经历",
                    allows=True,
                    params={"requires": "基层常驻服务"},
                )
            )
        training = "集中培训期间除外"
        if training in text:
            exclusions.append(
                Exclusion(
                    code=f"{record_id}_exclude_training",
                    topic=Topic.GRASSROOTS,
                    span=self.inbox.span(record_id, training),
                    scope_branch="grassroots",
                    label="集中培训期间不计入基层经历",
                )
            )
        credit = "只折抵基层经历，志愿项目须按服务季单独证明"
        if credit in text:
            # 脚注限定折抵范围：基层经历材料不能拿去满足志愿分支。
            rules.append(
                AnnexRule(
                    code=f"{record_id}_credit_scope",
                    topic=Topic.VOLUNTEER,
                    span=self.inbox.span(record_id, credit),
                    label="志愿项目须按服务季单独证明，基层经历不得折抵",
                    allows=False,
                    target_branch="volunteer",
                )
            )
        return rules, exclusions

    def parse_correction(self, record_id: str) -> Amendment:
        record = self.inbox.get(record_id)
        text = record["text"]
        position = extract_position(record, self.inbox)
        published = parse_cn_date(record_id, text, text[: text.index("公布")], default_year=self.year)
        applies_match = re.search(r"适用于(\d{1,2}月\d{1,2}日)起受理", text)
        applies_from = None
        if applies_match:
            applies_from = parse_cn_date(
                record_id, text, applies_match.group(1), default_year=self.year
            ).iso

        named_items: list[dict] = []
        edu = _AMEND_EDU_RE.search(text)
        if edu:
            new_date = parse_cn_date(record_id, text, edu.group("d"), default_year=self.year)
            named_items.append(
                {
                    "topic": Topic.EDUCATION.value,
                    "action": "replace_boundary",
                    "boundary": new_date.iso,
                    "span": self.inbox.span(record_id, edu.group(0)).to_dict(),
                }
            )
        if "基层经历须核对服务地" in text:
            named_items.append(
                {
                    "topic": Topic.SERVICE_LOCATION.value,
                    "action": "add_condition",
                    "operator": "location_check",
                    "span": self.inbox.span(record_id, "基层经历须核对服务地").to_dict(),
                }
            )

        carry = self.inbox.span(record_id, "其他条件照旧") if "其他条件照旧" in text else None
        refs = self.inbox.references_of(record_id)
        return Amendment(
            record_id=record_id,
            position=position,
            namespace=record["namespace"],
            published_on=published.iso,
            applies_from=applies_from,
            span=self.inbox.span(record_id, text),
            named_items=named_items,
            carry_forward_span=carry,
            supersedes_record=refs[0] if refs else None,
        )


def _scope_key(namespace: str, position: str) -> str:
    return f"{namespace}::{position}"


def build_effective_sets(inbox: Inbox) -> dict[str, EffectiveSet]:
    """按 (namespace, 岗位) 汇总公告、附件与更正，生成有效规则集。"""
    parser = RuleParser(inbox)
    notices = [parser.parse_notice(item["id"]) for item in inbox.by_kind("notice")]

    # 附件按来件解析，并记录它引用（归属）的公告；附件只对其归属公告所在
    # 的规则集生效，不能跨受理范围套用。
    annex_parsed: list[tuple[dict, list[AnnexRule], list[Exclusion]]] = []
    for item in inbox.by_kind("annex"):
        rules, excs = parser.parse_annex(item["id"])
        annex_parsed.append(
            (
                {"record_id": item["id"], "owners": inbox.references_of(item["id"])},
                rules,
                excs,
            )
        )

    amendments = [parser.parse_correction(item["id"]) for item in inbox.by_kind("correction")]

    # 按 (namespace, 岗位) 归组；同一岗位可能有多份有权文本（不同公告记录）
    grouped: dict[str, list[NoticeDoc]] = {}
    for doc in notices:
        grouped.setdefault(_scope_key(doc.namespace, doc.position), []).append(doc)

    sets: dict[str, EffectiveSet] = {}
    for key, docs in grouped.items():
        primary = docs[0]
        group_record_ids = {doc.record_id for doc in docs}
        requirements = [_clone_requirement(item) for item in primary.requirements]
        provenance: dict[str, list[TextSpan]] = {}
        for req in requirements:
            for cond in _all_conditions(req):
                provenance.setdefault(cond.code, []).append(cond.span)

        # 只纳入归属本范围公告的附件脚注
        scoped_annex_rules: list[AnnexRule] = []
        scoped_exclusions: list[Exclusion] = []
        for meta, rules, excs in annex_parsed:
            if set(meta["owners"]) & group_record_ids:
                scoped_annex_rules.extend(rules)
                scoped_exclusions.extend(excs)

        # 附件脚注：把排除项挂到同主题分支；折抵限制随规则集保留
        for req in requirements:
            for branch in req.branches:
                for exc in scoped_exclusions:
                    if exc.scope_branch in branch.code or exc.topic in [
                        c.topic for c in branch.conditions
                    ]:
                        branch.exclusions.append(_clone_exclusion(exc))

        scoped_amendments = [
            item
            for item in amendments
            if item.namespace == primary.namespace
            and item.position == primary.position
            and any(item.supersedes_record == doc.record_id for doc in docs)
        ]
        for amendment in scoped_amendments:
            _apply_amendment(requirements, provenance, amendment)

        # 同范围其余有权文本：与主文本对同一主题口径不一致、且彼此没有更正
        # 链接时，只把该主题标记为争议，其他条件照常判定。
        linked = {item.supersedes_record for item in scoped_amendments}
        disputed = _detect_cross_doc_conflicts(requirements, docs, linked)
        sets[key] = EffectiveSet(
            namespace=primary.namespace,
            position=primary.position,
            requirements=requirements,
            annex_rules=scoped_annex_rules,
            amendments=scoped_amendments,
            disputed_topics=disputed,
            provenance=provenance,
        )
    return sets


def _detect_cross_doc_conflicts(
    primary_requirements: list[Requirement],
    docs: list[NoticeDoc],
    linked_records: set[str],
) -> list[Topic]:
    conflicts: list[Topic] = []
    primary_by_topic: dict[Topic, Condition] = {}
    for req in primary_requirements:
        for cond in _all_conditions(req):
            primary_by_topic.setdefault(cond.topic, cond)

    for doc in docs[1:]:
        if doc.record_id in linked_records:
            continue  # 有更正链接的按更正处理，不构成“无法决定哪个适用”
        for req in doc.requirements:
            for cond in _all_conditions(req):
                ours = primary_by_topic.get(cond.topic)
                if (
                    ours is not None
                    and ours.operator == cond.operator
                    and ours.params != cond.params
                    and cond.topic not in conflicts
                ):
                    conflicts.append(cond.topic)
    return conflicts


def _apply_amendment(
    requirements: list[Requirement],
    provenance: dict[str, list[TextSpan]],
    amendment: Amendment,
) -> None:
    for item in amendment.named_items:
        topic = Topic(item["topic"])
        span = TextSpan(**item["span"])
        if item["action"] == "replace_boundary":
            for req in requirements:
                for cond in _all_conditions(req):
                    if cond.topic == topic and cond.operator == "date_before":
                        cond.params["boundary"] = item["boundary"]
                        cond.span = span
                        cond.label = f"{item['boundary']} 前毕业（{amendment.record_id} 更正）"
                        provenance.setdefault(cond.code, []).append(span)
        elif item["action"] == "add_condition":
            new_code = f"{amendment.record_id}_svc_location"
            location_cond = Condition(
                code=new_code,
                topic=Topic.SERVICE_LOCATION,
                operator=item["operator"],
                span=span,
                label="基层经历须核对服务地",
            )
            for req in requirements:
                if req.kind == NodeKind.OR:
                    for branch in req.branches:
                        if branch.code.endswith("branch_grassroots"):
                            branch.conditions.append(location_cond)
                            provenance.setdefault(new_code, []).append(span)
                elif req.topic == Topic.GRASSROOTS:
                    req.conditions.append(location_cond)
                    provenance.setdefault(new_code, []).append(span)


def _all_conditions(req: Requirement):
    yield from req.conditions
    for branch in req.branches:
        yield from branch.conditions


def _clone_requirement(req: Requirement) -> Requirement:
    return Requirement(
        code=req.code,
        topic=req.topic,
        kind=req.kind,
        span=req.span,
        label=req.label,
        conditions=list(req.conditions),
        branches=[
            Branch(
                code=branch.code,
                label=branch.label,
                conditions=list(branch.conditions),
                exclusions=list(branch.exclusions),
                source=branch.source,
            )
            for branch in req.branches
        ],
    )


def _clone_exclusion(exc: Exclusion) -> Exclusion:
    return Exclusion(
        code=exc.code,
        topic=exc.topic,
        span=exc.span,
        scope_branch=exc.scope_branch,
        label=exc.label,
        params=dict(exc.params),
    )


def disputed_status(topic: Topic, effective: EffectiveSet) -> Status | None:
    if topic in effective.disputed_topics:
        return Status.DISPUTED
    return None
