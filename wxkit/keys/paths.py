# -*- coding: utf-8 -*-
"""定位本机微信 4.x 账号数据目录。"""

from __future__ import annotations

import glob
import os
import re
from typing import List, Optional


def _has_db_storage(path: str) -> bool:
    return os.path.isdir(os.path.join(path, "db_storage"))


def _accounts_under(root: Optional[str], depth: int = 2) -> List[str]:
    if not root or not os.path.isdir(root):
        return []
    hits: List[str] = []
    root = os.path.normpath(root)
    if _has_db_storage(root):
        hits.append(root)
    try:
        level1 = [os.path.join(root, n) for n in os.listdir(root)]
    except OSError:
        return hits
    for p in level1:
        if not os.path.isdir(p):
            continue
        if _has_db_storage(p):
            hits.append(p)
            continue
        if depth < 2:
            continue
        if os.path.basename(p).lower() in ("xwechat_files", "wechat files", "wechat_files"):
            hits.extend(_accounts_under(p, depth=1))
            continue
        # 再下一层浅扫
        try:
            for n2 in os.listdir(p):
                c2 = os.path.join(p, n2)
                if _has_db_storage(c2):
                    hits.append(c2)
        except OSError:
            pass
    return hits


def _read_small_text(path: str, limit: int = 8000) -> str:
    try:
        if os.path.getsize(path) > 1_500_000:
            return ""
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(limit)
    except OSError:
        return ""


def discover_account_homes() -> List[str]:
    """返回含 db_storage 的账号目录（最近写入优先）。"""
    user = os.environ.get("USERPROFILE", "")
    appdata = os.environ.get("APPDATA", "")
    local = os.environ.get("LOCALAPPDATA", "")
    candidates: List[str] = []

    # 常见根
    for base in (
        os.path.join(user, "Documents", "xwechat_files"),
        os.path.join(user, "Documents"),
        os.path.join(user, "xwechat_files"),
        "D:\\xwechat_files",
        "E:\\xwechat_files",
    ):
        candidates.extend(_accounts_under(base, depth=2))

    # 配置里抠路径（只扫浅层 ini/json/txt）
    for cfg_root in (
        os.path.join(appdata, "Tencent", "xwechat"),
        os.path.join(local, "Tencent", "xwechat"),
        os.path.join(appdata, "Tencent", "WeChat"),
    ):
        if not os.path.isdir(cfg_root):
            continue
        for pattern in ("*.ini", "*.json", "*.txt", "*.config"):
            for fp in glob.glob(os.path.join(cfg_root, "**", pattern), recursive=True):
                text = _read_small_text(fp)
                if not text:
                    continue
                for m in re.finditer(r"[A-Za-z]:\\[^\r\n\"']{6,200}", text):
                    p = m.group(0).rstrip("\\/")
                    candidates.extend(_accounts_under(p, depth=2))
                    if _has_db_storage(p):
                        candidates.append(p)

    uniq: List[str] = []
    seen = set()
    for c in candidates:
        c = os.path.normpath(c)
        if c in seen or not _has_db_storage(c):
            continue
        seen.add(c)
        uniq.append(c)

    def freshness(account_dir: str) -> float:
        base = os.path.join(account_dir, "db_storage")
        newest = 0.0
        for root, _, files in os.walk(base):
            for f in files:
                if f.endswith(".db"):
                    try:
                        newest = max(newest, os.path.getmtime(os.path.join(root, f)))
                    except OSError:
                        pass
        return newest

    uniq.sort(key=freshness, reverse=True)
    return uniq


def list_encrypted_dbs(account_dir: str) -> List[tuple]:
    base = os.path.join(account_dir, "db_storage")
    out = []
    for root, _, files in os.walk(base):
        rel_root = os.path.relpath(root, base)
        if rel_root.replace("\\", "/").startswith("migrate"):
            continue
        for name in files:
            if not name.endswith(".db") or name.endswith(("-wal", "-shm")):
                continue
            abs_path = os.path.join(root, name)
            rel = name if rel_root == "." else os.path.join(rel_root, name)
            out.append((rel.replace("\\", "/"), abs_path, os.path.getsize(abs_path)))
    return out
