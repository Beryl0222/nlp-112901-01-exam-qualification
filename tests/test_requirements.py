"""条款解析：作用域、脚注折抵限制、更正点名生效与文字位置。"""

import unittest

from workbench.model import NodeKind, Status, Topic
from workbench.requirements import (
    RuleParser,
    build_effective_sets,
)

try:
    from ._support import load_inbox
except ImportError:  # discover 以顶层模块方式加载
    from _support import load_inbox


class RuleParsingTests(unittest.TestCase):
    def setUp(self):
        self.inbox = load_inbox()
        self.parser = RuleParser(self.inbox)
        self.sets = build_effective_sets(self.inbox)

    def test_notice_or_branches_are_separate(self):
        doc = self.parser.parse_notice("r01")
        experience = next(item for item in doc.requirements if item.kind == NodeKind.OR)
        self.assertEqual([branch.code for branch in experience.branches],
                         ["r01_branch_grassroots", "r01_branch_volunteer"])
        grassroots = experience.branches[0]
        self.assertEqual(grassroots.conditions[0].operator, "duration_gte")
        self.assertEqual(grassroots.conditions[0].params["months"], 12)
        # 每个条件都能回看原文位置
        self.assertEqual(grassroots.conditions[0].span.record_id, "r01")
        self.assertIn("一年基层经历", grassroots.conditions[0].span.excerpt)

    def test_annex_exclusion_is_scoped_to_grassroots_branch_only(self):
        rules, exclusions = self.parser.parse_annex("r02")
        self.assertTrue(exclusions)
        training = exclusions[0]
        self.assertEqual(training.scope_branch, "grassroots")
        # 排除项挂到基层分支，不挂到志愿分支
        effective = self.sets["north::青棠岗位"]
        experience = next(item for item in effective.requirements if item.kind == NodeKind.OR)
        gr_branch, vol_branch = experience.branches
        self.assertTrue(any(exc.code == "r02_exclude_training" for exc in gr_branch.exclusions))
        self.assertEqual(vol_branch.exclusions, [])

    def test_footnote_limits_credit_to_grassroots_only(self):
        effective = self.sets["north::青棠岗位"]
        credit = next(rule for rule in effective.annex_rules if rule.code == "r02_credit_scope")
        self.assertFalse(credit.allows)
        self.assertEqual(credit.target_branch, "volunteer")
        self.assertIn("只折抵基层经历", credit.span.excerpt)

    def test_correction_only_changes_named_items_and_keeps_dates_apart(self):
        amendment = self.parser.parse_correction("r09")
        self.assertEqual(amendment.published_on, "2026-08-29")
        self.assertEqual(amendment.applies_from, "2026-08-27")
        topics = {item["topic"] for item in amendment.named_items}
        self.assertEqual(topics, {Topic.EDUCATION.value, Topic.SERVICE_LOCATION.value})
        self.assertIsNotNone(amendment.carry_forward_span)
        self.assertEqual(amendment.carry_forward_span.excerpt, "其他条件照旧")

        effective = self.sets["north::青棠岗位"]
        education = effective.find_requirement("r01_req_education")
        boundary = education.conditions[0].params["boundary"]
        self.assertEqual(boundary, "2026-09-15")
        # 更正出处被追加到该条件的溯源
        sources = effective.provenance[education.conditions[0].code]
        self.assertEqual({span.record_id for span in sources}, {"r01", "r09"})
        # 未点名的经历分支口径沿用原文
        experience = next(item for item in effective.requirements if item.kind == NodeKind.OR)
        self.assertEqual(experience.branches[0].conditions[0].params["months"], 12)
        # 更正追加的服务地条件只进基层分支
        gr_topics = {cond.topic for cond in experience.branches[0].conditions}
        vol_topics = {cond.topic for cond in experience.branches[1].conditions}
        self.assertIn(Topic.SERVICE_LOCATION, gr_topics)
        self.assertNotIn(Topic.SERVICE_LOCATION, vol_topics)

    def test_same_named_position_in_other_namespace_is_independent(self):
        north = self.sets["north::青棠岗位"]
        south = self.sets["south::另一单位的同名岗位"]
        north_boundary = north.find_requirement("r01_req_education").conditions[0].params["boundary"]
        south_boundary = south.find_requirement("r03_req_education").conditions[0].params["boundary"]
        self.assertEqual(north_boundary, "2026-09-15")  # 受 r09 更正
        self.assertEqual(south_boundary, "2026-06-30")  # 不被跨 namespace 更正波及
        self.assertEqual(south.disputed_topics, [])
        # 附件 r02 只归属 r01，不能进入南案规则集
        self.assertTrue(north.annex_rules)
        self.assertEqual(south.annex_rules, [])

    def test_conflicting_authoritative_texts_flag_only_disputed_topic(self):
        # 构造同一范围内两份口径互斥且无更正链接的公告
        inbox = load_inbox()
        clone = dict(inbox.get("r03"))
        clone["id"] = "r99"
        clone["namespace"] = "north"
        clone["references"] = []
        # 归入北案青棠岗位，但毕业口径与 r01 互斥且无更正链接
        clone["title"] = "青棠岗位补充公告"
        clone["text"] = "青棠岗位要求当年5月前毕业且有一年服务经历。"
        inbox.add_record(clone)
        sets = build_effective_sets(inbox)
        effective = sets["north::青棠岗位"]
        self.assertIn(Topic.EDUCATION, effective.disputed_topics)
        # 经历主题不在争议内，仍可照常判定
        self.assertNotIn(Topic.GRASSROOTS, effective.disputed_topics)

    def test_disputed_topic_only_blocks_dependent_assessment(self):
        inbox = load_inbox()
        clone = dict(inbox.get("r03"))
        clone["id"] = "r98"
        clone["namespace"] = "north"
        clone["references"] = []
        clone["title"] = "青棠岗位补充公告"
        clone["text"] = "青棠岗位要求当年5月前毕业且有一年服务经历。"
        inbox.add_record(clone)
        from workbench.workbench import Workbench

        bench = Workbench(inbox)
        assessment = bench.assessments["case-r04"]
        # 教育条件因规则争议留人工；基层疑点不受影响，照常判定为待核验
        disputed = [
            item
            for req in assessment.requirement_results
            for item in req.condition_results
            if item.status == Status.DISPUTED
        ]
        self.assertTrue(disputed)
        self.assertEqual({item.topic for item in disputed}, {Topic.EDUCATION})
        self.assertIn(Topic.GRASSROOTS, assessment.open_doubts)
        self.assertTrue(assessment.disputes)


if __name__ == "__main__":
    unittest.main()
