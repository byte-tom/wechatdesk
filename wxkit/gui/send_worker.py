# -*- coding: utf-8 -*-
"""独立进程发送入口。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    os.environ["WXDESK_SEND_WORKER"] = "1"

    if len(sys.argv) < 2:
        print(json.dumps({"status": "失败", "message": "缺少 text"}, ensure_ascii=False))
        return 2
    text = sys.argv[1]
    peer = sys.argv[2] if len(sys.argv) > 2 else "filehelper"
    search_name = sys.argv[3] if len(sys.argv) > 3 else (
        "文件传输助手" if peer in {"filehelper", "文件传输助手", "file helper"} else peer
    )
    peer = (peer or "").strip() or "filehelper"
    search_name = (search_name or "").strip() or peer

    try:
        from wxkit.gui.desk import DeskDriver

        result = DeskDriver().type_and_send(peer, text, search_name=search_name)
        if isinstance(result, dict):
            result.setdefault("path", "wechatdesk-subprocess")
            result.setdefault("peer", peer)
            print(json.dumps(result, ensure_ascii=False, default=str))
            return 0 if result.get("status") == "成功" else 1
        print(json.dumps({"status": "失败", "message": str(result)}, ensure_ascii=False))
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "失败",
                    "message": f"自研发送异常：{exc}",
                    "path": "wechatdesk-subprocess",
                },
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
