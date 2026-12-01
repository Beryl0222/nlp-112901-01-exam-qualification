"""咨询台命令行视图。

用法（在仓库根目录）：

    python3 desk.py materials/inbox.json desk            # 下一步动作、队列、座位归属
    python3 desk.py materials/inbox.json rules north 青棠岗位
    python3 desk.py materials/inbox.json case case-r04
    python3 desk.py materials/inbox.json receipt r08
    python3 desk.py materials/inbox.json refresh --at 2026-08-29T12:00
    python3 desk.py materials/inbox.json save --state-dir work/state
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .workbench import Workbench


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="招考咨询台工作台")
    parser.add_argument("package", type=Path, help="来件资料包路径")
    parser.add_argument("--state-dir", type=Path, default=Path("work/state"))
    parser.add_argument(
        "--resume",
        action="store_true",
        help="从状态目录恢复上次保存的座位、预约与流水",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("desk", help="查看下一步动作、所需证据、座位归属与队列")
    sub.add_parser("events", help="查看办件流水")

    rules = sub.add_parser("rules", help="查看某岗位组的有效规则集")
    rules.add_argument("namespace")
    rules.add_argument("position")

    case = sub.add_parser("case", help="查看个案卷宗、评估与预约")
    case.add_argument("case_id")

    receipt = sub.add_parser("receipt", help="按回执查当时说明与改约经过")
    receipt.add_argument("receipt_id")
    receipt.add_argument("--refresh-at", help="先按该时刻复查预约，再输出追溯结果")

    refresh = sub.add_parser("refresh", help="按最新公告与补件复查预约与队列")
    refresh.add_argument("--at", required=True, help="复查时刻，如 2026-08-29T12:00")
    refresh.add_argument("--save", action="store_true", help="复查后写入状态目录")

    save = sub.add_parser("save", help="把当前工作台状态写入状态目录")
    save.add_argument("--state-dir", dest="save_dir", type=Path)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.resume:
        bench = Workbench.resume(args.package, args.state_dir)
    else:
        bench = Workbench.open(args.package, args.state_dir)

    if args.command == "desk":
        _print(bench.desk_view())
    elif args.command == "events":
        _print(bench.events_view())
    elif args.command == "rules":
        _print(bench.rules_view(args.namespace, args.position))
    elif args.command == "case":
        _print(bench.case_view(args.case_id))
    elif args.command == "receipt":
        if args.refresh_at:
            bench.refresh_scheduling(at=args.refresh_at)
        _print(bench.receipt_view(args.receipt_id))
    elif args.command == "refresh":
        bench.refresh_scheduling(at=args.at)
        _print(bench.desk_view())
        if args.save:
            _print({"saved_to": str(bench.save_state())})
    elif args.command == "save":
        bench.state_dir = args.save_dir or bench.state_dir
        _print({"saved_to": str(bench.save_state())})
    else:  # pragma: no cover
        raise AssertionError(args.command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
