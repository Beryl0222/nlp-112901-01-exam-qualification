"""测试共用夹具：把仓库资料包装成工作台。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workbench.loader import Inbox  # noqa: E402
from workbench.workbench import Workbench  # noqa: E402

PACKAGE = ROOT / "materials" / "inbox.json"


def load_inbox() -> Inbox:
    return Inbox.load(PACKAGE)


def open_bench() -> Workbench:
    return Workbench.open(PACKAGE)
