#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""NovelKit 入口。终端直接跑，不依赖浏览器。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from novelkit.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
