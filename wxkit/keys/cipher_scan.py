# -*- coding: utf-8 -*-
"""
自研进程取钥（思路参考 WCDB Config.Cipher 内存收割，代码结构独立）。

流程概要：
1. 定位公开配置名 ``com.Tencent.WCDB.Config.Cipher``；
2. 反查「地址 + 长度」引用节点；
3. 跟随配置对象取出混淆缓冲区；
4. 用滚动异或还原后提取 ``x'hex'`` 字面量；
5. 以页 1 HMAC 校验绑定到各库。
"""

from __future__ import annotations

import ctypes
import re
import struct
import time
from ctypes import wintypes
from typing import Dict, List, Optional, Set, Tuple

from wxkit.crypto.page_cipher import PAGE_BYTES, try_key_on_page1

_CIPHER_TAG = b"com.Tencent.WCDB.Config.Cipher"
# 配置缓冲区混淆表（公开逆向结论：对 Cipher 配置 blob 做滚动异或后出现 SQL hex 字面量）
_STREAM = bytes.fromhex(
    "d2c7442458020000004889442450488b"
    "450048844c2448488944254048584c24"
)
_SQL_HEX = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")

_PROCESS_VM_READ = 0x0010
_PROCESS_QUERY = 0x0400
_MEM_COMMIT = 0x1000
_PAGE_GUARD = 0x100
# PAGE_READONLY|READWRITE|WRITECOPY|EXECUTE_READ|EXECUTE_READWRITE|EXECUTE_WRITECOPY
_PROT = 0xE6


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("pad1", wintypes.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("pad2", wintypes.DWORD),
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


def list_weixin_pids() -> List[int]:
    try:
        import psutil
    except ImportError:
        return []
    out = []
    for p in psutil.process_iter(["pid", "name"]):
        name = (p.info.get("name") or "").lower()
        if name in ("weixin.exe", "wechat.exe"):
            out.append(int(p.info["pid"]))
    return out


def _rpm(h, addr: int, n: int) -> Optional[bytes]:
    if not addr or n <= 0 or n > 0x10000000:
        return None
    buf = ctypes.create_string_buffer(n)
    got = ctypes.c_size_t(0)
    if not _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, n, ctypes.byref(got)):
        return None
    if got.value <= 0:
        return None
    return buf.raw[: got.value]


def _looks_like_key(blob: bytes) -> bool:
    return len(blob) == 32 and len(set(blob)) >= 15 and blob not in {b"\x00" * 32, b"\xff" * 32}


def _scan_needle(h, needle: bytes) -> List[int]:
    hits: List[int] = []
    addr = 0
    while True:
        mbi = _MBI()
        if not _k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            break
        size = int(mbi.RegionSize or 0)
        base = int(mbi.BaseAddress or 0)
        if (
            mbi.State == _MEM_COMMIT
            and (mbi.Protect & 0xFF) & _PROT
            and not (mbi.Protect & _PAGE_GUARD)
            and 0 < size < 0x10000000
        ):
            blob = _rpm(h, base, size)
            if blob:
                start = 0
                while True:
                    i = blob.find(needle, start)
                    if i < 0:
                        break
                    hits.append(base + i)
                    start = i + 1
        nxt = base + size
        if nxt <= addr:
            break
        addr = nxt
    return hits


def _unveil(blob: bytes) -> bytes:
    return bytes(b ^ _STREAM[i % len(_STREAM)] for i, b in enumerate(blob))


def _candidates_from_blob(blob: bytes) -> Set[Tuple[bytes, Optional[bytes]]]:
    out: Set[Tuple[bytes, Optional[bytes]]] = set()
    plain = _unveil(blob)
    for m in _SQL_HEX.finditer(plain):
        run = m.group(1).decode("ascii", errors="ignore").lower()
        starts = [0]
        if len(run) > 96:
            starts += list(range(0, len(run) - 63, 32))
            starts.append(len(run) - 64)
        for s in dict.fromkeys(starts):
            if s + 64 > len(run):
                continue
            try:
                key = bytes.fromhex(run[s : s + 64])
            except ValueError:
                continue
            if not _looks_like_key(key):
                continue
            salt = None
            if s + 96 <= len(run):
                try:
                    salt = bytes.fromhex(run[s + 64 : s + 96])
                except ValueError:
                    salt = None
            out.add((key, salt))
    return out


def harvest_key_pairs(deadline: float) -> Set[Tuple[bytes, Optional[bytes]]]:
    """从所有 Weixin 进程收割 (key32, optional_salt)。"""
    bag: Set[Tuple[bytes, Optional[bytes]]] = set()
    seen_key: Set[bytes] = set()
    for pid in list_weixin_pids():
        if time.time() > deadline:
            break
        h = _k32.OpenProcess(_PROCESS_VM_READ | _PROCESS_QUERY, False, pid)
        if not h:
            continue
        try:
            tags = _scan_needle(h, _CIPHER_TAG)
            if not tags:
                continue
            tag_set = set(tags)
            for tag in tags:
                if time.time() > deadline:
                    break
                pair = struct.pack("<Q", tag) + struct.pack("<Q", len(_CIPHER_TAG))
                for ref in _scan_needle(h, pair):
                    node = _rpm(h, ref - 0x10, 0x50)
                    if not node or len(node) < 0x40:
                        continue
                    if struct.unpack_from("<Q", node, 0x10)[0] not in tag_set:
                        continue
                    if struct.unpack_from("<Q", node, 0x18)[0] != len(_CIPHER_TAG):
                        continue
                    cfg = struct.unpack_from("<Q", node, 0x28)[0]
                    if not (0x10000 <= cfg < 0x800000000000):
                        continue
                    # 多组偏移探测（主路径 + 邻近兜底）
                    for add in (0x88, 0x80, 0x90, 0xA0, 0x78, 0x70):
                        desc = _rpm(h, cfg + add, 0x28)
                        if not desc or len(desc) < 0x18:
                            continue
                        data_ptr = struct.unpack_from("<Q", desc, 0x8)[0]
                        data_len = struct.unpack_from("<Q", desc, 0x10)[0]
                        if not (0 < data_len <= 1024 and 0x10000 <= data_ptr < 0x800000000000):
                            continue
                        raw = _rpm(h, data_ptr, int(data_len))
                        if not raw or len(raw) != data_len:
                            continue
                        for key, salt in _candidates_from_blob(raw):
                            if key in seen_key:
                                continue
                            seen_key.add(key)
                            bag.add((key, salt))
        finally:
            _k32.CloseHandle(h)
    return bag


def match_keys_to_dbs(
    page1_map: Dict[str, bytes],
    scan_seconds: float = 120.0,
) -> Dict[str, bytes]:
    deadline = time.time() + scan_seconds
    pairs = harvest_key_pairs(deadline)
    if not pairs:
        return {}
    found: Dict[str, bytes] = {}
    pending = dict(page1_map)
    for key, salt in pairs:
        if not pending:
            break
        for rel in list(pending.keys()):
            page1 = pending[rel]
            # 先标准 32 字节（文件头 salt）
            hit = try_key_on_page1(key, page1)
            if hit:
                found[rel] = hit
                pending.pop(rel, None)
                continue
            if salt:
                hit2 = try_key_on_page1(key + salt, page1)
                if hit2:
                    found[rel] = hit2
                    pending.pop(rel, None)
    return found
