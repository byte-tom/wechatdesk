# -*- coding: utf-8 -*-
"""按供应商调用回复接口。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Dict

PROVIDERS: Dict[str, dict] = {
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com",
        "model": "gpt-4o-mini",
    },
    "qwen": {
        "label": "通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode",
        "model": "qwen-plus",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4-flash",
    },
    "custom": {
        "label": "自定义",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
    },
}


def build_system_prompt(persona: str, knowledge: str) -> str:
    parts = [
        (persona or "").strip()
        or (
            "你是电商店铺的售前售后客服小助手。用简洁、礼貌的中文回答。"
            "优先依据知识库；没有的内容不要编造。"
        )
    ]
    knowledge = (knowledge or "").strip()
    if knowledge:
        parts.append("以下是公司业务知识库，请优先依据这些内容回答：\n" + knowledge)
    parts.append("回答要求：中文、简洁、可直接发给微信客户；不要输出思考过程。")
    return "\n\n".join(parts)


def chat(
    *,
    api_key: str,
    model: str,
    base_url: str,
    system: str,
    user: str,
    timeout: float = 45.0,
) -> str:
    if not (api_key or "").strip():
        raise RuntimeError("未配置 API Key")
    root = (base_url or "https://api.deepseek.com").rstrip("/")
    if root.endswith("/v1"):
        url = root + "/chat/completions"
    else:
        url = root + "/v1/chat/completions"
    payload = {
        "model": model or "deepseek-chat",
        "messages": [
            {"role": "system", "content": system or ""},
            {"role": "user", "content": user or ""},
        ],
        "temperature": 0.3,
        "stream": False,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key.strip()}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"LLM 请求失败：{exc}") from exc

    try:
        content = body["choices"][0]["message"]["content"]
    except Exception as exc:
        raise RuntimeError(f"LLM 返回异常：{str(body)[:200]}") from exc
    text = (content or "").strip()
    if not text:
        raise RuntimeError("LLM 返回空内容")
    return text
