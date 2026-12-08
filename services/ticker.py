"""Faol sessiya uchun live taymer yangilash."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot

from config import settings
from db import get_active_session
from hub_live_sync import abandon_stuck_active_yuk
from services.load_service import refresh_group_status, refresh_personal_timers

log = logging.getLogger(__name__)


class TimerTicker:
    def __init__(self, bot: Bot):
        self.bot = bot
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        tick = settings()["timer_tick"]
        stale_checks = 0
        while not self._stop.is_set():
            try:
                stale_checks += 1
                # Har ~30 daqiqada eski qotib qolgan yukni avtomatik yopish
                if stale_checks >= max(1, int(1800 / max(tick, 1))):
                    stale_checks = 0
                    abandon_stuck_active_yuk(max_age_hours=6.0)

                session = get_active_session()
                if session and session.get("status") == "active":
                    sid = int(session["id"])
                    await refresh_group_status(self.bot, sid)
                    await refresh_personal_timers(self.bot, sid)
            except Exception as e:
                log.exception("ticker: %s", e)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=tick)
                break
            except asyncio.TimeoutError:
                continue
