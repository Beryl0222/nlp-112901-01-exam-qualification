"""陈述/凭证抽取与资格评估：四档结论、分支作用域、答复分流。"""

import unittest

from workbench.model import ItemKind, ScopeLevel, Status, Topic

try:
    from ._support import open_bench
except ImportError:  # discover 以顶层模块方式加载
    from _support import open_bench


class MaterialExtractionTests(unittest.TestCase):
    def setUp(self):
        self.bench = open_bench()

    def test_expectation_is_separated_from_evidenced_date(self):
        case = self.bench.case_by_id["case-r04"]
        education = case.by_topic(Topic.EDUCATION)
        expectation = next(item for item in education if item.kind == ItemKind.EXPECTATION)
        fact = next(item for item in education if item.kind == ItemKind.FACT)
        self.assertEqual(expectation.params["expected_date"], "2026-07-31")
        self.assertEqual(fact.params["graduation_date"], "2026-08-26")
        # 两类条目各自带可回看位置
        self.assertEqual(expectation.span.record_id, "r04")
        self.assertEqual(fact.span.record_id, "r10")

    def test_dispatch_relationship_is_claim_not_service_location_proof(self):
        case = self.bench.case_by_id["case-r04"]
        contract = next(
            item
            for item in case.items
            if item.params.get("relationship") == "派遣签约"
        )
        self.assertEqual(contract.kind, ItemKind.CLAIM)
        no_residency = next(
            item for item in case.facts(Topic.GRASSROOTS)
            if item.params.get("residency_recorded") is False
        )
        self.assertEqual(no_residency.span.record_id, "r10")


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        self.bench = open_bench()

    def _result(self, case_id, requirement_code, condition_code=None):
        assessment = self.bench.assessments[case_id]
        requirement = next(
            item for item in assessment.requirement_results
            if item.requirement_code == requirement_code
        )
        if condition_code is None:
            return requirement
        return next(
            item for item in requirement.condition_results
            if item.condition_code == condition_code
        )

    def test_case_jia_north_education_passes_under_corrected_boundary(self):
        cond = self._result("case-r04", "r01_req_education", "r01_edu_before")
        self.assertEqual(cond.status, Status.PASS)
        self.assertIn("2026-09-15", cond.reason)
        # 当前判定的条件出处指向更正件，原公告出处通过 provenance 完整保留
        self.assertEqual({span.record_id for span in cond.sources}, {"r09", "r10"})
        effective = self.bench.effective_sets["north::青棠岗位"]
        provenance = {
            span.record_id
            for span in effective.provenance["r01_edu_before"]
        }
        self.assertEqual(provenance, {"r01", "r09"})

    def test_case_jia_grassroots_remains_pending_with_branch_local_exclusion(self):
        requirement = self._result("case-r04", "r01_req_experience")
        grassroots_branch, volunteer_branch = requirement.branch_outlines
        self.assertTrue(grassroots_branch["engaged"])
        self.assertFalse(volunteer_branch["engaged"])
        duration = next(
            item for item in requirement.condition_results
            if item.condition_code == "r01_gr_duration"
        )
        self.assertEqual(duration.status, Status.PENDING)
        # 培训扣除的依据是附件排除项，且理由明示不影响志愿分支
        self.assertIn("不影响志愿分支", duration.reason)
        assessment = self.bench.assessments["case-r04"]
        self.assertEqual(assessment.overall, Status.PENDING)
        self.assertIn(Topic.GRASSROOTS, assessment.open_doubts)
        self.assertIn(Topic.SERVICE_LOCATION, assessment.open_doubts)
        self.assertNotIn(Topic.VOLUNTEER, assessment.open_doubts)

    def test_case_yi_volunteer_fact_confirmed_fail_and_conflict_listed(self):
        requirement = self._result("case-r05", "r01_req_experience")
        volunteer = next(
            item for item in requirement.condition_results
            if item.condition_code == "r01_vol_seasons"
        )
        self.assertEqual(volunteer.status, Status.FAIL)
        self.assertTrue(volunteer.conflicts)
        self.assertEqual(volunteer.conflicts[0].record_id, "r05")
        self.assertIn("不得折抵", volunteer.reason)
        assessment = self.bench.assessments["case-r05"]
        # 未走入基层分支，基层疑点不进她的补件清单
        self.assertEqual(assessment.open_doubts, [Topic.EDUCATION])
        self.assertEqual(assessment.reply_kind, ScopeLevel.MATERIAL_CONFLICT)
        self.assertIn("争议出处：r05#", assessment.reply_text)
        self.assertIn("已证实不合格", assessment.reply_text)
        self.assertIn("材料暂缺", assessment.reply_text)

    def test_case_bing_only_expectations_is_missing_material(self):
        assessment = self.bench.assessments["case-r14"]
        self.assertEqual(assessment.overall, Status.PENDING)
        self.assertEqual(assessment.reply_kind, ScopeLevel.MISSING_MATERIAL)
        education = self._result("case-r14", "r01_req_education", "r01_edu_before")
        self.assertEqual(education.status, Status.PENDING)
        # 原话只说“月底”，预计日期由工作台按 8 月末落位，仍不能当作已具备的日期
        case = self.bench.case_by_id["case-r14"]
        expectation = next(
            item for item in case.by_topic(Topic.EDUCATION)
            if item.kind == ItemKind.EXPECTATION
        )
        self.assertTrue(expectation.params["vague_month"])
        self.assertEqual(expectation.params["expected_date"], "2026-08-31")
        self.assertIn("预计不能视为已具备的日期", education.reason)
        self.assertIn("凭证暂缺", education.reason)

    def test_case_jia_south_uses_south_rules_and_is_independent(self):
        assessment = self.bench.assessments["case-r13"]
        self.assertEqual(assessment.namespace, "south")
        education = self._result("case-r13", "r03_req_education", "r03_edu_before")
        self.assertEqual(education.status, Status.PENDING)
        # 南案的界限是当年六月，北案 r09 更正不能跨范围适用
        self.assertIn("2026-06-30", education.label + education.reason)
        # 北案补件 r10 不自动成为南案凭证
        case = self.bench.case_by_id["case-r13"]
        self.assertEqual(case.evidence_record_ids, [])


if __name__ == "__main__":
    unittest.main()
