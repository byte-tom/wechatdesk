# -*- coding: utf-8 -*-
"""启动入口。打包后也走这里，用户不用再装 Python。"""

from __future__ import annotations

import socket
import sys
import threading
import time
import webbrowser


def _port_free(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _open_browser(port: int) -> None:
    time.sleep(1.0)
    webbrowser.open(f"http://127.0.0.1:{port}/")


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--send-worker":
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        from wxkit.gui.send_worker import main as send_main

        return send_main()

    port = 8787
    if not _port_free(port):
        print(f"端口 {port} 已被占用。请先关掉已经打开的 wechatdesk，再重新启动。")
        input("按回车退出...")
        return 1

    print("wechatdesk")
    print(f"打开 http://127.0.0.1:{port}/")
    print("请保持微信 4.x 已登录")
    threading.Thread(target=_open_browser, args=(port,), daemon=True).start()

    import uvicorn
    from app.main import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
