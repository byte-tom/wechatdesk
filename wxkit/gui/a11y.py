# -*- coding: utf-8 -*-
"""Qt 无障碍 gate 热激活（自研扫描 + 写 1 字节，不注入代码）。"""

from __future__ import annotations

import ctypes
import json
import os
import re
import struct
from ctypes import wintypes
from typing import Dict, List, Optional, Tuple

_SPI_GETSCREENREADER = 0x1046
_SPI_SETSCREENREADER = 0x1047
_SPIF_SENDCHANGE = 0x02
_PROCESS_VM_OPERATION = 0x0008
_PROCESS_VM_READ = 0x0010
_PROCESS_VM_WRITE = 0x0020
_PROCESS_QUERY = 0x0400
_TH32CS_SNAPMODULE = 0x00000008
_TH32CS_SNAPMODULE32 = 0x00000010

_GATE_STR = b"qt.accessibility.core"
# cmp byte ptr [rip+disp], 0 ; je ...
_GATE_RE = re.compile(
    rb"\x48\x85\xc9\x0f\x84....\x80\x3d(?P<disp>.{4})\x00\x0f\x84",
    re.DOTALL,
)

_CACHE = os.path.join(os.path.expanduser("~"), ".wechatdesk", "gate_cache.json")
_OLD_CACHE = os.path.join(os.path.expanduser("~"), ".wxdesk", "gate_cache.json")

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)


class _MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", ctypes.c_wchar * 256),
        ("szExePath", ctypes.c_wchar * 260),
    ]


_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MODULEENTRY32W)]
_k32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MODULEENTRY32W)]


def _set_screen_reader(on: bool) -> bool:
    flag = wintypes.BOOL()
    if on:
        _user32.SystemParametersInfoW(_SPI_SETSCREENREADER, 0, ctypes.c_void_p(1), _SPIF_SENDCHANGE)
    _user32.SystemParametersInfoW(_SPI_GETSCREENREADER, 0, ctypes.byref(flag), 0)
    return bool(flag.value)


def _weixin_modules(pid: int) -> List[Tuple[int, int, str]]:
    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPMODULE | _TH32CS_SNAPMODULE32, pid)
    if snap in (0, -1, ctypes.c_void_p(-1).value):
        return []
    out = []
    try:
        me = _MODULEENTRY32W()
        me.dwSize = ctypes.sizeof(_MODULEENTRY32W)
        if not _k32.Module32FirstW(snap, ctypes.byref(me)):
            return []
        while True:
            name = (me.szModule or "").lower()
            if "weixin.dll" in name or name == "weixin.dll":
                out.append((int(me.modBaseAddr or 0), int(me.modBaseSize or 0), me.szExePath))
            if not _k32.Module32NextW(snap, ctypes.byref(me)):
                break
    finally:
        _k32.CloseHandle(snap)
    return out


def _dll_id(path: str) -> str:
    try:
        st = os.stat(path)
        ver = os.path.basename(os.path.dirname(path))
        return f"{ver}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        return path


def _cache_read_path() -> str:
    if os.path.exists(_CACHE):
        return _CACHE
    if os.path.exists(_OLD_CACHE):
        return _OLD_CACHE
    return _CACHE


def _load_cache() -> Dict[str, int]:
    try:
        obj = json.loads(open(_cache_read_path(), "r", encoding="utf-8").read())
        return {k: int(v["rva"]) for k, v in obj.items() if isinstance(v, dict) and "rva" in v}
    except Exception:
        return {}


def _save_cache(identity: str, rva: int) -> None:
    data = {}
    try:
        path = _cache_read_path()
        if os.path.exists(path):
            data = json.loads(open(path, "r", encoding="utf-8").read())
    except Exception:
        data = {}
    data[identity] = {"rva": rva}
    os.makedirs(os.path.dirname(_CACHE), exist_ok=True)
    tmp = _CACHE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, _CACHE)


def _file_offset_to_rva(pe: bytes, file_off: int) -> Optional[int]:
    if pe[:2] != b"MZ":
        return None
    e_lfanew = struct.unpack_from("<I", pe, 0x3C)[0]
    if pe[e_lfanew : e_lfanew + 4] != b"PE\0\0":
        return None
    coff = e_lfanew + 4
    nsec = struct.unpack_from("<H", pe, coff + 2)[0]
    opt_size = struct.unpack_from("<H", pe, coff + 16)[0]
    sec0 = coff + 20 + opt_size
    for i in range(nsec):
        off = sec0 + i * 40
        vsize, va, raw_size, raw_ptr = struct.unpack_from("<IIII", pe, off + 8)
        if raw_ptr <= file_off < raw_ptr + max(raw_size, vsize):
            return va + (file_off - raw_ptr)
    return None


def _scan_gate_rva(dll_path: str) -> Optional[int]:
    try:
        data = open(dll_path, "rb").read()
    except OSError:
        return None
    for m in _GATE_RE.finditer(data):
        local = m.group(0)
        i80 = local.find(b"\x80\x3d")
        if i80 < 0:
            continue
        instr_file = m.start() + i80
        disp = struct.unpack_from("<i", m.group("disp"))[0]
        next_rva = _file_offset_to_rva(data, instr_file + 7)
        if next_rva is None:
            continue
        return (next_rva + disp) & 0xFFFFFFFF
    # 本机 4.2.1.x 曾实测可用的兜底 RVA（扫描失败时）
    return 0x0BB70C08


def _write_gate(pid: int, dll_base: int, rva: int) -> bool:
    h = _k32.OpenProcess(
        _PROCESS_VM_OPERATION | _PROCESS_VM_READ | _PROCESS_VM_WRITE | _PROCESS_QUERY,
        False,
        pid,
    )
    if not h:
        return False
    try:
        addr = dll_base + rva
        old = ctypes.create_string_buffer(1)
        br = ctypes.c_size_t(0)
        if not _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), old, 1, ctypes.byref(br)):
            return False
        one = b"\x01"
        bw = ctypes.c_size_t(0)
        if not _k32.WriteProcessMemory(h, ctypes.c_void_p(addr), one, 1, ctypes.byref(bw)):
            return False
        return True
    finally:
        _k32.CloseHandle(h)


def wake_mmui(pid: Optional[int] = None) -> dict:
    """尝试热激活 mmui 树。返回诊断信息。"""
    import psutil

    pids = []
    if pid:
        pids = [pid]
    else:
        for p in psutil.process_iter(["pid", "name"]):
            if (p.info.get("name") or "").lower() == "weixin.exe":
                pids.append(int(p.info["pid"]))
    reader = _set_screen_reader(True)
    result = {"screen_reader": reader, "wrote": False, "rva": None, "pid": None}
    cache = _load_cache()
    for p in pids:
        mods = _weixin_modules(p)
        if not mods:
            continue
        base, size, path = mods[0]
        identity = _dll_id(path)
        rva = cache.get(identity)
        if rva is None:
            rva = _scan_gate_rva(path)
            if rva is not None:
                _save_cache(identity, rva)
        if rva is None:
            continue
        if _write_gate(p, base, rva):
            result.update({"wrote": True, "rva": hex(rva), "pid": p, "dll": path})
            return result
    return result
