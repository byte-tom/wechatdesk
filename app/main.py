# -*- coding: utf-8 -*-
"""wechatdesk 本地客服配置台。"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from wxkit.bot import AiConfigStore, CustomerAssistant, WatchStore
from wxkit.db.store import ChatStore
from wxkit.gui import DeskDriver
from wxkit.keys.vault import KeyVault
from wxkit.runtime import app_root, resource_root
from wxkit.safety.guard import SafetyGuard

ROOT = app_root()
DATA = ROOT / "data"
WEB = resource_root() / "web"
DATA.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="wechatdesk", version="0.4.0")
_guard = SafetyGuard(str(DATA))
_watch = WatchStore(str(DATA))
_ai = AiConfigStore(str(DATA))
_vault: Optional[KeyVault] = None
_store: Optional[ChatStore] = None
_driver = DeskDriver()
_ws_clients: Set[WebSocket] = set()
_boot_error: Optional[str] = None
_last_unlock: Dict[str, str] = {}
_assistant: Optional[CustomerAssistant] = None


class WatchUpsert(BaseModel):
    username: str
    title: str = ""
    enabled: bool = True


class AiPut(BaseModel):
    provider: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    base_url: Optional[str] = None
    persona: Optional[str] = None
    knowledge: Optional[str] = None
    my_aliases: Optional[List[str]] = None


async def _broadcast(event: dict) -> None:
    dead = []
    for ws in list(_ws_clients):
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _ws_clients.discard(ws)


def _ensure_store() -> ChatStore:
    global _vault, _store, _boot_error
    if _store is not None:
        return _store
    try:
        _vault = KeyVault(str(DATA), scan_seconds=60.0)
        _store = ChatStore(_vault)
        _boot_error = None
        return _store
    except Exception as exc:
        _boot_error = str(exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _ensure_ready_store() -> ChatStore:
    store = _ensure_store()
    need = ("session/session.db", "contact/contact.db")
    if _vault is None or any(rel not in _vault.keys for rel in need):
        store.ensure_unlocked()
    if _vault is None or "session/session.db" not in _vault.keys:
        raise HTTPException(status_code=503, detail="还没读到微信会话，请确认微信 4.x 已登录后再搜索")
    return store


def _sync_watch_whitelist() -> None:
    _guard.sync_whitelist(_watch.enabled_usernames())


def _get_assistant() -> CustomerAssistant:
    global _assistant
    if _assistant is None:
        _assistant = CustomerAssistant(
            data_dir=str(DATA),
            store_getter=_ensure_store,
            guard=_guard,
            driver=_driver,
            watch=_watch,
            ai=_ai,
            broadcast=_broadcast,
        )
    return _assistant


@app.on_event("startup")
async def _startup() -> None:
    global _vault, _store, _boot_error, _last_unlock
    try:
        _vault = KeyVault(str(DATA), scan_seconds=90.0)
        _store = ChatStore(_vault)
        cached_ok = 0
        for rel, path, _ in __import__(
            "wxkit.keys.paths", fromlist=["list_encrypted_dbs"]
        ).list_encrypted_dbs(_vault.account_dir):
            if rel in _vault.keys:
                cached_ok += 1
        _last_unlock = {"cached_keys": str(cached_ok)}
        _boot_error = None
    except Exception as exc:
        _boot_error = str(exc)
    _sync_watch_whitelist()
    # 启动不自动开听，等用户点「开始接待」


@app.on_event("shutdown")
async def _shutdown() -> None:
    if _assistant is not None:
        await _assistant.stop_async()


@app.get("/api/status")
def api_status() -> dict:
    base = {
        "ok": _boot_error is None,
        "error": _boot_error,
        "watch": _watch.snapshot(),
        "ai": _ai.snapshot(),
        "assistant": _get_assistant().status(),
        "ts": time.time(),
    }
    if _vault is None or _store is None:
        return base
    try:
        profile = _store.profile()
        base["profile"] = {
            "username": profile.get("username"),
            "nick_name": profile.get("nick_name"),
        }
    except Exception as exc:
        base["error"] = str(exc)
        base["ok"] = False
    return base


@app.post("/api/unlock")
def api_unlock() -> dict:
    store = _ensure_store()
    global _last_unlock
    _last_unlock = store.ensure_unlocked()
    return {"unlock": _last_unlock}


@app.get("/api/sessions/search")
def api_sessions_search(q: str = "", limit: int = 40) -> dict:
    store = _ensure_ready_store()
    return {"items": store.search_sessions(q, limit=limit)}


@app.get("/api/watch")
def api_watch_get() -> dict:
    return _watch.snapshot()


@app.post("/api/watch/upsert")
async def api_watch_upsert(body: WatchUpsert) -> dict:
    snap = _watch.upsert(body.username, body.title, body.enabled)
    _sync_watch_whitelist()
    await _broadcast({"type": "watch", "data": snap})
    return snap


@app.post("/api/watch/remove")
async def api_watch_remove(body: WatchUpsert) -> dict:
    snap = _watch.remove(body.username)
    _sync_watch_whitelist()
    await _broadcast({"type": "watch", "data": snap})
    return snap


@app.get("/api/ai")
def api_ai_get() -> dict:
    return _ai.snapshot()


@app.put("/api/ai")
async def api_ai_put(body: AiPut) -> dict:
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    snap = _ai.update(**data)
    await _broadcast({"type": "ai", "data": snap})
    return snap


@app.post("/api/reception/start")
async def api_reception_start() -> dict:
    """一键开始接待：解锁库 + 开自动回复 + 启动监听。"""
    try:
        store = _ensure_store()
        global _last_unlock
        _last_unlock = store.ensure_unlocked()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"解锁失败：{exc}") from exc

    if not _watch.enabled_usernames():
        raise HTTPException(status_code=400, detail="请先搜索并加入至少一个监听会话")
    if not _ai.api_key:
        raise HTTPException(status_code=400, detail="请先填写并保存自己的 API Key")

    _guard.update(read_only=False, allow_auto_reply=True)
    _sync_watch_whitelist()

    # 若资料有昵称且别名为空，自动写入
    try:
        profile = store.profile() or {}
        nick = (profile.get("nick_name") or "").strip()
        if nick and not _ai.my_aliases:
            _ai.update(my_aliases=[nick])
    except Exception:
        pass

    loop = asyncio.get_running_loop()
    asst = _get_assistant()
    if asst.running:
        await asst.stop_async()
    asst.start(loop)
    await _broadcast({"type": "log", "level": "info", "message": "已开始接待"})
    await _broadcast({"type": "assistant", "data": asst.status()})
    return {
        "assistant": asst.status(),
        "safety": _guard.snapshot(),
    }


@app.post("/api/reception/stop")
async def api_reception_stop() -> dict:
    await _get_assistant().stop_async()
    await _broadcast({"type": "log", "level": "warn", "message": "已暂停接待"})
    await _broadcast({"type": "assistant", "data": _get_assistant().status()})
    return {"assistant": _get_assistant().status()}


@app.post("/api/assistant/start")
async def api_assistant_start() -> dict:
    return await api_reception_start()


@app.post("/api/assistant/stop")
async def api_assistant_stop() -> dict:
    return await api_reception_stop()


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket) -> None:
    await ws.accept()
    _ws_clients.add(ws)
    await ws.send_json({"type": "hello", "message": "wechatdesk ready"})
    try:
        while True:
            raw = await ws.receive_text()
            if raw == "ping":
                await ws.send_json({"type": "pong", "ts": time.time()})
    except WebSocketDisconnect:
        pass
    finally:
        _ws_clients.discard(ws)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=str(WEB)), name="static")
