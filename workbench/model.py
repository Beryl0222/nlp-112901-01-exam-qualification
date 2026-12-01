"""领域模型。

规则引擎处理的对象全部在这里集中定义。设计要点：

* 每个条件节点都带 :class:`~workbench.textutil.TextSpan`，结论可回看原文。
* 申请人“说自己有什么”（claim）与凭证“证实了什么”（fact）分开建模，
  两者互斥时记录争议出处，而不是互相覆盖。
* 结论只有四档：通过、不合格、待补件/待核验、规则争议待人工。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .textutil import TextSpan


class NodeKind(str, Enum):
    """条件树节点类型。"""

    AND = "and"          # 同时满足
    OR = "or"            # 分支任选其一；“或满足……”只替代它所指的分支
    CONDITION = "condition"
    EXCLUSION = "exclusion"  # “不含/除外”，作用域仅限所在分支


class Topic(str, Enum):
    """条件主题，也是座位核验能力的匹配口径。"""

    EDUCATION = "education"            # 毕业时间
    GRASSROOTS = "grassroots"          # 基层经历
    VOLUNTEER = "volunteer"            # 志愿项目服务季
    SERVICE_LOCATION = "service_location"  # 服务地核对（更正追加）
    GENERIC = "generic"                # 尚未细分的其他条件


class Status(str, Enum):
    """单项条件的机器判定。"""

    PASS = "pass"
    FAIL = "fail"                # 凭证已证实不合格
    PENDING = "pending"          # 材料暂缺/疑点待人工核验
    DISPUTED = "disputed"        # 有权文本交叉冲突，需人工决定适用规则


class ItemKind(str, Enum):
    """申请材料条目的性质。"""

    CLAIM = "claim"     # 申请人陈述
    FACT = "fact"       # 凭证证实的事实
    EXPECTATION = "expectation"  # 预计性陈述（预计毕业、月底拿证等）
    AVAILABILITY = "availability"  # 可到场时间


class AppointmentState(str, Enum):
    """预约座位的生命周期。"""

    HELD = "held"                  # 现行有效，对申请人构成承诺
    NEEDS_RESCHEDULE = "needs_reschedule"  # 原座位查不了新疑点，待改约
    REPLACED = "replaced"          # 已由新座位替换，原座位释放
    CANCELLED = "cancelled"        # 无疑点或申请人退出，座位释放


class ScopeLevel(str, Enum):
    PASS_OK = "pass_ok"                          # 全部条件已证实通过，可办结
    RULE_DISPUTE = "rule_dispute"          # 规则适用争议
    MATERIAL_CONFLICT = "material_conflict"  # 陈述与凭证互斥
    MISSING_MATERIAL = "missing_material"    # 材料暂缺
    CONFIRMED_FAIL = "confirmed_fail"        # 凭证证实不合格（可与暂缺并存）


@dataclass
class Condition:
    """叶子条件。

    operator 目前支持：
    * ``date_before``：事实日期不晚于 ``boundary``（含当日）；
    * ``duration_gte``：经历时长（月）不低于 ``months``；
    * ``seasons_gte``：志愿服务季数不低于 ``seasons``；
    * ``location_check``：须核对服务地；
    * ``truthy``：须有凭证支持的一般条件。

    条件节点是可变的：更正可以点名替换界限（出处通过 provenance 追加保留，
    原文条件并不被覆盖丢失）。
    """

    code: str
    topic: Topic
    operator: str
    span: TextSpan
    params: dict = field(default_factory=dict)
    label: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "topic": self.topic.value,
            "operator": self.operator,
            "label": self.label,
            "params": self.params,
            "source": self.span.to_dict(),
        }


@dataclass(frozen=True)
class Exclusion:
    """排除项，例如“集中培训期间除外”“不含……”。

    作用域被显式钉在所在分支（``scope_branch``），禁止越过分支否掉整条资格。
    """

    code: str
    topic: Topic
    span: TextSpan
    scope_branch: str
    label: str = ""
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "topic": self.topic.value,
            "scope_branch": self.scope_branch,
            "label": self.label,
            "params": self.params,
            "source": self.span.to_dict(),
        }


@dataclass
class Branch:
    """OR 下的一个备选分支，内部条件之间是 AND。"""

    code: str
    label: str
    conditions: list[Condition] = field(default_factory=list)
    exclusions: list[Exclusion] = field(default_factory=list)
    source: TextSpan | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "label": self.label,
            "conditions": [item.to_dict() for item in self.conditions],
            "exclusions": [item.to_dict() for item in self.exclusions],
            "source": self.source.to_dict() if self.source else None,
        }


@dataclass
class Requirement:
    """一条岗位要求：AND 条件组，或 OR 分支组。"""

    code: str
    topic: Topic
    kind: NodeKind
    span: TextSpan
    conditions: list[Condition] = field(default_factory=list)
    branches: list[Branch] = field(default_factory=list)
    label: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "topic": self.topic.value,
            "kind": self.kind.value,
            "label": self.label,
            "source": self.span.to_dict(),
            "conditions": [item.to_dict() for item in self.conditions],
            "branches": [item.to_dict() for item in self.branches],
        }


@dataclass
class AnnexRule:
    """附件/脚注规则：既可能补充定义，也可能限制折抵口径。"""

    code: str
    topic: Topic
    span: TextSpan
    label: str
    allows: bool
    target_branch: str | None = None  # 钉住作用分支，None 表示同主题通用
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "topic": self.topic.value,
            "label": self.label,
            "allows": self.allows,
            "target_branch": self.target_branch,
            "params": self.params,
            "source": self.span.to_dict(),
        }


@dataclass
class Amendment:
    """一则更正。

    公布日期（published_on）与适用日期（applies_from）分开保存；更正只改
    ``named_items`` 点名的事项，其余条件由原文本沿用。
    """

    record_id: str
    position: str
    namespace: str
    published_on: str
    applies_from: str | None
    span: TextSpan
    named_items: list[dict] = field(default_factory=list)
    carry_forward_span: TextSpan | None = None
    supersedes_record: str | None = None

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "position": self.position,
            "namespace": self.namespace,
            "published_on": self.published_on,
            "applies_from": self.applies_from,
            "named_items": self.named_items,
            "carry_forward": self.carry_forward_span.to_dict()
            if self.carry_forward_span
            else None,
            "supersedes_record": self.supersedes_record,
            "source": self.span.to_dict(),
        }


@dataclass(frozen=True)
class MaterialItem:
    """从申请叙述或补件凭证中抽取的一条事实/陈述。"""

    kind: ItemKind
    topic: Topic
    record_id: str
    span: TextSpan
    label: str
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "topic": self.topic.value,
            "record_id": self.record_id,
            "label": self.label,
            "params": self.params,
            "source": self.span.to_dict(),
        }


@dataclass
class ConditionResult:
    """单项条件的判定与依据。"""

    condition_code: str
    topic: Topic
    status: Status
    label: str
    reason: str
    sources: list[TextSpan] = field(default_factory=list)
    conflicts: list[TextSpan] = field(default_factory=list)
    required_evidence: str = ""

    def to_dict(self) -> dict:
        return {
            "condition_code": self.condition_code,
            "topic": self.topic.value,
            "status": self.status.value,
            "label": self.label,
            "reason": self.reason,
            "required_evidence": self.required_evidence,
            "sources": [item.to_dict() for item in self.sources],
            "conflicts": [item.to_dict() for item in self.conflicts],
        }


@dataclass
class RequirementResult:
    """整条要求的汇总判定。"""

    requirement_code: str
    status: Status
    label: str
    condition_results: list[ConditionResult] = field(default_factory=list)
    branch_outlines: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "requirement_code": self.requirement_code,
            "status": self.status.value,
            "label": self.label,
            "conditions": [item.to_dict() for item in self.condition_results],
            "branches": self.branch_outlines,
        }


@dataclass
class CaseAssessment:
    """一个申请对一个岗位的完整结论。"""

    case_id: str
    submission_id: str
    applicant: str
    position: str
    namespace: str
    overall: Status
    requirement_results: list[RequirementResult]
    open_doubts: list[Topic]
    disputes: list[dict]
    reply_kind: ScopeLevel
    reply_text: str
    next_actions: list[str]
    required_evidence: list[str]

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "submission_id": self.submission_id,
            "applicant": self.applicant,
            "position": self.position,
            "namespace": self.namespace,
            "overall": self.overall.value,
            "requirements": [item.to_dict() for item in self.requirement_results],
            "open_doubts": [item.value for item in self.open_doubts],
            "disputes": self.disputes,
            "reply_kind": self.reply_kind.value,
            "reply_text": self.reply_text,
            "next_actions": self.next_actions,
            "required_evidence": self.required_evidence,
        }


@dataclass
class Slot:
    """核验座位。"""

    record_id: str
    slot_id: str
    title: str
    starts_on: str
    starts_at: str
    capacity: int
    capabilities: list[Topic]
    span: TextSpan
    overdue: bool = False

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "slot_id": self.slot_id,
            "title": self.title,
            "starts_on": self.starts_on,
            "starts_at": self.starts_at,
            "capacity": self.capacity,
            "capabilities": [item.value for item in self.capabilities],
            "overdue": self.overdue,
            "source": self.span.to_dict(),
        }


@dataclass
class Appointment:
    """一个座位对一个申请个案的占用/承诺。"""

    appointment_id: str
    slot_id: str
    case_id: str
    state: AppointmentState
    created_from_receipt: str
    reason: str
    history: list[dict] = field(default_factory=list)
    replacement_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "appointment_id": self.appointment_id,
            "slot_id": self.slot_id,
            "case_id": self.case_id,
            "state": self.state.value,
            "created_from_receipt": self.created_from_receipt,
            "reason": self.reason,
            "replacement_id": self.replacement_id,
            "history": self.history,
        }


@dataclass
class LedgerEvent:
    """办件流水事件，支撑“按回执查当时说明与此后为何改约”。"""

    seq: int
    event_type: str
    case_id: str
    at: str
    note: str
    refs: list[str] = field(default_factory=list)
    receipt_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "case_id": self.case_id,
            "at": self.at,
            "note": self.note,
            "refs": self.refs,
            "receipt_id": self.receipt_id,
        }
