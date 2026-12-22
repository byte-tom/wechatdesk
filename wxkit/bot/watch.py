# -*- coding: utf-8 -*-
"""监听会话名单持久化。"""

from __future__ import annotations

import json
import os
from typing import Dict, List, Optional


class WatchStore:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, "watch.json")
        self._items: List[dict] = []
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self.path):
            self._save()
            return
        try:
            obj = json.loads(open(self.path, "r", encoding="utf-8").read())
            items = obj.get("items") if isinstance(obj, dict) else obj
            self._items = []
            for it in items or []:
                if not isinstance(it, dict):
                    continue
                username = (it.get("username") or "").strip()
                if not username:
                    continue
                self._items.append(
                    {
                        "username": username,
                        "title": (it.get("title") or username).strip(),
                        "enabled": bool(it.get("enabled", True)),
                    }
                )
        except Exception:
            self._items = []

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"items": self._items}, f, ensure_ascii=False, indent=2)

    def snapshot(self) -> dict:
        return {"items": [dict(x) for x in self._items]}

    def enabled_usernames(self) -> List[str]:
        return [x["username"] for x in self._items if x.get("enabled")]

    def get(self, username: str) -> Optional[dict]:
        u = (username or "").strip()
        for x in self._items:
            if x["username"] == u:
                return dict(x)
        return None

    def put_list(self, items: List[dict]) -> dict:
        out: List[dict] = []
        seen = set()
        for it in items or []:
            if not isinstance(it, dict):
                continue
            username = (it.get("username") or "").strip()
            if not username or username in seen:
                continue
            seen.add(username)
            out.append(
                {
                    "username": username,
                    "title": (it.get("title") or username).strip(),
                    "enabled": bool(it.get("enabled", True)),
                }
            )
        self._items = out
        self._save()
        return self.snapshot()

    def upsert(self, username: str, title: str = "", enabled: bool = True) -> dict:
        username = (username or "").strip()
        if not username:
            raise ValueError("username 为空")
        title = (title or username).strip()
        for x in self._items:
            if x["username"] == username:
                x["title"] = title or x["title"]
                x["enabled"] = bool(enabled)
                self._save()
                return self.snapshot()
        self._items.append({"username": username, "title": title, "enabled": bool(enabled)})
        self._save()
        return self.snapshot()

    def remove(self, username: str) -> dict:
        u = (username or "").strip()
        self._items = [x for x in self._items if x["username"] != u]
        self._save()
        return self.snapshot()

    def set_enabled(self, username: str, enabled: bool) -> dict:
        u = (username or "").strip()
        for x in self._items:
            if x["username"] == u:
                x["enabled"] = bool(enabled)
                self._save()
                return self.snapshot()
        raise KeyError(username)
