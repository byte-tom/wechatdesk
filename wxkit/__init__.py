"""wechatdesk 核心库：本机微信 4.x 只读库访问 + 受护栏约束的桌面操作。"""

from __future__ import annotations

__version__ = "0.1.0"

from wxkit.db.store import ChatStore
from wxkit.safety.guard import SafetyGuard

__all__ = ["ChatStore", "SafetyGuard", "__version__"]
