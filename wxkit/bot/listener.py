# -*- coding: utf-8 -*-
"""按会话轮询解密消息库，产出新消息事件。"""

from __future__ import annotations

import re
import time
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

LogFn = Callable[[str, str], None]
OnMsgFn = Callable[[str, dict], None]


def strip_sender_prefix(content: str) -> str:
    """群消息常见前缀：wxid_xxx:\\n正文 或 昵称:\\n正文。"""
    text = content or ""
    if ":\n" in text[:80]:
        return text.split(":\n", 1)[1].strip()
    if "：" in text[:40] and text.find("：") < 40:
        head, _, rest = text.partition("：")
        if rest and len(head) < 40 and " " not in head.strip():
            return rest.strip()
    return text.strip()


def extract_at_question(content: str, aliases: Iterable[str]) -> Optional[str]:
    """若正文 @ 了任一别名，返回去掉 @别名 后的问题；否则 None。"""
    body = strip_sender_prefix(content)
    if not body:
        return None
    hit = False
    cleaned = body
    for alias in aliases:
        a = (alias or "").strip()
        if not a:
            continue
        token = "@" + a
        if token in cleaned:
            hit = True
            cleaned = cleaned.replace(token, " ")
    if not hit:
        return None
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.strip(" \t\r\n,，;；")
    return cleaned or None


def looks_like_self(content: str, my_wxid: str, my_aliases: Iterable[str]) -> bool:
    raw = content or ""
    wxid = (my_wxid or "").strip()
    if wxid and raw.startswith(wxid + ":"):
        return True
    head = raw.split(":\n", 1)[0].strip() if ":\n" in raw[:80] else ""
    for a in my_aliases:
        if a and head == a:
            return True
    return False


class MessagePoller:
    """对启用中的 peer 轮询 ChatStore.messages。"""

    def __init__(
        self,
        store,
        *,
        poll_sec: float = 0.45,
        log: Optional[LogFn] = None,
    ):
        self.store = store
        self.poll_sec = max(0.25, float(poll_sec))
        self.log = log or (lambda _m, _l: None)
        self._cursors: Dict[str, int] = {}  # peer -> max sort_seq seen
        self._session_ts: Dict[str, int] = {}  # peer -> last session timestamp
        self._boot_ts = int(time.time())
        self._seen: Set[Tuple[str, int, int]] = set()
        self._started = False
        self._force_rounds = 0  # 偶发强制刷新，防 mtime 不更新漏消息

    def reset_boot(self) -> None:
        self._boot_ts = int(time.time())
        self._cursors.clear()
        self._session_ts.clear()
        self._seen.clear()
        self._started = False
        self._force_rounds = 0

    def _prime_peer(self, peer: str) -> None:
        """首次见到 peer：记下当前最大 sort_seq，不回放历史。"""
        try:
            self._session_ts[peer] = int(self.store.session_last_ts(peer) or 0)
            msgs = self.store.messages(peer, limit=20, force=False)
        except Exception as exc:
            self.log(f"[水位] 初始化失败 {peer}：{exc}", "warn")
            return
        max_seq = 0
        for m in msgs:
            seq = int(m.get("sort_seq") or 0)
            max_seq = max(max_seq, seq)
            key = (peer, seq, int(m.get("local_id") or 0))
            self._seen.add(key)
        self._cursors[peer] = max_seq
        self._started = True
        self.log(
            f"[水位] 开始监听 {peer} ts={self._session_ts.get(peer)} seq={max_seq}",
            "info",
        )

    def poll_once(self, peers: List[str], on_msg: OnMsgFn) -> int:
        n = 0
        self._force_rounds += 1
        # 每 ~8 秒强制扫一次消息库，防止微信写库不改 mtime
        force_msg = self._force_rounds % 16 == 0
        for peer in peers:
            if peer not in self._cursors:
                self._prime_peer(peer)
                continue

            try:
                ts = int(self.store.session_last_ts(peer) or 0)
            except Exception as exc:
                self.log(f"水位 {peer} 失败：{exc}", "warn")
                continue

            prev_ts = self._session_ts.get(peer, 0)
            if not force_msg and ts <= prev_ts:
                continue
            changed = ts > prev_ts
            self._session_ts[peer] = max(prev_ts, ts)
            if changed:
                self.log(f"[水位] {peer} 有更新 {prev_ts} → {ts}", "info")

            try:
                # 会话水位上升 → 强制刷消息库一次；平时靠源文件 mtime/size 增量
                msgs = self.store.messages(peer, limit=25, force=(changed or force_msg))
            except Exception as exc:
                self.log(f"[轮询] 读消息失败 {peer}：{exc}", "warn")
                continue

            cursor = self._cursors.get(peer, 0)
            fresh = []
            for m in msgs:
                seq = int(m.get("sort_seq") or 0)
                lid = int(m.get("local_id") or 0)
                key = (peer, seq, lid)
                if key in self._seen:
                    continue
                if seq < cursor - 5:
                    self._seen.add(key)
                    continue
                fresh.append(m)
            fresh.sort(key=lambda x: int(x.get("sort_seq") or 0))
            for m in fresh:
                seq = int(m.get("sort_seq") or 0)
                lid = int(m.get("local_id") or 0)
                key = (peer, seq, lid)
                self._seen.add(key)
                self._cursors[peer] = max(self._cursors.get(peer, 0), seq)
                if int(m.get("create_time") or 0) < self._boot_ts - 1:
                    continue
                on_msg(peer, m)
                n += 1
            if len(self._seen) > 5000:
                self._seen = set(list(self._seen)[-2000:])
        return n
