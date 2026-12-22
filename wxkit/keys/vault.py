# -*- coding: utf-8 -*-
"""密钥保险库：单次只读扫描 Weixin 进程，批量用页 1 HMAC 验钥。"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import struct
import time
from ctypes import wintypes
from typing import Dict, List, Optional, Set, Tuple

from wxkit.crypto.page_cipher import PAGE_BYTES, try_key_on_page1
from wxkit.keys.paths import discover_account_homes, list_encrypted_dbs

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000
PAGE_GUARD = 0x100
_READABLE = 0x02 | 0x04 | 0x08 | 0x20 | 0x40 | 0x80


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("__a1", wintypes.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("__a2", wintypes.DWORD),
    ]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.VirtualQueryEx.restype = ctypes.c_size_t
_k32.VirtualQueryEx.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_MBI), ctypes.c_size_t
]
_k32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


def _weixin_pids() -> List[int]:
    try:
        import psutil
    except ImportError:
        return []
    pids = []
    for p in psutil.process_iter(["pid", "name"]):
        name = (p.info.get("name") or "").lower()
        if name in ("weixin.exe", "wechat.exe"):
            pids.append(int(p.info["pid"]))
    return pids


def _read_mem(h, addr: int, n: int) -> Optional[bytes]:
    buf = ctypes.create_string_buffer(n)
    br = ctypes.c_size_t(0)
    ok = _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, n, ctypes.byref(br))
    if not ok or br.value != n:
        return None
    return buf.raw


def _iter_regions(h) -> List[Tuple[int, int]]:
    regions = []
    addr = 0
    while addr < 0x00007FFFFFFFFFFF:
        mbi = _MBI()
        got = _k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
        if not got:
            break
        size = int(mbi.RegionSize or 0)
        base = int(mbi.BaseAddress or 0)
        if (
            mbi.State == MEM_COMMIT
            and 0 < size < 32 * 1024 * 1024
            and (mbi.Protect & 0xFF) & _READABLE
            and not (mbi.Protect & PAGE_GUARD)
        ):
            regions.append((base, size))
        nxt = base + size
        if nxt <= addr:
            break
        addr = nxt
    return regions


def _dpapi_protect(raw: bytes) -> bytes:
    try:
        import win32crypt

        blob = win32crypt.CryptProtectData(raw, "wechatdesk-vault", None, None, None, 0)
        return b"wechatdesk1:" + base64.b64encode(blob)
    except Exception:
        return raw


def _dpapi_unprotect(raw: bytes) -> bytes:
    prefix = b""
    if raw.startswith(b"wechatdesk1:"):
        prefix = b"wechatdesk1:"
    elif raw.startswith(b"wxdesk1:"):
        prefix = b"wxdesk1:"
    else:
        return raw
    try:
        import win32crypt

        blob = base64.b64decode(raw[len(prefix) :])
        return win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1]
    except Exception:
        return raw


def re_sub_suffix(account: str) -> str:
    return re.sub(r"_[0-9a-fA-F]{4}$", "", account)


def _harvest_candidates(blob: bytes, needles: List[bytes]) -> Set[bytes]:
    """在内存块里围绕锚点收割 32/48 字节候选（自有启发式，非移植常量）。"""
    out: Set[bytes] = set()
    hit_idx: List[int] = []
    for needle in needles:
        start = 0
        while True:
            i = blob.find(needle, start)
            if i < 0:
                break
            hit_idx.append(i)
            start = i + 1
    # 通用字符串锚点
    for marker in (
        b"WCDB",
        b"Cipher",
        b"sqlcipher",
        b"db_storage",
        b"SQLite",
        b"message_",
        b"contact",
    ):
        start = 0
        while True:
            i = blob.find(marker, start)
            if i < 0:
                break
            hit_idx.append(i)
            start = i + max(1, len(marker))

    for idx in hit_idx:
        lo = max(0, idx - 1024)
        hi = min(len(blob), idx + 1024)
        window = blob[lo:hi]
        for pos in range(0, max(0, len(window) - 31), 8):
            out.add(window[pos : pos + 32])
            if pos + 48 <= len(window):
                out.add(window[pos : pos + 48])
        # ASCII hex 64
        for j in range(0, max(0, len(window) - 63), 2):
            chunk = window[j : j + 64]
            if all(48 <= c <= 57 or 97 <= c <= 102 or 65 <= c <= 70 for c in chunk):
                try:
                    out.add(bytes.fromhex(chunk.decode("ascii")))
                except Exception:
                    pass
    return out


def _scan_process_for_keys(
    page1_map: Dict[str, bytes],
    deadline: float,
) -> Dict[str, bytes]:
    """单次扫进程：收集候选 → 对尚未解锁的 page1 验 HMAC。"""
    found: Dict[str, bytes] = {}
    pending = dict(page1_map)
    if not pending:
        return found

    salts = {rel: p[:16] for rel, p in pending.items()}
    needles = list({s for s in salts.values()})
    pids = _weixin_pids()
    if not pids:
        return found

    for pid in pids:
        if time.time() > deadline or not pending:
            break
        h = _k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            continue
        try:
            for base, size in _iter_regions(h):
                if time.time() > deadline or not pending:
                    break
                # 分块读，避免超大分配
                chunk = min(size, 1 * 1024 * 1024)
                off = 0
                while off < size and pending and time.time() <= deadline:
                    n = min(chunk, size - off)
                    blob = _read_mem(h, base + off, n)
                    off += n
                    if not blob:
                        continue
                    cands = _harvest_candidates(blob, needles)
                    if not cands:
                        continue
                    # 先对还缺的库验
                    for rel in list(pending.keys()):
                        page1 = pending[rel]
                        for cand in cands:
                            hit = try_key_on_page1(cand, page1)
                            if hit:
                                found[rel] = hit
                                pending.pop(rel, None)
                                break
        finally:
            _k32.CloseHandle(h)
    return found


class KeyVault:
    """管理账号下各库密钥：缓存优先，否则单次进程扫描。"""

    def __init__(self, data_dir: str, account_dir: Optional[str] = None, scan_seconds: float = 90.0):
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)
        homes = discover_account_homes()
        if account_dir:
            self.account_dir = account_dir
        elif homes:
            self.account_dir = homes[0]
        else:
            raise RuntimeError("未找到微信账号数据目录（db_storage）")
        self.account_name = os.path.basename(self.account_dir)
        self.scan_seconds = scan_seconds
        self.cache_path = os.path.join(data_dir, f"vault_{self.account_name}.json")
        self.keys: Dict[str, bytes] = {}
        self._load_cache()

    def wxid(self) -> str:
        return re_sub_suffix(self.account_name)

    def status(self) -> dict:
        dbs = list_encrypted_dbs(self.account_dir)
        unlocked = sum(1 for rel, _, _ in dbs if rel in self.keys)
        return {
            "account_dir": self.account_dir,
            "account": self.account_name,
            "wxid": self.wxid(),
            "db_total": len(dbs),
            "db_unlocked": unlocked,
            "weixin_pids": _weixin_pids(),
        }

    def _load_cache(self) -> None:
        if not os.path.exists(self.cache_path):
            return
        try:
            raw = open(self.cache_path, "rb").read()
            text = _dpapi_unprotect(raw).decode("utf-8")
            obj = json.loads(text)
            for rel, hex_key in (obj.get("keys") or {}).items():
                self.keys[rel] = bytes.fromhex(hex_key)
        except Exception:
            self.keys = {}

    def _save_cache(self) -> None:
        payload = {
            "account": self.account_name,
            "keys": {k: v.hex() for k, v in self.keys.items()},
        }
        blob = _dpapi_protect(json.dumps(payload).encode("utf-8"))
        with open(self.cache_path, "wb") as f:
            f.write(blob)

    def import_seed_file(self, seed_path: Optional[str] = None) -> Dict[str, str]:
        """从 data/keys_seed.json 导入十六进制密钥（仅文件导入，不依赖第三方库）。

        格式::
            {"contact/contact.db": "<64 hex>", "session/session.db": "..."}
        """
        path = seed_path or os.path.join(self.data_dir, "keys_seed.json")
        report: Dict[str, str] = {}
        if not os.path.exists(path):
            return {"_error": "missing_seed_file"}
        try:
            obj = json.loads(open(path, "r", encoding="utf-8").read())
        except Exception as exc:
            return {"_error": str(exc)}
        if not isinstance(obj, dict):
            return {"_error": "seed_not_object"}
        dbs = {rel: p for rel, p, _ in list_encrypted_dbs(self.account_dir)}
        for rel, hex_key in obj.items():
            if rel.startswith("_"):
                continue
            if rel not in dbs:
                report[rel] = "unknown_db"
                continue
            try:
                raw = bytes.fromhex(str(hex_key).strip())
            except ValueError:
                report[rel] = "bad_hex"
                continue
            try:
                with open(dbs[rel], "rb") as f:
                    page1 = f.read(PAGE_BYTES)
            except OSError:
                report[rel] = "failed"
                continue
            hit = try_key_on_page1(raw, page1)
            if hit:
                self.keys[rel] = hit
                report[rel] = "seeded"
            else:
                report[rel] = "hmac_fail"
        if any(v == "seeded" for v in report.values()):
            self._save_cache()
        return report

    def unlock_all(self, progress=None) -> Dict[str, str]:
        report: Dict[str, str] = {}
        dbs = list_encrypted_dbs(self.account_dir)
        page1_map: Dict[str, bytes] = {}

        # 0) 可选种子文件
        seed_rep = self.import_seed_file()
        if seed_rep and "_error" not in seed_rep:
            for rel, st in seed_rep.items():
                if st == "seeded":
                    report[rel] = "seeded"

        # 1) 校验缓存
        for rel, path, _ in dbs:
            try:
                with open(path, "rb") as f:
                    page1 = f.read(PAGE_BYTES)
            except OSError:
                report[rel] = "failed"
                continue
            if len(page1) < PAGE_BYTES:
                report[rel] = "failed"
                continue
            cached = self.keys.get(rel)
            if cached and try_key_on_page1(cached, page1):
                report[rel] = "cached"
                continue
            self.keys.pop(rel, None)
            page1_map[rel] = page1
            report[rel] = "pending"

        # 2) WCDB Cipher 配置收割 + HMAC 绑定
        if page1_map:
            from wxkit.keys.cipher_scan import match_keys_to_dbs

            scanned = match_keys_to_dbs(page1_map, scan_seconds=self.scan_seconds)
            for rel, key in scanned.items():
                self.keys[rel] = key
                report[rel] = "scanned"
                if progress:
                    progress(rel, "scanned")
            for rel in page1_map:
                if rel not in scanned:
                    report[rel] = "failed"
                    if progress:
                        progress(rel, "failed")

        self._save_cache()
        return report
