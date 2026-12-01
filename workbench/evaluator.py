"""资格评估器。

评估纪律：

1. 凭证事实（FACT）才有证明力；预计性陈述（EXPECTATION）不能当作已具备的日期，
   只用来提示风险。
2. “或”分支独立判定，任一分支通过则整条通过；只有全部分支被凭证否决才判不合格，
   其余情形保持待补件。
3. “不含/除外”只在所在分支内扣减，不越过分支否定另一条资格路径。
4. 规则争议（DISPUTED）只挂在依赖争议条件的判断上，同案其他事实照常出结论。
5. 陈述与凭证互斥时，两处出处都列入 ``conflicts``，答复区分“材料暂缺”与
   “已证实不合格”。
"""

from __future__ import annotations

from dataclasses import dataclass

from .loader import Inbox
from .materials import CaseFile
from .model import (
    AnnexRule,
    Branch,
    CaseAssessment,
    Condition,
    ConditionResult,
    ItemKind,
    Requirement,
    RequirementResult,
    ScopeLevel,
    Status,
    Topic,
)
from .requirements import EffectiveSet
from .textutil import TextSpan


def _rollup(statuses: list[Status]) -> Status:
    if not statuses:
        return Status.PENDING
    if all(item == Status.PASS for item in statuses):
        return Status.PASS
    if all(item == Status.FAIL for item in statuses):
        return Status.FAIL
    if any(item == Status.DISPUTED for item in statuses) and not any(
        item == Status.PASS for item in statuses
    ):
        return Status.DISPUTED
    return Status.PENDING


@dataclass
class _ReplyTemplate:
    evidence: str
    action: str


_REPLIES: dict[Topic, _ReplyTemplate] = {
    Topic.EDUCATION: _ReplyTemplate(
        "载有毕业日期的毕业证或教育主管部门证明",
        "补交毕业凭证后复核毕业时间；仅“预计毕业/月底拿证”不能作为已具备日期",
    ),
    Topic.GRASSROOTS: _ReplyTemplate(
        "记载基层常驻服务地与服务期间的派遣/用工证明（集中培训期间按附件扣除）",
        "补交基层常驻服务凭证，再由人工核验服务地与可计时长",
    ),
 Topic.SERVICE_LOCATION: _ReplyTemplate(
        "服务地核对所需的常驻服务记录与派遣材料",
        "安排服务地人工核验（更正点名追加事项）",
    ),
    Topic.VOLUNTEER: _ReplyTemplate(
        "志愿项目按服务季单独出具的证明（基层经历只折抵基层经历，不得折抵服务季）",
        "补交服务季证明；若凭证已证实服务季不足，按不合格答复并告知出处",
    ),
}


class Evaluator:
    def __init__(
        self,
        inbox: Inbox,
        effective_sets: dict[str, EffectiveSet],
        deadline_iso: str,
    ):
        self.inbox = inbox
        self.sets = effective_sets
        self.deadline_day = deadline_iso[:10]

    def assess(self, case: CaseFile) -> CaseAssessment:
        if not case.position:
            raise ValueError(f"{case.submission_id} 无法从资料中定位岗位")
        key = f"{case.namespace}::{case.position}"
        if key not in self.sets:
            raise KeyError(f"缺少 {key} 的有效规则集")
        effective = self.sets[key]

        requirement_results: list[RequirementResult] = []
        for requirement in effective.requirements:
            requirement_results.append(self._assess_requirement(case, effective, requirement))

        overall = self._overall_status(requirement_results)
        open_doubts = self._open_doubts(case, requirement_results)
        engaged_only = self._engaged_topics(case, requirement_results)
        disputes = self._collect_disputes(effective, requirement_results)
        conflicts = [
            conflict
            for result in requirement_results
            for cond in result.condition_results
            for conflict in cond.conflicts
        ]

        reply_kind, reply_text = self._build_reply(
            overall, case, requirement_results, conflicts, engaged_only
        )
        next_actions, required_evidence = self._build_actions(open_doubts, requirement_results)

        return CaseAssessment(
            case_id=f"case-{case.submission_id}",
            submission_id=case.submission_id,
            applicant=case.applicant,
            position=case.position,
            namespace=case.namespace,
            overall=overall,
            requirement_results=requirement_results,
            open_doubts=open_doubts,
            disputes=disputes,
            reply_kind=reply_kind,
            reply_text=reply_text,
            next_actions=next_actions,
            required_evidence=required_evidence,
        )

    # ------------------------------------------------------------------
    # 要求级
    # ------------------------------------------------------------------
    def _assess_requirement(
        self, case: CaseFile, effective: EffectiveSet, requirement: Requirement
    ) -> RequirementResult:
        from .model import NodeKind

        if requirement.kind == NodeKind.AND:
            results = [
                self._assess_condition(case, effective, cond, branch=None)
                for cond in requirement.conditions
            ]
            return RequirementResult(
                requirement_code=requirement.code,
                status=_rollup([item.status for item in results]),
                label=requirement.label,
                condition_results=results,
            )

        branch_results: list[ConditionResult] = []
        branch_statuses: list[Status] = []
        outlines: list[dict] = []
        for branch in requirement.branches:
            results = [
                self._assess_condition(case, effective, cond, branch=branch)
                for cond in branch.conditions
            ]
            status = _rollup([item.status for item in results])
            branch_statuses.append(status)
            branch_results.extend(results)
            # 更正追加的服务地核对随基层分支一并暴露，避免排座时漏配核验能力
            topics = {cond.topic for cond in branch.conditions}
            if Topic.GRASSROOTS in topics:
                topics.add(Topic.SERVICE_LOCATION)
            outlines.append(
                {
                    "branch_code": branch.code,
                    "label": branch.label,
                    "status": status.value,
                    "engaged": self._branch_engaged(case, topics),
                    "topics": [topic.value for topic in topics],
                }
            )
        return RequirementResult(
            requirement_code=requirement.code,
            status=_rollup(branch_statuses),
            label=requirement.label,
            condition_results=branch_results,
            branch_outlines=outlines,
        )

    def _branch_engaged(self, case: CaseFile, topics: set[Topic]) -> bool:
        """申请人是否实际走入该分支：卷宗里有同主题的陈述或凭证（可到场时间不算）。"""
        return any(
            item.topic in topics and item.kind != ItemKind.AVAILABILITY
            for item in case.items
        )

    # ------------------------------------------------------------------
    # 条件级
    # ------------------------------------------------------------------
    def _assess_condition(
        self,
        case: CaseFile,
        effective: EffectiveSet,
        condition: Condition,
        branch: Branch | None,
    ) -> ConditionResult:
        if condition.topic in effective.disputed_topics:
            return ConditionResult(
                condition_code=condition.code,
                topic=condition.topic,
                status=Status.DISPUTED,
                label=condition.label,
                reason="两份有权文本对该条件口径不一致且无更正链接，适用规则留待人工",
                sources=[condition.span],
                required_evidence=_REPLIES[condition.topic].evidence,
            )

        if condition.operator == "date_before":
            return self._assess_date(case, condition)
        if condition.operator == "duration_gte":
            return self._assess_grassroots(case, condition, branch, effective)
        if condition.operator == "location_check":
            return self._assess_location(case, condition)
        if condition.operator == "seasons_gte":
            return self._assess_volunteer(case, condition, effective)
        return ConditionResult(
            condition_code=condition.code,
            topic=condition.topic,
            status=Status.PENDING,
            label=condition.label,
            reason="该条件类型尚未配置自动判定，转人工",
            sources=[condition.span],
        )

    def _assess_date(self, case: CaseFile, condition: Condition) -> ConditionResult:
        boundary = condition.params["boundary"]
        facts = case.facts(Topic.EDUCATION)
        expectations = [
            item for item in case.by_topic(Topic.EDUCATION) if item.kind == ItemKind.EXPECTATION
        ]
        if facts:
            fact = facts[0]
            graduation = fact.params["graduation_date"]
            ok = graduation <= boundary
            return ConditionResult(
                condition_code=condition.code,
                topic=Topic.EDUCATION,
                status=Status.PASS if ok else Status.FAIL,
                label=condition.label,
                reason=(
                    f"凭证毕业日期 {graduation}，界限 {boundary}，"
                    + ("符合" if ok else "晚于界限，已证实不合格")
                ),
                sources=[condition.span, fact.span],
            )

        reason = "未见毕业证等凭证，毕业日期尚未证实"
        if expectations:
            expected = expectations[0].params["expected_date"]
            relation = "不晚于" if expected <= boundary else "晚于"
            reason = (
                f"仅有预计性陈述（{expected}，{relation}界限 {boundary}），"
                "预计不能视为已具备的日期，凭证暂缺"
            )
        return ConditionResult(
            condition_code=condition.code,
            topic=Topic.EDUCATION,
            status=Status.PENDING,
            label=condition.label,
            reason=reason,
            sources=[condition.span] + [item.span for item in expectations],
            required_evidence=_REPLIES[Topic.EDUCATION].evidence,
        )

    def _assess_grassroots(
        self,
        case: CaseFile,
        condition: Condition,
        branch: Branch | None,
        effective: EffectiveSet,
    ) -> ConditionResult:
        facts = case.facts(Topic.GRASSROOTS)
        claims = case.claims(Topic.GRASSROOTS)
        no_residency = next((item for item in facts if item.params.get("residency_recorded") is False), None)
        training = next((item for item in facts if "training_months" in item.params), None)

        annex_span = next(
            (rule.span for rule in effective.annex_rules if rule.code.endswith("gr_residency")),
            None,
        )
        sources = [condition.span]
        if annex_span:
            sources.append(annex_span)
        sources.extend(item.span for item in facts)
        sources.extend(item.span for item in claims)

        training_note = ""
        if training and branch is not None:
            matched = next(
                (exc for exc in branch.exclusions if exc.topic == Topic.GRASSROOTS), None
            )
            if matched:
                training_note = (
                    f"；凭证证实集中培训{training.params['training_months']}个月，"
                    "依附件“集中培训期间除外”在本分支内扣除，不影响志愿分支"
                )
                sources.append(matched.span)

        if no_residency or not any(item.params.get("residency_recorded") for item in facts):
            if annex_span:
                missing_reason = (
                    "附件要求基层常驻服务方可计；现有派遣证明未记载常驻服务，"
                    "服务地与可计时长无法证实"
                )
            else:
                missing_reason = (
                    "服务经历无凭证支持：现有材料未记载常驻服务，"
                    "服务地与可计时长无法证实"
                )
            return ConditionResult(
                condition_code=condition.code,
                topic=Topic.GRASSROOTS,
                status=Status.PENDING,
                label=condition.label,
                reason=missing_reason + training_note,
                sources=sources,
                required_evidence=_REPLIES[Topic.GRASSROOTS].evidence,
            )

        return ConditionResult(
            condition_code=condition.code,
            topic=Topic.GRASSROOTS,
            status=Status.PENDING,
            label=condition.label,
            reason="常驻服务凭证已在卷，时长核算规则待人工确认" + training_note,
            sources=sources,
            required_evidence=_REPLIES[Topic.GRASSROOTS].evidence,
        )

    def _assess_location(self, case: CaseFile, condition: Condition) -> ConditionResult:
        facts = case.facts(Topic.GRASSROOTS)
        has_residency = any(item.params.get("residency_recorded") for item in facts)
        if has_residency:
            return ConditionResult(
                condition_code=condition.code,
                topic=Topic.SERVICE_LOCATION,
                status=Status.PENDING,
                label=condition.label,
                reason="已有常驻服务记录，待人工现场核对服务地",
                sources=[condition.span],
                required_evidence=_REPLIES[Topic.SERVICE_LOCATION].evidence,
            )
        return ConditionResult(
            condition_code=condition.code,
            topic=Topic.SERVICE_LOCATION,
            status=Status.PENDING,
            label=condition.label,
            reason="更正追加的服务地核对尚无承载凭证，需先取得常驻服务证明",
            sources=[condition.span] + [item.span for item in facts],
            required_evidence=_REPLIES[Topic.SERVICE_LOCATION].evidence,
        )

    def _assess_volunteer(
        self, case: CaseFile, condition: Condition, effective: EffectiveSet
    ) -> ConditionResult:
        required_seasons = condition.params["seasons"]
        facts = case.facts(Topic.VOLUNTEER)
        claims = [
            item
            for item in case.claims(Topic.VOLUNTEER)
            if not item.params.get("proof_outstanding")
        ]
        credit_rule = next(
            (rule for rule in effective.annex_rules if rule.code.endswith("credit_scope")),
            None,
        )
        sources = [condition.span]
        if credit_rule:
            sources.append(credit_rule.span)

        if facts:
            fact = facts[0]
            confirmed = fact.params["confirmed_seasons"]
            next_month = fact.params["next_season_month"]
            next_start = f"2026-{next_month:02d}-01"
            cannot_finish = next_start > self.deadline_day
            if confirmed >= required_seasons:
                status, reason = Status.PASS, f"凭证确认服务季 {confirmed}，满足 {required_seasons}"
            elif cannot_finish:
                status = Status.FAIL
                reason = (
                    f"凭证仅确认 {confirmed} 个服务季（要求 {required_seasons}），"
                    f"下一服务季 {next_start} 才开始，晚于截止日 {self.deadline_day}，"
                    "截止前无法补足，已证实不合格；基层经历依脚注不得折抵本分支"
                )
            else:
                status = Status.PENDING
                reason = f"已确认 {confirmed} 个服务季，剩余服务季证明暂缺"
            result = ConditionResult(
                condition_code=condition.code,
                topic=Topic.VOLUNTEER,
                status=status,
                label=condition.label,
                reason=reason,
                sources=sources + [fact.span],
                conflicts=[item.span for item in claims],
                required_evidence=_REPLIES[Topic.VOLUNTEER].evidence,
            )
            return result

        pending_notes = [item for item in case.by_topic(Topic.VOLUNTEER)]
        return ConditionResult(
            condition_code=condition.code,
            topic=Topic.VOLUNTEER,
            status=Status.PENDING,
            label=condition.label,
            reason=(
                "志愿项目须按服务季单独证明，现有仅为申请人陈述、凭证暂缺；"
                "基层经历材料不得折抵本分支"
            ),
            sources=sources + [item.span for item in pending_notes],
            required_evidence=_REPLIES[Topic.VOLUNTEER].evidence,
        )

    # ------------------------------------------------------------------
    # 汇总与答复
    # ------------------------------------------------------------------
    def _overall_status(self, results: list[RequirementResult]) -> Status:
        # OR 要求只把申请人实际走入的分支计入整体结论；未走入的分支保持“开放”，
        # 但不否掉申请人选择的路径。
        statuses: list[Status] = []
        for result in results:
            if result.branch_outlines:
                engaged = [
                    Status(item["status"])
                    for item in result.branch_outlines
                    if item["engaged"]
                ]
                statuses.append(_rollup(engaged) if engaged else Status.PENDING)
            else:
                statuses.append(result.status)
        return _rollup(statuses)

    def _engaged_topics(
        self, case: CaseFile, results: list[RequirementResult]
    ) -> set[Topic]:
        engaged: set[Topic] = set()
        for result in results:
            if result.branch_outlines:
                for outline in result.branch_outlines:
                    if outline["engaged"]:
                        engaged.update(Topic(value) for value in outline["topics"])
            else:
                engaged.update(cond.topic for cond in result.condition_results)
        return engaged

    def _open_doubts(
        self, case: CaseFile, results: list[RequirementResult]
    ) -> list[Topic]:
        doubts: list[Topic] = []
        for result in results:
            if result.branch_outlines:
                engaged_topics = set()
                for outline in result.branch_outlines:
                    if outline["engaged"] and outline["status"] in (
                        Status.PENDING.value,
                        Status.DISPUTED.value,
                    ):
                        engaged_topics.update(outline["topics"])
                for cond in result.condition_results:
                    if (
                        cond.topic in engaged_topics
                        and cond.status in (Status.PENDING, Status.DISPUTED)
                        and cond.topic not in doubts
                    ):
                        doubts.append(cond.topic)
                # 服务地核对是基层分支的联动核验项，分支仍有基层疑点时一并暴露
                if Topic.SERVICE_LOCATION in engaged_topics and Topic.SERVICE_LOCATION not in doubts:
                    doubts.append(Topic.SERVICE_LOCATION)
                continue
            for cond in result.condition_results:
                if cond.status in (Status.PENDING, Status.DISPUTED) and cond.topic not in doubts:
                    doubts.append(cond.topic)
        return doubts

    def _collect_disputes(
        self, effective: EffectiveSet, results: list[RequirementResult]
    ) -> list[dict]:
        disputes: list[dict] = []
        for result in results:
            for cond in result.condition_results:
                if cond.status != Status.DISPUTED:
                    continue
                disputes.append(
                    {
                        "topic": cond.topic.value,
                        "condition_code": cond.condition_code,
                        "reason": cond.reason,
                        "sources": [item.to_dict() for item in cond.sources],
                    }
                )
        for topic in effective.disputed_topics:
            if not any(item["topic"] == topic.value for item in disputes):
                disputes.append({"topic": topic.value, "reason": "规则文本交叉冲突", "sources": []})
        return disputes

    def _build_reply(
        self,
        overall: Status,
        case: CaseFile,
        results: list[RequirementResult],
        conflicts: list[TextSpan],
        engaged_topics: set[Topic],
    ) -> tuple[ScopeLevel, str]:
        if overall == Status.PASS:
            return (
                ScopeLevel.PASS_OK,
                "各项条件均有凭证支持，无待核验疑点，可办结并释放核验座位",
            )
        if overall == Status.DISPUTED:
            disputed = [
                cond
                for result in results
                for cond in result.condition_results
                if cond.status == Status.DISPUTED
            ]
            names = "、".join(sorted({cond.label for cond in disputed}))
            return (
                ScopeLevel.RULE_DISPUTE,
                f"仅 {names} 因有权文本冲突留待人工决定适用规则；其余事实性结论不受影响",
            )

        def in_scope(cond: ConditionResult) -> bool:
            return cond.topic in engaged_topics

        fail_bits = [
            cond
            for result in results
            for cond in result.condition_results
            if cond.status == Status.FAIL and in_scope(cond)
        ]
        pending_bits = [
            cond
            for result in results
            for cond in result.condition_results
            if cond.status == Status.PENDING and in_scope(cond)
        ]
        parts: list[str] = []
        if conflicts:
            locs = "；".join(f"{item.record_id}#{item.start}-{item.end}" for item in conflicts)
            parts.append(f"申请人陈述与凭证互斥，争议出处：{locs}")
        if fail_bits:
            parts.append("已证实不合格项：" + "；".join(item.reason for item in fail_bits))
        if pending_bits:
            parts.append("材料暂缺项：" + "；".join(item.reason for item in pending_bits))
        if fail_bits and not conflicts:
            kind = ScopeLevel.CONFIRMED_FAIL
        elif conflicts:
            kind = ScopeLevel.MATERIAL_CONFLICT
        else:
            kind = ScopeLevel.MISSING_MATERIAL
        return kind, "。".join(parts)

    def _build_actions(
        self, open_doubts: list[Topic], results: list[RequirementResult]
    ) -> tuple[list[str], list[str]]:
        actions: list[str] = []
        evidence: list[str] = []
        for topic in open_doubts:
            template = _REPLIES.get(topic)
            if template is None:
                continue
            if template.action not in actions:
                actions.append(template.action)
            if template.evidence not in evidence:
                evidence.append(template.evidence)
        return actions, evidence
