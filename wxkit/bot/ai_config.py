# -*- coding: utf-8 -*-
"""回复模型配置。Key 只存在本机。"""

from __future__ import annotations

import json
import os
from typing import Dict, List

from wxkit.bot.llm import PROVIDERS


_DEFAULT_PERSONA = (
    "你是电商店铺的售前售后客服小助手。用简洁、礼貌的中文回答。"
    "优先依据知识库；知识库没有的内容不要编造，应说明需人工核实。"
    "回答控制在短段落或分点步骤，方便直接发到微信。"
)


class AiConfigStore:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, "ai.json")
        self.provider: str = "deepseek"
        self.api_key: str = ""
        self.model: str = "deepseek-chat"
        self.base_url: str = "https://api.deepseek.com"
        self.persona: str = _DEFAULT_PERSONA
        self.knowledge: str = ""
        self.my_aliases: List[str] = []
        self.groups_only: bool = False
        self.cooldown_sec: float = 5.0
        self.profiles: Dict[str, dict] = {}
        self._load()

    def _default_profile(self, provider: str) -> dict:
        preset = PROVIDERS.get(provider) or PROVIDERS["deepseek"]
        return {
            "api_key": "",
            "model": preset["model"],
            "base_url": preset["base_url"],
        }

    def _normalize_profile(self, provider: str, raw: dict | None) -> dict:
        base = self._default_profile(provider)
        obj = raw if isinstance(raw, dict) else {}
        key = str(obj.get("api_key") or "")
        model = str(obj.get("model") or base["model"]).strip() or base["model"]
        base_url = str(obj.get("base_url") or base["base_url"]).strip().rstrip("/") or base["base_url"]
        return {"api_key": key, "model": model, "base_url": base_url}

    def _apply_profile(self, provider: str) -> None:
        profile = self._normalize_profile(provider, self.profiles.get(provider))
        self.profiles[provider] = profile
        self.provider = provider
        self.api_key = profile["api_key"]
        self.model = profile["model"]
        self.base_url = profile["base_url"]

    def _store_current_profile(self) -> None:
        self.profiles[self.provider] = {
            "api_key": self.api_key,
            "model": self.model,
            "base_url": self.base_url,
        }

    def _load(self) -> None:
        if not os.path.exists(self.path):
            self._apply_profile("deepseek")
            self._save()
            return
        try:
            obj = json.loads(open(self.path, "r", encoding="utf-8").read())
            provider = str(obj.get("provider") or "deepseek").lower()
            self.provider = provider if provider in PROVIDERS else "deepseek"
            raw_profiles = obj.get("profiles") if isinstance(obj.get("profiles"), dict) else {}
            self.profiles = {}
            for pid in PROVIDERS:
                if pid in raw_profiles:
                    self.profiles[pid] = self._normalize_profile(pid, raw_profiles.get(pid))
            # 兼容旧版：只有一份全局 Key 时，归到当前供应商
            if self.provider not in self.profiles:
                self.profiles[self.provider] = self._normalize_profile(
                    self.provider,
                    {
                        "api_key": obj.get("api_key") or "",
                        "model": obj.get("model"),
                        "base_url": obj.get("base_url"),
                    },
                )
            self._apply_profile(self.provider)
            self.persona = str(obj.get("persona") or _DEFAULT_PERSONA)
            self.knowledge = str(obj.get("knowledge") or "")
            aliases = obj.get("my_aliases") or []
            self.my_aliases = [str(a).strip() for a in aliases if str(a).strip()]
            self.groups_only = bool(obj.get("groups_only", False))
            self.cooldown_sec = float(obj.get("cooldown_sec", 5.0))
            self._save()
        except Exception:
            pass

    def _save(self) -> None:
        self._store_current_profile()
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "provider": self.provider,
                    "api_key": self.api_key,
                    "model": self.model,
                    "base_url": self.base_url,
                    "profiles": self.profiles,
                    "persona": self.persona,
                    "knowledge": self.knowledge,
                    "my_aliases": self.my_aliases,
                    "groups_only": self.groups_only,
                    "cooldown_sec": self.cooldown_sec,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

    @staticmethod
    def _mask_key(key: str) -> str:
        k = key or ""
        if not k:
            return ""
        if len(k) <= 6:
            return "*" * len(k)
        return k[:3] + "*" * (len(k) - 6) + k[-3:]

    def _profile_snapshot(self, provider: str) -> dict:
        profile = self._normalize_profile(provider, self.profiles.get(provider))
        key = profile.get("api_key") or ""
        return {
            "api_key": self._mask_key(key),
            "api_key_set": bool(key),
            "model": profile.get("model"),
            "base_url": profile.get("base_url"),
        }

    def snapshot(self, *, reveal_key: bool = False) -> dict:
        return {
            "provider": self.provider,
            "providers": [
                {"id": k, "label": v["label"], "model": v["model"], "base_url": v["base_url"]}
                for k, v in PROVIDERS.items()
            ],
            "profiles": {pid: self._profile_snapshot(pid) for pid in PROVIDERS},
            "api_key": self.api_key if reveal_key else self._mask_key(self.api_key),
            "api_key_set": bool(self.api_key),
            "model": self.model,
            "base_url": self.base_url,
            "persona": self.persona,
            "knowledge": self.knowledge,
            "my_aliases": list(self.my_aliases),
            "groups_only": self.groups_only,
            "cooldown_sec": self.cooldown_sec,
        }

    def update(self, **kwargs) -> dict:
        if "provider" in kwargs and kwargs["provider"] is not None:
            provider = str(kwargs["provider"]).lower()
            if provider in PROVIDERS and provider != self.provider:
                self._store_current_profile()
                self._apply_profile(provider)
            elif provider in PROVIDERS:
                self.provider = provider
        if "api_key" in kwargs and kwargs["api_key"] is not None:
            key = str(kwargs["api_key"]).strip()
            if key and "*" not in key:
                self.api_key = key
            elif key == "":
                self.api_key = ""
        if "model" in kwargs and kwargs["model"] is not None:
            self.model = str(kwargs["model"]).strip() or PROVIDERS[self.provider]["model"]
        if "base_url" in kwargs and kwargs["base_url"] is not None:
            self.base_url = (
                str(kwargs["base_url"]).strip().rstrip("/")
                or PROVIDERS[self.provider]["base_url"]
            )
        if "persona" in kwargs and kwargs["persona"] is not None:
            self.persona = str(kwargs["persona"]) or _DEFAULT_PERSONA
        if "knowledge" in kwargs and kwargs["knowledge"] is not None:
            self.knowledge = str(kwargs["knowledge"])
        if "my_aliases" in kwargs and isinstance(kwargs["my_aliases"], list):
            self.my_aliases = [str(a).strip() for a in kwargs["my_aliases"] if str(a).strip()]
        if "groups_only" in kwargs and kwargs["groups_only"] is not None:
            self.groups_only = bool(kwargs["groups_only"])
        if "cooldown_sec" in kwargs and kwargs["cooldown_sec"] is not None:
            self.cooldown_sec = max(3.0, float(kwargs["cooldown_sec"]))
        self._save()
        return self.snapshot()

    def append_knowledge(self, text: str) -> dict:
        chunk = (text or "").strip()
        if not chunk:
            return self.snapshot()
        if self.knowledge.strip():
            self.knowledge = self.knowledge.rstrip() + "\n\n" + chunk
        else:
            self.knowledge = chunk
        self._save()
        return self.snapshot()
