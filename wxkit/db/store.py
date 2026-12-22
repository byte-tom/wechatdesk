# -*- coding: utf-8 -*-
"""ChatStore：解密镜像 + 只读查询会话/消息/资料。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from wxkit.crypto.page_cipher import PAGE_BYTES, PageCipher
from wxkit.keys.paths import list_encrypted_dbs
from wxkit.keys.vault import KeyVault


def _msg_table_name(username: str) -> str:
    """微信 4.x：Msg_ + md5(utf8 username)。"""
    digest = hashlib.md5(username.encode("utf-8")).hexdigest()
    return f"Msg_{digest}"

TYPE_LABELS = {
    1: "文本",
    3: "图片",
    34: "语音",
    43: "视频",
    47: "动画表情",
    48: "位置",
    49: "文件/链接/卡片",
    50: "音视频通话",
    10000: "系统消息",
}


def _label_type(code: int) -> str:
    if code in TYPE_LABELS:
        return TYPE_LABELS[code]
    if isinstance(code, int) and code > 0xFFFF:
        base = code & 0xFFFFFFFF
        if base in TYPE_LABELS:
            return TYPE_LABELS[base]
        if (base & 0xFF) in TYPE_LABELS:
            return TYPE_LABELS[base & 0xFF]
    return str(code)


class ChatStore:
    def __init__(self, vault: KeyVault, mirror_dir: Optional[str] = None):
        self.vault = vault
        self.mirror_dir = mirror_dir or os.path.join(vault.data_dir, "mirror", vault.account_name)
        os.makedirs(self.mirror_dir, exist_ok=True)
        self._mirrors: Dict[str, str] = {}
        self._src_paths: Dict[str, str] = {}
        # 上次物化时源文件 (mtime, size)，监听轮询靠它判断要不要重解密
        self._src_meta: Dict[str, Tuple[float, int]] = {}

    def ensure_unlocked(self) -> dict:
        return self.vault.unlock_all()

    def _mirror_path(self, rel: str) -> str:
        safe = rel.replace("/", "__").replace("\\", "__")
        return os.path.join(self.mirror_dir, safe)

    def _resolve_src(self, rel: str) -> str:
        cached = self._src_paths.get(rel)
        if cached and os.path.exists(cached):
            return cached
        for r, path, _ in list_encrypted_dbs(self.vault.account_dir):
            self._src_paths[r] = path
        src = self._src_paths.get(rel)
        if not src:
            raise FileNotFoundError(rel)
        return src

    def _open_plain(self, rel: str, force: bool = False) -> sqlite3.Connection:
        if rel not in self.vault.keys:
            raise RuntimeError(f"库未解锁: {rel}")
        dst = self._mirror_path(rel)
        src = self._resolve_src(rel)
        try:
            src_mtime = os.path.getmtime(src)
            src_size = os.path.getsize(src)
        except OSError as exc:
            raise FileNotFoundError(rel) from exc
        meta = (src_mtime, src_size)
        need = True
        if not force and os.path.exists(dst) and os.path.getsize(dst) > 0:
            # 源 mtime/size 都没变 → 跳过整库重解密（监听热路径）
            if self._src_meta.get(rel) == meta:
                need = False
            else:
                try:
                    if os.path.getmtime(dst) >= src_mtime:
                        # 兼容旧镜像：mtime 已追上则记 meta，避免下轮再解
                        self._src_meta[rel] = meta
                        need = False
                except OSError:
                    need = True
        if need:
            cipher = PageCipher(self.vault.keys[rel])
            tmp = dst + ".tmp"
            cipher.materialize_db(src, tmp)
            os.replace(tmp, dst)
            self._src_meta[rel] = meta
        self._mirrors[rel] = dst
        conn = sqlite3.connect(dst)
        conn.row_factory = sqlite3.Row
        return conn

    def session_last_ts(self, username: str) -> int:
        """会话水位：SessionTable.last_timestamp，比扫消息库便宜。"""
        username = (username or "").strip()
        if not username:
            return 0
        try:
            conn = self._open_plain("session/session.db")
        except Exception:
            return 0
        try:
            row = conn.execute(
                "SELECT IFNULL(last_timestamp,0) AS ts FROM SessionTable WHERE username=? LIMIT 1",
                (username,),
            ).fetchone()
            return int(row["ts"] or 0) if row else 0
        except Exception:
            return 0
        finally:
            conn.close()

    def profile(self) -> dict:
        wxid = self.vault.wxid()
        nick = ""
        remark = ""
        try:
            conn = self._open_plain("contact/contact.db")
            try:
                row = conn.execute(
                    "SELECT username, nick_name, remark FROM contact WHERE username=? LIMIT 1",
                    (wxid,),
                ).fetchone()
                if row:
                    nick = row["nick_name"] or ""
                    remark = row["remark"] or ""
            finally:
                conn.close()
        except Exception:
            pass
        return {"username": wxid, "nick_name": nick, "remark": remark}

    def sessions(self, limit: int = 80) -> List[dict]:
        out: List[dict] = []
        try:
            conn = self._open_plain("session/session.db")
        except Exception:
            return out
        try:
            rows = conn.execute(
                "SELECT username, unread_count, summary, last_timestamp, "
                "last_msg_sender, last_sender_display_name "
                "FROM SessionTable WHERE IFNULL(is_hidden,0)=0 "
                "ORDER BY sort_timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
            for r in rows:
                username = r["username"] or ""
                out.append(
                    {
                        "username": username,
                        "title": self.display_name(username) or username,
                        "unread": int(r["unread_count"] or 0),
                        "summary": r["summary"] or "",
                        "last_timestamp": int(r["last_timestamp"] or 0),
                        "is_group": str(username).endswith("@chatroom"),
                    }
                )
        except Exception:
            pass
        finally:
            conn.close()
        return out

    def search_sessions(self, q: str, limit: int = 40) -> List[dict]:
        """按显示名 / username 模糊搜索会话，供配置台加入监听。"""
        needle = (q or "").strip().lower()
        if not needle:
            return []
        items = self.sessions(limit=max(200, limit * 5))
        hits = []
        for s in items:
            title = (s.get("title") or "").lower()
            username = (s.get("username") or "").lower()
            summary = (s.get("summary") or "").lower()
            if needle in title or needle in username or needle in summary:
                hits.append(s)
            if len(hits) >= limit:
                break
        return hits

    def display_name(self, username: str) -> str:
        if not username:
            return ""
        if username == "filehelper":
            return "文件传输助手"
        try:
            conn = self._open_plain("contact/contact.db")
        except Exception:
            return username
        try:
            row = conn.execute(
                "SELECT nick_name, remark FROM contact WHERE username=? LIMIT 1",
                (username,),
            ).fetchone()
            if row:
                return (row["remark"] or row["nick_name"] or username) or username
        except Exception:
            pass
        finally:
            conn.close()
        return username

    def _message_rels(self) -> List[str]:
        return [
            rel
            for rel, _, _ in list_encrypted_dbs(self.vault.account_dir)
            if rel.startswith("message/") and "message_" in rel and "fts" not in rel and "resource" not in rel
        ]

    def messages(self, username: str, limit: int = 40, force: bool = False) -> List[dict]:
        """按会话拉取最近消息（表名 Msg_<md5(username)>，跨分片合并）。"""
        table = _msg_table_name(username)
        collected: List[dict] = []
        for rel in self._message_rels():
            try:
                conn = self._open_plain(rel, force=force)
            except Exception:
                continue
            try:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
                    (table,),
                ).fetchone()
                if not exists:
                    continue
                info = {c[1] for c in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "local_type" not in info or "create_time" not in info:
                    continue
                content_col = (
                    "message_content"
                    if "message_content" in info
                    else ("content" if "content" in info else None)
                )
                if not content_col:
                    continue
                sql = (
                    f"SELECT local_id, local_type, create_time, {content_col} AS content, "
                    f"IFNULL(real_sender_id,0) AS real_sender_id, IFNULL(sort_seq,0) AS sort_seq "
                    f"FROM {table} ORDER BY sort_seq DESC LIMIT ?"
                )
                try:
                    rows = conn.execute(sql, (limit,)).fetchall()
                except Exception:
                    continue
                for r in rows:
                    content = r["content"]
                    if isinstance(content, bytes):
                        try:
                            content = content.decode("utf-8", errors="ignore")
                        except Exception:
                            content = f"[{_label_type(int(r['local_type'] or 0))}]"
                    collected.append(
                        {
                            "local_id": r["local_id"],
                            "type": _label_type(int(r["local_type"] or 0)),
                            "type_code": int(r["local_type"] or 0),
                            "create_time": int(r["create_time"] or 0),
                            "content": (content or "").strip(),
                            "sort_seq": int(r["sort_seq"] or 0),
                            "sender_id": int(r["real_sender_id"] or 0),
                            "shard": rel,
                        }
                    )
            finally:
                conn.close()

        collected.sort(key=lambda m: m["sort_seq"], reverse=True)
        return list(reversed(collected[:limit]))
