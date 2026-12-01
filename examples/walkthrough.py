#!/usr/bin/env python3
"""端到端示例：对来件包 materials/inbox.json 完整办一遍。

运行（隔离模式，资料包路径作为参数传入）：

    python3 -I examples/walkthrough.py materials/inbox.json
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workbench.workbench import Workbench  # noqa: E402


def show(title, payload) -> None:
    print(f"\n===== {title} =====")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> int:
    package = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("materials/inbox.json")
    bench = Workbench.open(package)

    print(f"受理截止：{bench.deadline_iso}")

    # 1. 北案青棠岗位的有效规则：更正只改点名事项，原文与更正出处都保留
    show("北案有效规则（毕业界限已被 r09 延至 9月15日）", bench.rules_view("north", "青棠岗位"))

    # 2. 四个申请个案的结论
    for case_id in ("case-r04", "case-r05", "case-r13", "case-r14"):
        assessment = bench.assessments[case_id]
        show(
            f"{assessment.applicant}（{assessment.namespace}）结论：{assessment.overall.value}",
            {
                "reply_kind": assessment.reply_kind.value,
                "reply_text": assessment.reply_text,
                "open_doubts": [topic.value for topic in assessment.open_doubts],
                "next_actions": assessment.next_actions,
                "required_evidence": assessment.required_evidence,
            },
        )

    # 3. 公告变化前的座位归属：甲的 S1 是回执承诺
    show("复查前座位归属", bench.desk_view()["seat_ownership"])

    # 4. 8月29日更正与补件到位后复查：S1 查不了基层/服务地疑点，保留承诺并改约 S3
    bench.refresh_scheduling(at="2026-08-29T12:00")
    show("复查后座位归属", bench.desk_view()["seat_ownership"])

    # 5. 按已发回执 r08 回看当时说明与改约缘由
    show("回执 r08 追溯", bench.receipt_view("r08"))

    # 6. 队列：截止前可办结的个案先于只能逾期的个案
    show("待核验队列与下一步", bench.desk_view()["next_actions"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
