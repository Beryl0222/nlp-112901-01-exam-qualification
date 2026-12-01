#!/usr/bin/env python3
"""仓库根目录下的薄入口，便于在隔离模式（python3 -I）中运行。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from workbench.desk_cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
