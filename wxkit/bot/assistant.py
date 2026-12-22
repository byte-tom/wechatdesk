# -*- coding: utf-8 -*-
"""客服助手：监听 @我 后回复。"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Awaitable, Callable, Dict, List, Optional

from wxkit.bot.ai_config import AiConfigStore
from wxkit.bot import llm
from wxkit.bot.listener import MessagePoller, extract_at_question, looks_like_self
from wxkit.bot.watch import WatchStore

BroadcastFn = Callable[[dict], Awaitable[None]]


class CustomerAssistant:
    def __init__(
        self,
        *,
        data_dir: str,
        store_getter,
        guard,
        driver,
        watch: WatchStore,
        ai: AiConfigStore,
        broadcast: Optional[BroadcastFn] = None,
    ):
        self.data_dir = data_dir
        self._store_getter = store_getter
        self.guard = guard
        self.driver = driver
        self.watch = watch
        self.ai = ai
        self.broadcast = broadcast
        self._poller: Optional[MessagePoller] = None
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._last_reply_at: Dict[str, float] = {}
        self._send_lock = threading.Lock()
        self.running = False
        self._log_buffer: List[tuple] = []

    async def _emit(self, message: str, level: str = "info") -> None:
        if self.broadcast:
            try:
                await self.broadcast({"type": "log", "level": level, "message": message})
            except Exception:
                pass

    def _sync_log(self, message: str, level: str = "info") -> None:
        self._log_buffer.append((message, level))

    def _aliases(self, profile: dict) -> List[str]:
        names: List[str] = []
        for a in self.ai.my_aliases:
            if a and a not in names:
                names.append(a)
        nick = (profile.get("nick_name") or "").strip()
        if nick and nick not in names:
            names.append(nick)
        return names

    def _send_sync(self, peer: str, text: str, search_name: str) -> dict:
        with self._send_lock:
            return self.driver.type_and_send(peer, text, search_name=search_name)

    async def _handle_msg(self, peer: str, msg: dict, profile: dict) -> None:
        item = self.watch.get(peer)
        title = (item or {}).get("title") or peer
        if not item or not item.get("enabled"):
            await self._emit(f"[跳过] 不在启用监听：{peer}", "warn")
            return

        content = msg.get("content") or ""
        preview = content.replace("\n", "\\n")[:60]
        type_code = int(msg.get("type_code") or 0)
        await self._emit(
            f"[收到] {title} type={type_code}/{msg.get('type')} "
            f"seq={msg.get('sort_seq')} 「{preview}」"
        )

        if type_code not in (0, 1) and msg.get("type") not in ("文本", "1"):
            if (type_code & 0xFF) != 1:
                await self._emit(f"[跳过] 非文本消息 type={type_code}", "warn")
                return

        my_wxid = (profile.get("username") or "").strip()
        aliases = self._aliases(profile)
        if not aliases:
            await self._emit("[跳过] 未配置 @ 别名且资料无昵称", "warn")
            return

        if looks_like_self(content, my_wxid, aliases):
            await self._emit("[跳过] 判定为自己发出的消息", "warn")
            return

        question = extract_at_question(content, aliases)
        if question is None:
            await self._emit(
                f"[跳过] 未匹配 @别名（当前：{', '.join(aliases)}）",
                "warn",
            )
            return

        await self._emit(f"[命中@] {title} → 问题：「{question[:100]}」")

        now = time.time()
        cool = float(self.ai.cooldown_sec or 8.0)
        last = self._last_reply_at.get(peer, 0.0)
        remain = cool - (now - last)
        if remain > 0:
            await self._emit(f"[跳过] 冷却中，还需 {remain:.1f}s", "warn")
            return

        await self._emit("[护栏] 检查只读/自动回复/白名单/限频…")
        ok, reason = self.guard.check_send(peer, question, confirmed=False, auto=True)
        if not ok:
            await self._emit(f"[护栏] 拦截：{reason}", "warn")
            return
        await self._emit("[护栏] 通过")

        if not self.ai.api_key:
            await self._emit("[跳过] 未填写自己的 API Key", "error")
            return
        api_key = self.ai.api_key
        model = self.ai.model or "deepseek-chat"
        base_url = self.ai.base_url or "https://api.deepseek.com"
        await self._emit(
            f"[AI] 请求中 provider={self.ai.provider} model={model} "
            f"知识库={len(self.ai.knowledge or '')}字…"
        )

        system = llm.build_system_prompt(self.ai.persona, self.ai.knowledge)
        t_ai = time.time()
        try:
            answer = await asyncio.to_thread(
                llm.chat,
                api_key=api_key,
                model=model,
                base_url=base_url,
                system=system,
                user=question,
            )
        except Exception as exc:
            await self._emit(f"[AI] 失败：{exc}", "error")
            return

        answer = (answer or "").strip()
        if len(answer) > 1800:
            answer = answer[:1800] + "…"
        await self._emit(
            f"[AI] 完成 {int((time.time()-t_ai)*1000)}ms → 「{answer[:120]}」"
        )

        search_name = item.get("title") or peer
        await self._emit(f"[发送] 打开会话「{search_name}」并写入回复…")
        t_send = time.time()
        try:
            result = await asyncio.to_thread(self._send_sync, peer, answer, search_name)
        except Exception as exc:
            await self._emit(f"[发送] 异常：{exc}", "error")
            return

        path = result.get("path") or "-"
        if result.get("status") != "成功":
            await self._emit(
                f"[发送] 失败 path={path}：{result.get('message')}",
                "error",
            )
            return

        self.guard.mark_sent(peer, answer)
        self._last_reply_at[peer] = time.time()
        await self._emit(
            f"[完成] 已回复 -> {search_name} "
            f"({int((time.time()-t_send)*1000)}ms, path={path})"
        )

    async def _loop(self) -> None:
        self.running = True
        await self._emit("客服助手监听已启动（快轮询）")
        last_peers: List[str] = []
        profile_cache: dict = {}
        profile_at = 0.0
        inflight: set = set()
        while not self._stop.is_set():
            for message, level in self._log_buffer:
                await self._emit(message, level)
            self._log_buffer.clear()

            try:
                store = self._store_getter()
            except Exception as exc:
                await self._emit(f"store 不可用：{exc}", "warn")
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue

            if self._poller is None or getattr(self._poller, "store", None) is not store:
                self._poller = MessagePoller(store, poll_sec=0.4, log=self._sync_log)

            peers = self.watch.enabled_usernames()
            if peers != last_peers:
                self.guard.sync_whitelist(peers)
                titles = []
                for u in peers:
                    it = self.watch.get(u) or {}
                    titles.append(it.get("title") or u)
                await self._emit(
                    f"[监听] 名单更新 {len(peers)} 个："
                    + ("、".join(titles) if titles else "（空）")
                )
                last_peers = list(peers)

            if not peers:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=0.6)
                except asyncio.TimeoutError:
                    pass
                continue

            now = time.time()
            if not profile_cache or now - profile_at > 60:
                try:
                    profile_cache = store.profile() or {}
                    await self._emit(
                        f"[资料] 昵称={profile_cache.get('nick_name') or '-'} "
                        f"wxid={profile_cache.get('username') or '-'}"
                    )
                except Exception:
                    profile_cache = profile_cache or {}
                profile_at = now

            batch: List[tuple] = []

            def _on_msg(peer: str, msg: dict) -> None:
                batch.append((peer, msg))

            t0 = time.time()
            try:
                await asyncio.to_thread(self._poller.poll_once, peers, _on_msg)
            except Exception as exc:
                await self._emit(f"[轮询] 异常：{exc}", "error")
            poll_ms = int((time.time() - t0) * 1000)

            if batch:
                await self._emit(
                    f"[轮询] 发现 {len(batch)} 条新消息（耗时 {poll_ms}ms），开始处理"
                )

            # 回复走后台任务，不堵住下一轮监听
            for peer, msg in batch:
                key = f"{peer}:{msg.get('sort_seq')}:{msg.get('local_id')}"
                if key in inflight:
                    await self._emit(f"[跳过] 仍在处理中 seq={msg.get('sort_seq')}", "warn")
                    continue
                inflight.add(key)

                async def _run(p=peer, m=msg, k=key) -> None:
                    try:
                        await self._handle_msg(p, m, profile_cache)
                    except Exception as exc:
                        await self._emit(f"[错误] 处理失败：{exc}", "error")
                    finally:
                        inflight.discard(k)

                asyncio.create_task(_run())

            if batch and poll_ms > 800:
                await self._emit(f"[轮询] 偏慢 {poll_ms}ms", "warn")

            idle = 0.35 if not batch else 0.15
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=idle)
            except asyncio.TimeoutError:
                pass

        self.running = False
        await self._emit("客服助手监听已停止", "warn")

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._task and not self._task.done():
            return
        self._stop = asyncio.Event()
        self.running = True
        if self._poller:
            self._poller.reset_boot()
        self._task = loop.create_task(self._loop())

    async def stop_async(self) -> None:
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except Exception:
                self._task.cancel()
            self._task = None

    def status(self) -> dict:
        enabled = len(self.watch.enabled_usernames())
        return {
            "running": self.running,
            "watched": enabled,
            "api_key_set": bool(self.ai.api_key),
        }
