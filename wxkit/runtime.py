# -*- coding: utf-8 -*-
"""程序目录：源码运行和打包后都能找到网页、数据和发送入口。"""

from __future__ import annotations

import sys
from pathlib import Path


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    if frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_root() -> Path:
    root = app_root()
    if (root / "web").is_dir():
        return root
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return root
