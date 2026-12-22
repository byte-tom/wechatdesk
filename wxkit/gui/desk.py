# -*- coding: utf-8 -*-
"""DeskDriver：微信 4.x 发送（对照 wechatauto.guia 思路自研实现）。

要点（与 wechatauto 一致）：
- 以 MMUIRenderSubWindow 为坐标原点（不是主窗边框）
- 键盘用 keybd_event（部分环境下 SendInput 键盘会被丢）
- 文字走剪贴板 + Ctrl+V
- 点输入框「上沿文本区」，避开语音/工具栏
- 发送前用像素确认框里有字；API 层再读库确认
"""

from __future__ import annotations

import ctypes
import random
import time
from ctypes import wintypes
from typing import List, Optional, Tuple

# DPI：与 wechatauto 一样，一上来就固定物理像素坐标系
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

_user32 = ctypes.WinDLL("user32", use_last_error=True)

_SW_RESTORE = 9
_SW_SHOW = 5
_SW_SHOWMAXIMIZED = 3
_SW_MINIMIZE = 6
_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL = 0x11
_VK_RETURN = 0x0D
_VK_ESCAPE = 0x1B
_VK_DELETE = 0x2E
_VK_A = 0x41
_VK_V = 0x56
_VK_F = 0x46
_VK_HOME = 0x24
_MOUSEEVENTF_WHEEL = 0x0800

# 布局比例（相对渲染子窗口），来自 wechatauto 本机校准值
_SIDEBAR_RATIO = 0.22
_SEARCH_RATIO = (0.18, 0.041, 0.86, 0.079)  # 相对侧栏宽 / 窗高
_SEND_RATIO = (0.78, 0.92, 0.995, 0.99)
# 输入文本带在工具栏上方，约窗口高度 78%~90%（点太高会点到气泡，深色像素误判）
_INPUT_FALLBACK = (0.30, 0.78, 0.96, 0.90)


def _jitter(a: float = 0.12, b: float = 0.3) -> None:
    time.sleep(random.uniform(a, b))


def _keybd(vk: int, down: bool) -> None:
    """优先 keybd_event：wechatauto 注明 SendInput 键盘在部分会话会被丢。"""
    flags = 0 if down else _KEYEVENTF_KEYUP
    ctypes.windll.user32.keybd_event(vk & 0xFFFF, 0, flags, 0)


def _tap(vk: int) -> None:
    _keybd(vk, True)
    time.sleep(0.03)
    _keybd(vk, False)


def _ctrl(vk: int) -> None:
    _keybd(_VK_CONTROL, True)
    time.sleep(0.02)
    _tap(vk)
    time.sleep(0.02)
    _keybd(_VK_CONTROL, False)


def _ime_off() -> None:
    """关闭中文输入法开着的状态，避免 Ctrl+V/按键被候选窗吃掉。"""
    try:
        imm = ctypes.windll.imm32
        hwnd = _user32.GetForegroundWindow()
        himc = imm.ImmGetContext(hwnd)
        if himc:
            imm.ImmSetOpenStatus(himc, False)
            imm.ImmReleaseContext(hwnd, himc)
    except Exception:
        pass
    time.sleep(0.05)


_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x20


def _win_chain(x: int, y: int) -> List[int]:
    """对照 wechatauto：从点坐标向上找窗口链。"""
    try:
        cur = _user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    except Exception:
        return []
    out: List[int] = []
    for _ in range(6):
        if not cur:
            break
        out.append(int(cur))
        cur = _user32.GetParent(cur)
    return out


def _clear_transparent(x: int, y: int) -> List[Tuple[int, int]]:
    """摘掉点上窗口链的 WS_EX_TRANSPARENT，否则 mouse_event 点不进渲染层。"""
    saved: List[Tuple[int, int]] = []
    for h in _win_chain(x, y):
        try:
            ex = ctypes.c_long(_user32.GetWindowLongW(h, _GWL_EXSTYLE)).value & 0xFFFFFFFF
        except Exception:
            continue
        if ex & _WS_EX_TRANSPARENT:
            try:
                _user32.SetWindowLongW(h, _GWL_EXSTYLE, ex & ~_WS_EX_TRANSPARENT)
                saved.append((h, ex))
            except Exception:
                pass
    if saved:
        time.sleep(0.05)
    return saved


def _restore_transparent(saved: List[Tuple[int, int]]) -> None:
    for h, ex in saved:
        try:
            _user32.SetWindowLongW(h, _GWL_EXSTYLE, ex)
        except Exception:
            pass
    if saved:
        time.sleep(0.05)


def _click(x: int, y: int) -> None:
    """对照 wechatauto._click_at：去透明 → mouse_event。"""
    x, y = int(x), int(y)
    _user32.SetCursorPos(x, y)
    time.sleep(0.12)
    saved = _clear_transparent(x, y)
    try:
        _user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.05)
        _user32.mouse_event(0x0004, 0, 0, 0, 0)
    finally:
        _restore_transparent(saved)
    time.sleep(0.2)


def _wheel_at(x: int, y: int, delta: int = 400) -> None:
    """在指定点滚轮（正数向上，负数向下）。"""
    x, y = int(x), int(y)
    _user32.SetCursorPos(x, y)
    time.sleep(0.05)
    saved = _clear_transparent(x, y)
    try:
        _user32.mouse_event(_MOUSEEVENTF_WHEEL, 0, 0, int(delta), 0)
    finally:
        _restore_transparent(saved)
    time.sleep(0.2)


def _enum_main_hwnds() -> List[Tuple[int, str, bool]]:
    import psutil

    pids = {
        p.pid
        for p in psutil.process_iter(["name", "pid"])
        if (p.info["name"] or "").lower() in ("weixin.exe", "wechat.exe")
    }
    out: List[Tuple[int, str, bool]] = []
    if not pids:
        return out

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        title = ctypes.create_unicode_buffer(256)
        cls = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, title, 256)
        _user32.GetClassNameW(hwnd, cls, 256)
        if "QWindowIcon" not in cls.value:
            return True
        if title.value not in ("微信", "Weixin", "WeChat"):
            return True
        vis = bool(_user32.IsWindowVisible(hwnd))
        out.append((int(hwnd), title.value, vis))
        return True

    _user32.EnumWindows(_cb, 0)
    return out


def _window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def _find_render(main_hwnd: int) -> Optional[int]:
    found: List[Tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        cls = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, cls, 256)
        if cls.value.startswith("MMUIRenderSubWindow"):
            l, t, r, b = _window_rect(hwnd)
            area = max(0, r - l) * max(0, b - t)
            found.append((area, int(hwnd)))
        return True

    _user32.EnumChildWindows(main_hwnd, _cb, 0)
    if not found:
        return None
    found.sort(reverse=True)
    return found[0][1]


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value or 0)


def _bring_to_front(hwnd: int, keep_topmost: bool = True) -> bool:
    """对照 wechatauto.bring_to_front：AttachThreadInput + TOPMOST。"""
    if not hwnd or not _user32.IsWindow(hwnd):
        return False
    SPI_GETFOREGROUNDLOCKTIMEOUT = 0x2000
    SPI_SETFOREGROUNDLOCKTIMEOUT = 0x2001
    SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW = 0x2, 0x1, 0x40
    prev_lock = ctypes.c_uint32(0)
    got_lock = _user32.SystemParametersInfoW(
        SPI_GETFOREGROUNDLOCKTIMEOUT, 0, ctypes.byref(prev_lock), 0
    )
    _user32.SystemParametersInfoW(
        SPI_SETFOREGROUNDLOCKTIMEOUT, 0, ctypes.c_void_p(0), 0
    )
    try:
        if _user32.IsZoomed(hwnd):
            _user32.ShowWindow(hwnd, _SW_SHOWMAXIMIZED)
        else:
            _user32.ShowWindow(hwnd, _SW_RESTORE)
        _user32.ShowWindow(hwnd, _SW_SHOW)
        for _ in range(5):
            fg = _user32.GetForegroundWindow()
            if fg == hwnd:
                break
            tid_fg = _user32.GetWindowThreadProcessId(fg, None) if fg else 0
            tid_t = _user32.GetWindowThreadProcessId(hwnd, None)
            if tid_fg:
                _user32.AttachThreadInput(tid_fg, tid_t, True)
            _user32.SetWindowPos(
                hwnd,
                ctypes.c_void_p(-1),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
            )
            _user32.SetForegroundWindow(hwnd)
            _user32.SetActiveWindow(hwnd)
            _user32.BringWindowToTop(hwnd)
            if tid_fg:
                _user32.AttachThreadInput(tid_fg, tid_t, False)
            time.sleep(0.35)
        if keep_topmost:
            _user32.SetWindowPos(
                hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE
            )
        else:
            _user32.SetWindowPos(
                hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE
            )
    finally:
        if got_lock:
            _user32.SystemParametersInfoW(
                SPI_SETFOREGROUNDLOCKTIMEOUT,
                0,
                ctypes.c_void_p(prev_lock.value),
                0,
            )
    time.sleep(0.35)
    return _user32.GetForegroundWindow() == hwnd


def _restore(hwnd: int) -> None:
    _bring_to_front(hwnd, keep_topmost=True)


def _minimize_overlaps(main_hwnd: int) -> List[int]:
    """最小化所有与微信重叠的非微信顶层窗。"""
    ml, mt, mr, mb = _window_rect(main_hwnd)
    wx_pid = _pid_of(main_hwnd)
    skip_classes = {
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "MSCTFIME UI",
        "IME",
    }
    targets: List[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        if hwnd == main_hwnd or not _user32.IsWindowVisible(hwnd):
            return True
        if _user32.IsIconic(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, cls, 256)
        cname = cls.value or ""
        if cname in skip_classes or cname.startswith("Windows.UI.Core"):
            return True
        if _pid_of(hwnd) == wx_pid:
            return True
        l, t, r, b = _window_rect(hwnd)
        if not (r > ml and l < mr and b > mt and t < mb):
            return True
        title = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, title, 256)
        # Chrome/Electron 类即使标题空也可能挡路；其它窗要求有标题
        if cname == "Chrome_WidgetWin_1" or (title.value or "").strip():
            targets.append(int(hwnd))
        return True

    _user32.EnumWindows(_cb, 0)
    minimized: List[int] = []
    for h in targets:
        _user32.ShowWindow(h, _SW_MINIMIZE)
        minimized.append(h)
    if minimized:
        time.sleep(0.8)
        _bring_to_front(main_hwnd, keep_topmost=True)
    return minimized


def _set_clipboard(text: str) -> bool:
    try:
        import pyperclip

        pyperclip.copy(text)
        time.sleep(0.2)
        return True
    except Exception:
        try:
            import win32clipboard
            import win32con

            win32clipboard.OpenClipboard()
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            win32clipboard.CloseClipboard()
            time.sleep(0.2)
            return True
        except Exception:
            return False


def _grab(box: Tuple[int, int, int, int]):
    from PIL import ImageGrab

    return ImageGrab.grab(bbox=box)


def _has_dark_pixels(screen_box: Tuple[int, int, int, int]) -> bool:
    """输入框是否有文字（深色像素），对照 wechatauto._input_box_has_text。"""
    try:
        img = _grab(screen_box)
        px = img.load()
        w, h = img.size
        dark = 0
        for y in range(0, h, 2):
            for x in range(0, w, 2):
                if sum(px[x, y][:3]) < 450:
                    dark += 1
                    if dark > 20:
                        return True
        return False
    except Exception:
        return False


def _ocr_lines(image) -> List[Tuple[str, int, int, int, int]]:
    """WinOCR：返回 (text, x, y, w, h)。对照 wechatauto.ScreenOCR。"""
    import asyncio
    import os
    import tempfile

    try:
        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.graphics.imaging import BitmapDecoder
        from winsdk.windows.storage import StorageFile
    except ImportError:
        return []

    async def _run():
        fd, tmp = tempfile.mkstemp(suffix=".png", prefix="wechatdesk_ocr_")
        os.close(fd)
        try:
            image.save(tmp)
            f = await StorageFile.get_file_from_path_async(tmp)
            s = await f.open_async(0)
            try:
                dec = await BitmapDecoder.create_async(s)
                bmp = await dec.get_software_bitmap_async()
                eng = OcrEngine.try_create_from_user_profile_languages()
                if eng is None:
                    return []
                res = await eng.recognize_async(bmp)
                out = []
                for line in res.lines:
                    text = (line.text or "").replace(" ", "")
                    if not text or not line.words:
                        continue
                    # 整行包围盒（对照会话行点击；只用首词会偏到单字）
                    xs, ys, xe, ye = [], [], [], []
                    for w in line.words:
                        br = w.bounding_rect
                        xs.append(br.x)
                        ys.append(br.y)
                        xe.append(br.x + br.width)
                        ye.append(br.y + br.height)
                    x0, y0 = int(min(xs)), int(min(ys))
                    out.append((text, x0, y0, int(max(xe) - x0), int(max(ye) - y0)))
                return out
            finally:
                s.close()
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _sync_run():
        # 独立线程新建事件循环，避免与 uvicorn 已有 loop 冲突
        return asyncio.run(asyncio.wait_for(_run(), timeout=8))

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return _sync_run()
        # 已在异步上下文：丢到线程里跑
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(_sync_run).result(timeout=12)
    except Exception:
        return []


def _match_filehelper(name: str) -> bool:
    t = (name or "").strip().replace(" ", "")
    if not t:
        return False
    if t == "文件传输助手" or "文件传输助手" in t:
        return True
    # OCR 常截断/形近字：文俐专输助手、文亻牛传输助手、文件传输助…
    if "传输助" in t or "传辅助" in t or "专输助" in t:
        return True
    if "文件传输" in t and ("助" in t or "手" in t):
        return True
    if t in ("件传输助手", "文件传输助", "传输助手", "文件传榆助手"):
        return True
    # 同时含「传」「输」「助」三项（抗单字识别错）
    if ("传" in t and "输" in t and "助" in t) or ("传" in t and "辅" in t and "助" in t):
        if len(t) <= 16:  # 避免长聊天记录误命中
            return True
    return False


def _match_chat_title(name: str, keyword: str) -> bool:
    """当前会话标题是否匹配目标（文件助手走宽松 OCR；其它要求包含关系）。"""
    cur = (name or "").strip().replace(" ", "")
    kw = (keyword or "").strip().replace(" ", "")
    if not cur or not kw:
        return False
    if kw in ("文件传输助手", "filehelper") or _match_filehelper(kw):
        return _match_filehelper(cur)
    # UIA Name 可能带「长按鼠标…」提示
    head = cur.split("长按")[0].strip()
    if head == kw or kw in head or head in kw:
        return True
    if kw in cur:
        return True
    return False


class DeskDriver:
    def __init__(self):
        self._last_diag: dict = {}

    def _send_via_subprocess(
        self, text: str, peer: str, search_name: str
    ) -> Optional[dict]:
        """独立子进程跑自研 GUI（对照 wechatauto 的进程隔离，不引入其包）。"""
        import json
        import os
        import subprocess
        import sys
        from pathlib import Path

        if os.environ.get("WXDESK_SEND_WORKER") == "1":
            return None  # 已在 worker 内，禁止递归
        from wxkit.runtime import app_root, frozen

        env = os.environ.copy()
        env["WXDESK_SEND_WORKER"] = "1"
        if frozen():
            cmd = [sys.executable, "--send-worker", text, peer, search_name]
        else:
            worker = Path(__file__).resolve().parent / "send_worker.py"
            if not worker.is_file():
                return None
            cmd = [sys.executable, str(worker), text, peer, search_name]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                cwd=str(app_root()),
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {"status": "失败", "message": "发送子进程超时", "path": "wechatdesk-subprocess"}
        except Exception as exc:
            return {"status": "失败", "message": f"拉起发送子进程失败：{exc}", "path": "wechatdesk-subprocess"}

        line = (proc.stdout or "").strip().splitlines()
        raw = line[-1] if line else ""
        if not raw:
            err = (proc.stderr or "").strip()[-300:]
            return {
                "status": "失败",
                "message": f"发送子进程无输出（code={proc.returncode}）{('：' + err) if err else ''}",
                "path": "wechatdesk-subprocess",
            }
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {
                "status": "失败",
                "message": f"发送子进程输出无法解析：{raw[:200]}",
                "path": "wechatdesk-subprocess",
            }
        if not isinstance(data, dict):
            return {"status": "失败", "message": "发送子进程返回异常", "path": "wechatdesk-subprocess"}
        data.setdefault("path", "wechatdesk-subprocess")
        data.setdefault("peer", peer)
        return data

    def type_and_send(self, peer: str, text: str, search_name: Optional[str] = None) -> dict:
        peer = (peer or "").strip()
        text = text or ""
        if not peer or not text:
            return {"status": "失败", "message": "peer/text 为空"}
        keyword = (search_name or "").strip() or peer
        if peer == "filehelper" and not search_name:
            keyword = "文件传输助手"

        import os

        # 宿主进程里键鼠容易被吞，改到子进程发送
        if os.environ.get("WXDESK_SEND_WORKER") != "1":
            via = self._send_via_subprocess(text, peer, keyword)
            if via is not None:
                return via

        return self._type_and_send_gui(text, peer=peer, search_name=keyword)

    def _type_and_send_gui(
        self, text: str, *, peer: str = "filehelper", search_name: str = "文件传输助手"
    ) -> dict:
        """对照 wechatauto.send_msg：

        1) ensure_visible
        2) open_chat（搜索框填名 → 精确点结果；禁止回车选人）
        3) UIA send_text（粘贴 + SendKeys Enter）
        4) 降级：guia input_text + click_send（keybd_event 回车）
        """
        keyword = (search_name or "").strip() or "文件传输助手"
        peer = (peer or "").strip() or "filehelper"

        try:
            from wxkit.gui.a11y import wake_mmui

            self._last_diag = wake_mmui()
        except Exception as exc:
            self._last_diag = {"wake_error": str(exc)}

        mains = _enum_main_hwnds()
        if not mains:
            return {"status": "失败", "message": "未找到微信主窗口", "a11y": self._last_diag}
        mains.sort(key=lambda x: (0 if x[2] else 1))
        main = mains[0][0]
        minimized = _minimize_overlaps(main)
        _bring_to_front(main, keep_topmost=True)

        opened = None
        scx = scy = 0
        for _ in range(2):
            render = _find_render(main) or main
            ox, oy, rx, ry = _window_rect(render)
            rw, rh = max(1, rx - ox), max(1, ry - oy)
            sidebar = int(rw * _SIDEBAR_RATIO)
            opened = self._open_chat(main, ox, oy, rw, rh, sidebar, keyword)
            if opened:
                scx, scy = opened
                break
            _bring_to_front(main, keep_topmost=True)
            time.sleep(0.4)
        if not opened:
            return {
                "status": "失败",
                "message": f"未能打开「{keyword}」（已禁止回车选人）",
                "a11y": self._last_diag,
            }
        time.sleep(0.8)
        # 开聊后再热激活一次，等 chat_input 出现
        try:
            from wxkit.gui.a11y import wake_mmui

            wake_mmui()
        except Exception:
            pass
        for _ in range(8):
            if self._chat_input(main) is not None:
                break
            time.sleep(0.35)

        # —— 路径 A：UIA send_text（粘贴 + Enter）
        for _ in range(3):
            if self._uia_send_text(main, text):
                return {
                    "status": "成功",
                    "message": f"已发送到 {keyword}",
                    "data": {"peer": peer, "text": text[:200], "search_name": keyword},
                    "a11y": self._last_diag,
                    "path": "uia-sendkeys",
                    "points": {"search": [scx, scy]},
                    "minimized": len(minimized),
                }
            time.sleep(0.45)

        # —— 路径 B：guia input_text + click_send（回车）
        render = _find_render(main) or main
        ox, oy, rx, ry = _window_rect(render)
        rw, rh = max(1, rx - ox), max(1, ry - oy)
        sidebar = int(rw * _SIDEBAR_RATIO)

        box = None
        for _ in range(6):
            box = self._get_input_box_screen(main, ox, oy, rw, rh, sidebar)
            if box:
                break
            time.sleep(0.5)
        if not box:
            return {
                "status": "失败",
                "message": "未检测到输入框",
                "a11y": self._last_diag,
                "path": "guia-style",
            }
        if not self._guia_input_text(box, text):
            return {
                "status": "失败",
                "message": "输入框未能写入文字（粘贴未生效）",
                "a11y": self._last_diag,
                "path": "guia-style",
                "box": list(box),
            }

        # 对照：先点「发送」按钮（有字才亮），再不行才回车一次
        send_pt = self._click_send_label(ox, oy, rw, rh, rx, ry)
        how = "send-btn" if send_pt else "enter"
        cleared = False
        for i in range(3):
            time.sleep(0.9 if i == 0 else 0.45)
            if not self._input_box_has_text(box):
                cleared = True
                break
        if not cleared:
            _tap(_VK_RETURN)
            how = "enter"
            for i in range(3):
                time.sleep(0.9 if i == 0 else 0.45)
                if not self._input_box_has_text(box):
                    cleared = True
                    break

        return {
            "status": "成功" if cleared else "失败",
            "message": (
                f"已发送到 {keyword}"
                if cleared
                else "已尝试发送但输入框未清空，为避免重复发送不再重试"
            ),
            "data": {"peer": peer, "text": text[:200]},
            "a11y": self._last_diag,
            "path": f"guia-{how}",
            "cleared": cleared,
            "box": list(box),
            "points": {"search": [scx, scy], "send": list(send_pt) if send_pt else None},
            "minimized": len(minimized),
        }

    def _click_send_label(
        self, ox: int, oy: int, rw: int, rh: int, rx: int, ry: int
    ) -> Optional[Tuple[int, int]]:
        """OCR 右下角「发送」并点击；找不到则点校准比例中心。"""
        from PIL import Image

        region = (ox + int(rw * 0.55), oy + int(rh * 0.70), rx, ry)
        try:
            img = _grab(region)
            img2 = img.resize((img.size[0] * 2, img.size[1] * 2), Image.LANCZOS)
            for text, x, y, w, h in _ocr_lines(img2):
                t = (text or "").replace(" ", "")
                if "发送" not in t:
                    continue
                cx = region[0] + (x + w // 2) // 2
                cy = region[1] + (y + h // 2) // 2
                _click(cx, cy)
                return (cx, cy)
        except Exception:
            pass
        sx = ox + int(((_SEND_RATIO[0] + _SEND_RATIO[2]) / 2) * rw)
        sy = oy + int(((_SEND_RATIO[1] + _SEND_RATIO[3]) / 2) * rh)
        _click(sx, sy)
        return (sx, sy)

    def _wait_uia_ready(self, main_hwnd: int, timeout: float = 2.5) -> bool:
        """gate 写入后轮询，直到出现 chat_input_field。"""
        import uiautomation as auto

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                win = auto.ControlFromHandle(main_hwnd)
                if win is not None:
                    edit = win.EditControl(
                        AutomationId="chat_input_field", searchDepth=25
                    )
                    if edit.Exists(0.15, 0.05):
                        return True
            except Exception:
                pass
            time.sleep(0.2)
        return False

    def _chat_input(self, main_hwnd: int):
        """对照 wechatauto._chat_input：只认 chat_input_field。"""
        import uiautomation as auto

        try:
            win = auto.ControlFromHandle(main_hwnd)
            if win is None:
                return None
            edit = win.EditControl(AutomationId="chat_input_field", searchDepth=25)
            if edit.Exists(1.0, 0.2):
                return edit
        except Exception:
            return None
        return None

    def _read_edit_value(self, ctrl) -> Optional[str]:
        """对照 wechatauto：读不到返回 None（不是空串）。"""
        try:
            vp = ctrl.GetValuePattern()
            if vp is not None:
                return vp.Value
        except Exception:
            pass
        try:
            ap = ctrl.GetLegacyIAccessiblePattern()
            if ap is not None:
                return ap.Value
        except Exception:
            pass
        return None

    def _paste_landed(self, ctrl, text: str) -> bool:
        """对照 wechatauto._paste_landed：读不到→达标；有值则相似度≥0.6。"""
        import difflib

        got = self._read_edit_value(ctrl)
        if got is None:
            return True
        want = "".join((text or "").split())
        have = "".join((got or "").split())
        if not want:
            return True
        score = difflib.SequenceMatcher(None, want, have, autojunk=False).ratio()
        return score >= 0.6

    def _uia_send_text(self, main_hwnd: int, text: str) -> bool:
        """对照 wechatauto.uia_driver.send_text：写入 → 回读 → Enter。"""
        edit = self._chat_input(main_hwnd)
        if edit is None:
            return False
        try:
            r = edit.BoundingRectangle
            if r and r.width() > 0 and r.height() > 0:
                band = max(8, min(48, r.height() // 4))
                cx = r.left + r.width() // 2 + random.randint(-8, 8)
                cy = r.top + band // 2 + random.randint(-2, 2)
                _click(cx, cy)
        except Exception:
            try:
                edit.Click(waitTime=0.1)
            except Exception:
                pass
        time.sleep(0.15)
        _ime_off()

        wrote = False
        try:
            vp = edit.GetValuePattern()
            if vp is not None and not getattr(vp, "IsReadOnly", False):
                vp.SetValue(text)
                time.sleep(0.2)
                wrote = True
        except Exception:
            wrote = False
        if not wrote:
            try:
                edit.SendKeys("{Ctrl}a{Delete}", waitTime=0.05)
            except Exception:
                pass
            if not _set_clipboard(text):
                return False
            try:
                edit.SendKeys("{Ctrl}v", waitTime=0.05)
            except Exception:
                return False
            time.sleep(0.25)

        if not self._paste_landed(edit, text):
            try:
                edit.SendKeys("{Ctrl}a{Delete}", waitTime=0.05)
            except Exception:
                pass
            return False
        try:
            edit.SendKeys("{Enter}", waitTime=0.05)
        except Exception:
            return False
        time.sleep(0.35)
        return True

    def _uia_input_box_screen(self, main_hwnd: int) -> Optional[Tuple[int, int, int, int]]:
        """对照 wechatauto._uia_input_box：返回屏幕绝对坐标。"""
        edit = self._chat_input(main_hwnd)
        if edit is None:
            return None
        try:
            if getattr(edit, "IsOffscreen", False):
                return None
            r = edit.BoundingRectangle
            if not r or r.width() <= 0 or r.height() <= 0:
                return None
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
        except Exception:
            return None

    def _get_input_box_screen(
        self, main_hwnd: int, ox: int, oy: int, rw: int, rh: int, sidebar: int
    ) -> Optional[Tuple[int, int, int, int]]:
        """对照 get_input_box：UIA 矩形优先，像素探针次之，最后用本机校准比例。"""
        box = self._uia_input_box_screen(main_hwnd)
        if box:
            return box
        box = self._probe_input(ox, oy, rw, rh, sidebar)
        if box:
            return box
        # 本机 4.2 宽屏实测输入带（截图可见），避免探针阈值漂移时整条失败
        return (
            ox + int(rw * _INPUT_FALLBACK[0]),
            oy + int(rh * _INPUT_FALLBACK[1]),
            ox + int(rw * _INPUT_FALLBACK[2]),
            oy + int(rh * _INPUT_FALLBACK[3]),
        )

    def _input_box_has_text(self, box: Tuple[int, int, int, int]) -> bool:
        """对照 wechatauto._input_box_has_text：深色像素 sum<450 且 >20。"""
        x0, y0, x1, y1 = box
        rel = (x0 + 20, y0 + 10, x1 - 20, min(y1, y0 + 200))
        if rel[0] >= rel[2] or rel[1] >= rel[3]:
            return False
        return _has_dark_pixels(rel)

    def _guia_input_text(self, box: Tuple[int, int, int, int], text: str) -> bool:
        """对照 wechatauto.input_text：点上沿文本区 → 剪贴板 Ctrl+V → OCR/深色像素确认。"""
        x0, y0, x1, y1 = box
        band = max(8, min(48, (y1 - y0) // 4))
        needle = "".join((text or "").split())
        for _ in range(6):
            cx = (x0 + x1) // 2 + random.randint(-12, 12)
            cy = y0 + band // 2 + random.randint(-2, 2)
            _click(cx, cy)
            time.sleep(0.5)
            _ime_off()
            time.sleep(0.15)
            if not _set_clipboard(text):
                time.sleep(0.4)
                continue
            _ctrl(_VK_A)
            _tap(_VK_DELETE)
            _ctrl(_VK_V)
            time.sleep(0.8)
            # 优先 OCR 命中待发内容，避免工具栏深色像素误判
            try:
                from PIL import Image

                check = (x0 + 20, y0 + 8, x1 - 80, min(y1 - 8, y0 + 120))
                img = _grab(check)
                img2 = img.resize((img.size[0] * 2, img.size[1] * 2), Image.LANCZOS)
                blob = "".join(t for t, *_ in _ocr_lines(img2))
                for n in (needle[:10], needle[:6], needle[-6:]):
                    if n and n in blob:
                        return True
            except Exception:
                pass
            if self._input_box_has_text(box):
                return True
            time.sleep(0.3)
        return False

    def _input_has_text(self, screen_box: Tuple[int, int, int, int], expect: str) -> bool:
        """兼容旧调用：深色像素为主。"""
        return self._input_box_has_text(screen_box)

    def _current_chat(self, main_hwnd: int) -> Optional[str]:
        """对照 wechatauto.current_chat：读 chat_input_field.Name。"""
        edit = self._chat_input(main_hwnd)
        if edit is None:
            return None
        try:
            name = (edit.Name or "").strip()
            return name or None
        except Exception:
            return None

    def _pane_has_content(
        self, ox: int, oy: int, rw: int, rh: int, sidebar: int
    ) -> bool:
        """对照 wechatauto._pane_has_content：右侧消息区非全白。"""
        try:
            y0 = oy + int(rh * 0.18)
            y1 = oy + int(rh * 0.72)
            rel = (ox + sidebar + 40, y0, ox + rw - 40, y1)
            if rel[0] >= rel[2] or rel[1] >= rel[3]:
                return False
            img = _grab(rel)
            px = img.load()
            w, h = img.size
            non_white = sum(
                1
                for y in range(0, h, 6)
                for x in range(0, w, 6)
                if sum(px[x, y][:3]) / 3 <= 235
            )
            return non_white > 30
        except Exception:
            return False

    def _chat_is_open(
        self,
        main_hwnd: int,
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        sidebar: int,
        keyword: str = "文件传输助手",
    ) -> bool:
        """对照 wechatauto._chat_is_open：UIA Name 优先，标题 OCR 片段兜底。"""
        cur = self._current_chat(main_hwnd)
        if cur and _match_chat_title(cur, keyword):
            return True
        try:
            from PIL import Image

            # 标题只在右侧面板；不要往左扩进侧栏，否则会误读会话列表里的同名
            x0 = ox + sidebar + 8
            region = (x0, oy, ox + rw, oy + 120)
            img = _grab(region)
            img2 = img.resize((img.size[0] * 3, img.size[1] * 3), Image.LANCZOS)
            title = "".join(t for t, *_ in _ocr_lines(img2))
            if _match_chat_title(title, keyword):
                return True
            kw = (keyword or "").strip()
            return bool(kw) and (kw in title)
        except Exception:
            return False

    def _chat_open_confirmed(
        self,
        main_hwnd: int,
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        sidebar: int,
        keyword: str = "文件传输助手",
    ) -> bool:
        """打开会话后的确认。"""
        for _ in range(5):
            time.sleep(0.45)
            if self._chat_is_open(main_hwnd, ox, oy, rw, rh, sidebar, keyword):
                return True
            cur = self._current_chat(main_hwnd) or ""
            if _match_chat_title(cur, keyword):
                return True
            if self._chat_input(main_hwnd) is not None and _match_chat_title(cur, keyword):
                return True
            if self._get_input_box_screen(main_hwnd, ox, oy, rw, rh, sidebar):
                if _match_chat_title(self._current_chat(main_hwnd) or "", keyword):
                    return True
        return False

    def _find_session_click(
        self, ox: int, oy: int, rw: int, rh: int, sidebar: int
    ) -> Optional[Tuple[int, int]]:
        """对照 find_session：OCR 侧栏「文件传输助手」，找不到则上下滚动再找。"""
        from PIL import Image

        def _scan() -> Optional[Tuple[int, int]]:
            box = (ox, oy + int(rh * 0.04), ox + sidebar, oy + rh)
            img = _grab(box)
            img2 = img.resize((img.size[0] * 2, img.size[1] * 2), Image.LANCZOS)
            lines = _ocr_lines(img2)
            scale = 2
            name_col_left = int(sidebar * 0.18) * scale
            hits = []
            for text, x, y, w, h in lines:
                if x + w // 2 < name_col_left:
                    continue
                if not _match_filehelper(text):
                    continue
                hits.append((y, x, w, h))
            hits.sort(key=lambda t: t[0])
            if not hits:
                return None
            y, x, w, h = hits[0]
            cx = box[0] + (x + w // 2) // scale
            cy = box[1] + (y + h // 2) // scale
            return (cx, cy)

        hit = _scan()
        if hit:
            return hit

        # 会话被滚走：先点列表拿焦点，Home 回顶，再滚轮扫
        mid_x = ox + sidebar // 2
        mid_y = oy + int(rh * 0.40)
        _click(mid_x, mid_y)
        time.sleep(0.15)
        _tap(_VK_HOME)
        time.sleep(0.35)
        hit = _scan()
        if hit:
            return hit
        for _ in range(10):
            _wheel_at(mid_x, mid_y, delta=600)  # 向上
            hit = _scan()
            if hit:
                return hit
        for _ in range(12):
            _wheel_at(mid_x, mid_y, delta=-600)  # 向下
            hit = _scan()
            if hit:
                return hit
        return None

    def _ocr_click_keyword(
        self,
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        scan_w: int,
        keyword: str = "文件传输助手",
        skip_group: bool = True,
    ) -> Optional[Tuple[int, int]]:
        """在指定宽度内 OCR 并点击匹配行。"""
        from PIL import Image

        box = (ox, oy + int(rh * 0.06), ox + scan_w, oy + rh)
        img = _grab(box)
        img2 = img.resize((img.size[0] * 2, img.size[1] * 2), Image.LANCZOS)
        rows = sorted(_ocr_lines(img2), key=lambda r: r[2])
        scale = 2
        group_section = False
        for text, x, y, w, h in rows:
            tt = (text or "").replace(" ", "")
            if skip_group:
                if tt == "群聊":
                    group_section = True
                    continue
                if tt.startswith("聊天记录") or tt.startswith("查看全部"):
                    break
                if group_section or "包含" in tt:
                    continue
            if _match_chat_title(tt, keyword) or (keyword and keyword in tt):
                pass
            else:
                continue
            cx = box[0] + (x + w // 2) // scale
            cy = box[1] + (y + h // 2) // scale
            _click(cx, cy)
            time.sleep(0.7)
            return (cx, cy)
        return None

    def _search_bar_text(
        self, ox: int, oy: int, rh: int, sidebar: int
    ) -> str:
        """读侧栏顶部搜索条 OCR 文本。"""
        from PIL import Image

        rail = min(60, sidebar // 3)
        box = (ox + rail, oy, ox + sidebar - 36, oy + int(rh * 0.11))
        try:
            img = _grab(box)
            img2 = img.resize((img.size[0] * 2, img.size[1] * 2), Image.LANCZOS)
            return "".join(t for t, *_ in _ocr_lines(img2))
        except Exception:
            return ""

    def _click_search_box(
        self, ox: int, oy: int, rw: int, rh: int, sidebar: int
    ) -> Tuple[int, int]:
        """点中侧栏顶部「搜索」框（OCR 优先）。"""
        from PIL import Image

        rail = min(60, sidebar // 3)
        scx = ox + rail + int((sidebar - rail) * 0.40)
        scy = oy + int(rh * 0.048)
        box = (ox + rail, oy, ox + sidebar - 36, oy + int(rh * 0.11))
        try:
            img = _grab(box)
            img2 = img.resize((img.size[0] * 2, img.size[1] * 2), Image.LANCZOS)
            for text, x, y, w, h in _ocr_lines(img2):
                t = (text or "").replace(" ", "")
                if "搜索" not in t and "搜素" not in t:
                    continue
                scx = box[0] + (x + max(w // 2, 8)) // 2
                scy = box[1] + (y + h // 2) // 2
                break
        except Exception:
            pass
        _click(scx, scy)
        time.sleep(0.35)
        return scx, scy

    def _uia_search_edit(self, main_hwnd: int):
        """侧栏会话搜索框：mmui::XSearchField → Edit（对照 wechatauto.SessionBox）。"""
        import uiautomation as auto

        try:
            win = auto.ControlFromHandle(main_hwnd)
            if win is None:
                return None, None
            field = win.GroupControl(ClassName="mmui::XSearchField", searchDepth=22)
            if not field.Exists(0.8, 0.15):
                return win, None
            edit = field.EditControl()
            if not edit.Exists(0.8, 0.15):
                return win, None
            return win, edit
        except Exception:
            return None, None

    def _uia_fill_search(self, edit, keyword: str) -> bool:
        """写入搜索框：优先 SetValue（不抢焦点），失败再右键菜单「粘贴」。"""
        import uiautomation as auto

        try:
            vp = edit.GetValuePattern()
            if vp is not None and not getattr(vp, "IsReadOnly", False):
                vp.SetValue(keyword)
                time.sleep(0.15)
                if (vp.Value or "") == keyword or keyword in (vp.Value or ""):
                    return True
        except Exception:
            pass

        # 对照 SessionBox.search：RightClick → 剪贴板 → 菜单「粘贴」
        if not _set_clipboard(keyword):
            return False
        try:
            edit.RightClick(waitTime=0.12)
        except Exception:
            try:
                r = edit.BoundingRectangle
                _click((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                time.sleep(0.1)
                # 无 RightClick 时退 Ctrl+V（已点中搜索框）
                edit.SendKeys("{Ctrl}a{Delete}{Ctrl}v", waitTime=0.05)
                time.sleep(0.3)
                return True
            except Exception:
                return False
        time.sleep(0.25)
        try:
            menu = auto.MenuControl(ClassName="mmui::XMenu", searchDepth=8)
            if not menu.Exists(0.8, 0.1):
                # 部分版本菜单挂在桌面根
                menu = auto.ControlFromHandle(_user32.GetForegroundWindow())
            pasted = False
            for c in getattr(menu, "GetChildren", lambda: [])() or []:
                try:
                    if c.ControlTypeName == "MenuItemControl" and (c.Name or "") == "粘贴":
                        c.Click(waitTime=0.1)
                        pasted = True
                        break
                except Exception:
                    continue
            if not pasted:
                edit.SendKeys("{Ctrl}v", waitTime=0.05)
        except Exception:
            try:
                edit.SendKeys("{Ctrl}v", waitTime=0.05)
            except Exception:
                return False
        time.sleep(0.35)
        return True

    def _ensure_search_edit(self, main_hwnd: int, ox: int, oy: int, rw: int, rh: int, sidebar: int):
        """等到侧栏搜索框出现在 UIA 树里（Esc/切会话后树可能暂时空）。"""
        try:
            from wxkit.gui.a11y import wake_mmui
        except Exception:
            wake_mmui = None  # type: ignore

        for i in range(6):
            if wake_mmui is not None:
                try:
                    wake_mmui()
                except Exception:
                    pass
            win, edit = self._uia_search_edit(main_hwnd)
            if edit is not None:
                return win, edit
            # 点搜索区 / 左侧「微信」栏，促使 mmui 树重新物化
            if i % 2 == 0:
                self._click_search_box(ox, oy, rw, rh, sidebar)
            else:
                _click(ox + 28, oy + int(rh * 0.16))
                time.sleep(0.35)
            time.sleep(0.35)
        return self._uia_search_edit(main_hwnd)

    def _search_open_chat(
        self,
        main_hwnd: int,
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        sidebar: int,
        keyword: str,
    ) -> Optional[Tuple[int, int]]:
        """搜框填关键词 → 精确点结果（禁止回车选人）。

        对照 wechatauto.SessionBox：XSearchField + SetValue/粘贴 + 点 ListItem。
        注意：不要先按 Esc——会把刚唤醒的 mmui 树打掉。
        """
        import uiautomation as auto

        keyword = (keyword or "").strip()
        if not keyword:
            return None
        sx0 = ox + int(sidebar * _SEARCH_RATIO[0])
        sy0 = oy + int(rh * _SEARCH_RATIO[1])
        sx1 = ox + int(sidebar * _SEARCH_RATIO[2])
        sy1 = oy + int(rh * _SEARCH_RATIO[3])
        scx, scy = (sx0 + sx1) // 2, (sy0 + sy1) // 2

        _bring_to_front(main_hwnd, keep_topmost=True)
        time.sleep(0.15)

        # 客服群在搜索结果「群聊」分区，OCR 兜底不能跳过群聊节
        skip_group = _match_filehelper(keyword)
        win, edit = self._ensure_search_edit(main_hwnd, ox, oy, rw, rh, sidebar)
        if edit is None or win is None:
            hit = self._ocr_click_keyword(
                ox, oy, rw, rh, sidebar, keyword, skip_group=skip_group
            )
            if not hit:
                return None
            time.sleep(0.7)
            if self._chat_is_open(main_hwnd, ox, oy, rw, rh, sidebar, keyword):
                return hit
            return None

        try:
            r = edit.BoundingRectangle
            if r and r.width() > 0:
                scx = (r.left + r.right) // 2
                scy = (r.top + r.bottom) // 2
        except Exception:
            pass

        if not self._uia_fill_search(edit, keyword):
            return None
        time.sleep(0.9)

        clicked = False
        try:
            pop = win.WindowControl(ClassName="mmui::SearchContentPopover")
            root = pop if pop.Exists(0.6, 0.1) else win
            item = root.ListItemControl(Name=keyword, searchDepth=22)
            if item.Exists(0.8, 0.15):
                item.Click(waitTime=0.12)
                clicked = True
            else:
                for c, _d in auto.WalkControl(root, maxDepth=24):
                    try:
                        name = (c.Name or "").strip()
                        if c.ControlTypeName != "ListItemControl" or not name:
                            continue
                        head = name.split("\n")[0].strip()
                        if head == keyword or _match_chat_title(head, keyword):
                            c.Click(waitTime=0.12)
                            clicked = True
                            break
                    except Exception:
                        continue
        except Exception:
            pass

        if not clicked:
            hit = self._ocr_click_keyword(
                ox,
                oy,
                rw,
                rh,
                max(sidebar, int(rw * 0.55)),
                keyword,
                skip_group=skip_group,
            )
            if hit:
                clicked = True
                scx, scy = hit

        if not clicked:
            return None

        time.sleep(0.7)
        if not self._chat_is_open(main_hwnd, ox, oy, rw, rh, sidebar, keyword):
            return None

        # 点输入框收起搜索浮层（不用 Esc，避免打掉 UIA 树）
        _ime_off()
        box = self._get_input_box_screen(main_hwnd, ox, oy, rw, rh, sidebar)
        if box:
            x0, y0, x1, y1 = box
            band = max(8, min(48, (y1 - y0) // 4))
            _click((x0 + x1) // 2, y0 + band // 2)
            time.sleep(0.2)
            _ime_off()
        return (scx, scy)

    def _open_chat(
        self,
        main_hwnd: int,
        ox: int,
        oy: int,
        rw: int,
        rh: int,
        sidebar: int,
        keyword: str,
    ) -> Optional[Tuple[int, int]]:
        """打开指定会话：搜索框填名 → 点结果（禁止回车选人）。"""
        keyword = (keyword or "").strip()
        sx0 = ox + int(sidebar * _SEARCH_RATIO[0])
        sy0 = oy + int(rh * _SEARCH_RATIO[1])
        sx1 = ox + int(sidebar * _SEARCH_RATIO[2])
        sy1 = oy + int(rh * _SEARCH_RATIO[3])
        scx, scy = (sx0 + sx1) // 2, (sy0 + sy1) // 2

        cur = self._current_chat(main_hwnd) or ""
        if _match_chat_title(cur, keyword):
            return scx, scy

        got = self._search_open_chat(main_hwnd, ox, oy, rw, rh, sidebar, keyword)
        if not got:
            return None
        for _ in range(4):
            time.sleep(0.3)
            if self._chat_is_open(main_hwnd, ox, oy, rw, rh, sidebar, keyword):
                return got
        return None

    def _probe_input(
        self, ox: int, oy: int, rw: int, rh: int, sidebar: int
    ) -> Optional[Tuple[int, int, int, int]]:
        """对照 wechatauto._probe_input_box：浅色区 + 1~4px 细灰分界线。

        返回屏幕绝对坐标。条件不满足直接 None（不回退默认比例，避免误点）。
        """
        right0 = sidebar
        sx = ox + (right0 + rw) // 2
        try:
            for probe_off in (150, 120, 200, 250, 350, 100, 450):
                probe_y = rh - probe_off
                if probe_y <= int(rh * 0.50):
                    continue
                sy = oy + probe_y
                row = _grab((ox + right0, sy, ox + rw, sy + 1))
                px = row.load()
                w = row.size[0]
                # 本机输入区实测约 (238,238,240)，阈值 240 会整片判失败
                light = sum(1 for x in range(0, w, 2) if sum(px[x, 0][:3]) / 3 > 230)
                if light / max(1, (w + 1) // 2) < 0.75:
                    continue
                scan_top = oy + int(rh * 0.50)
                col = _grab((sx, scan_top, sx + 1, sy + 1))
                pc = col.load()
                dy = sy - scan_top

                def _lum(yy: int) -> float:
                    return sum(pc[0, yy][:3]) / 3

                y0 = dy
                while y0 > 0 and _lum(y0) > 230:
                    y0 -= 1
                y0 += 1
                y1 = dy
                while y1 < col.size[1] - 1 and _lum(y1) > 230:
                    y1 += 1
                g = y0 - 1
                while g >= 0 and _lum(g) <= 230:
                    g -= 1
                divider_h = (y0 - 1) - g
                y0_abs = scan_top + y0 - oy
                y1_abs = scan_top + y1 - oy
                if (
                    1 <= divider_h <= 8
                    and y1_abs - y0_abs >= 70
                    and y0_abs >= int(rh * 0.45)
                    and y1_abs >= int(rh * 0.75)
                ):
                    return (ox + right0, oy + y0_abs, ox + rw, oy + y1_abs)
        except Exception:
            return None
        return None
