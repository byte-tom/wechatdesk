# -*- coding: utf-8 -*-
"""客服群助手：监听 @我 后自动回复。"""

from wxkit.bot.ai_config import AiConfigStore
from wxkit.bot.assistant import CustomerAssistant
from wxkit.bot.watch import WatchStore

__all__ = ["AiConfigStore", "CustomerAssistant", "WatchStore"]
