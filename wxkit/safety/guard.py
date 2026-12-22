# -*- coding: utf-8 -*-
"""写出操作护栏：默认只读、白名单（监听名单）、限频、审计。"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class SafetyConfig:
    read_only: bool = True
    allow_auto_reply: bool = False
    whitelist: List[str] = field(default_factory=list)
    min_interval_sec: float = 12.0
    hourly_limit: int = 30
    require_confirm_token: bool = True


class SafetyGuard:
    def __init__(self, data_dir: str, config: Optional[SafetyConfig] = None):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "safety.json")
        self.audit_path = os.path.join(data_dir, "audit.jsonl")
        self.cfg = config or SafetyConfig()
        self._last_send_at: Dict[str, float] = {}
        self._hourly: List[float] = []
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self.path):
            self._save()
            return
        try:
            obj = json.loads(open(self.path, "r", encoding="utf-8").read())
            self.cfg.read_only = bool(obj.get("read_only", True))
            self.cfg.allow_auto_reply = bool(obj.get("allow_auto_reply", False))
            self.cfg.whitelist = list(obj.get("whitelist") or [])
            self.cfg.min_interval_sec = float(obj.get("min_interval_sec", 12.0))
            self.cfg.hourly_limit = int(obj.get("hourly_limit", 30))
        except Exception:
            pass

    def _save(self) -> None:
        payload = {
            "read_only": self.cfg.read_only,
            "allow_auto_reply": self.cfg.allow_auto_reply,
            "whitelist": self.cfg.whitelist,
            "min_interval_sec": self.cfg.min_interval_sec,
            "hourly_limit": self.cfg.hourly_limit,
        }
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    def snapshot(self) -> dict:
        return {
            "read_only": self.cfg.read_only,
            "allow_auto_reply": self.cfg.allow_auto_reply,
            "whitelist": list(self.cfg.whitelist),
            "min_interval_sec": self.cfg.min_interval_sec,
            "hourly_limit": self.cfg.hourly_limit,
        }

    def sync_whitelist(self, usernames: List[str]) -> dict:
        """白名单与「已启用监听」会话同步（不可手填任意联系人）。"""
        cleaned = []
        seen = set()
        for u in usernames or []:
            u = (u or "").strip()
            if not u or u in seen:
                continue
            seen.add(u)
            cleaned.append(u)
        self.cfg.whitelist = cleaned
        self._save()
        return self.snapshot()

    def update(self, **kwargs) -> dict:
        if "read_only" in kwargs:
            self.cfg.read_only = bool(kwargs["read_only"])
        if "allow_auto_reply" in kwargs:
            self.cfg.allow_auto_reply = bool(kwargs["allow_auto_reply"])
        # whitelist 不接受前端随意改写；由 sync_whitelist 维护
        if "min_interval_sec" in kwargs:
            self.cfg.min_interval_sec = max(3.0, float(kwargs["min_interval_sec"]))
        if "hourly_limit" in kwargs:
            self.cfg.hourly_limit = max(1, int(kwargs["hourly_limit"]))
        self._save()
        self._audit("config_update", "-", json.dumps(self.snapshot(), ensure_ascii=False))
        return self.snapshot()

    def _audit(self, action: str, peer: str, detail: str, allowed: bool = True) -> None:
        line = {
            "ts": time.time(),
            "action": action,
            "peer": peer,
            "detail": detail[:500],
            "allowed": allowed,
        }
        with open(self.audit_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    @staticmethod
    def _peer_aliases(peer: str) -> List[str]:
        p = (peer or "").strip()
        aliases = {p}
        if p in ("filehelper", "文件传输助手", "file helper"):
            aliases.update({"filehelper", "文件传输助手"})
        return list(aliases)

    def _in_whitelist(self, peer: str) -> bool:
        allowed = set(self.cfg.whitelist or [])
        if "文件传输助手" in allowed:
            allowed.add("filehelper")
        if "filehelper" in allowed:
            allowed.add("文件传输助手")
        return any(a in allowed for a in self._peer_aliases(peer))

    def check_send(self, peer: str, text: str, *, confirmed: bool = False, auto: bool = False) -> Tuple[bool, str]:
        peer = peer or ""
        if self.cfg.read_only:
            self._audit("send", peer, text, allowed=False)
            return False, "当前为只读模式，已拦截发送（请取消勾选「只读模式」并点保存）"
        if auto and not self.cfg.allow_auto_reply:
            self._audit("send_auto", peer, text, allowed=False)
            return False, "自动回复未启用"
        if not self._in_whitelist(peer):
            self._audit("send", peer, text, allowed=False)
            return False, "目标不在监听白名单（请先搜索并加入监听）"
        if self.cfg.require_confirm_token and not confirmed and not auto:
            self._audit("send", peer, text, allowed=False)
            return False, "请勾选「确认发送」后再发"
        now = time.time()
        last = self._last_send_at.get(peer, 0.0)
        if now - last < self.cfg.min_interval_sec:
            self._audit("send", peer, text, allowed=False)
            return False, f"发送过快，请至少间隔 {self.cfg.min_interval_sec:.0f}s"
        self._hourly = [t for t in self._hourly if now - t < 3600]
        if len(self._hourly) >= self.cfg.hourly_limit:
            self._audit("send", peer, text, allowed=False)
            return False, "已达每小时发送上限"
        return True, "ok"

    def mark_sent(self, peer: str, text: str) -> None:
        now = time.time()
        self._last_send_at[peer] = now
        self._hourly.append(now)
        self._audit("send", peer, text, allowed=True)
