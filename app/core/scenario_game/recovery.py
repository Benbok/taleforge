"""Background deadline sweeping and crash recovery for scenario sessions."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.scenario_game.turns import (
    PHASE_DECIDING,
    PHASE_RESOLVING,
    TIMED_PHASES,
    advance_due_round,
    current_round,
)
from app.db.models import ScenarioRound, ScenarioSession, as_utc, now
from app.rules.dice import Dice

log = logging.getLogger(__name__)


async def due_campaign_ids(session: AsyncSession, *, now_fn: Callable[[], datetime] = now) -> list[str]:
    """Find active scenario campaigns with expired timers or interrupted deciding/resolving rounds."""
    current_time = as_utc(now_fn())
    rows = await session.execute(
        select(ScenarioSession.campaign_id)
        .join(
            ScenarioRound,
            (ScenarioRound.session_id == ScenarioSession.id)
            & (ScenarioRound.round_number == ScenarioSession.current_round_number),
        )
        .where(
            ScenarioSession.status == "active",
            (
                (ScenarioRound.phase.in_(TIMED_PHASES) & (ScenarioRound.deadline_at <= current_time))
                | ScenarioRound.phase.in_((PHASE_DECIDING, PHASE_RESOLVING))
            ),
        )
    )
    return list(rows.scalars().all())


async def process_due_campaign(
    maker: async_sessionmaker[AsyncSession],
    campaign_id: str,
    *,
    now_fn: Callable[[], datetime] = now,
    rng: random.Random | None = None,
    dice_factory: Callable[[], Dice] = Dice,
    master_driver: Callable[[str], Awaitable[None]] | None = None,
    on_state_changed: Callable[[str], Awaitable[None]] | None = None,
) -> str | None:
    """Advance an expired timed round and/or drive an interrupted deciding/resolving round."""
    advanced_phase: str | None = None
    needs_master = False

    async with maker() as session:
        round_row = await advance_due_round(
            session,
            campaign_id,
            now_fn=now_fn,
            rng=rng,
            dice=dice_factory(),
        )
        if round_row is not None:
            advanced_phase = round_row.phase
            needs_master = round_row.phase in (PHASE_DECIDING, PHASE_RESOLVING)
            await session.commit()
        else:
            await session.rollback()
            scenario = await session.scalar(
                select(ScenarioSession).where(ScenarioSession.campaign_id == campaign_id)
            )
            if scenario is not None and scenario.status == "active":
                cur = await current_round(session, scenario.id, scenario.current_round_number)
                if cur is not None and cur.phase in (PHASE_DECIDING, PHASE_RESOLVING):
                    needs_master = True

    if advanced_phase is not None and on_state_changed is not None:
        await on_state_changed(campaign_id)

    if needs_master and master_driver is not None:
        await master_driver(campaign_id)

    return advanced_phase


class ScenarioRunner:
    """Periodic worker advancing due scenario deadlines and recovering interrupted master turns."""

    def __init__(
        self,
        maker: async_sessionmaker[AsyncSession],
        *,
        dice_factory: Callable[[], Dice] = Dice,
        interval: float = 1.0,
        master_driver: Callable[[str], Awaitable[None]] | None = None,
        on_state_changed: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.maker = maker
        self.dice_factory = dice_factory
        self.interval = interval
        self.master_driver = master_driver
        self.on_state_changed = on_state_changed
        self._task: asyncio.Task | None = None
        self._inflight: set[str] = set()

    async def recover_once(
        self,
        *,
        now_fn: Callable[[], datetime] = now,
        rng: random.Random | None = None,
    ) -> list[str]:
        async with self.maker() as session:
            campaign_ids = await due_campaign_ids(session, now_fn=now_fn)
        processed: list[str] = []
        for cid in campaign_ids:
            if cid in self._inflight:
                continue
            self._inflight.add(cid)
            try:
                await process_due_campaign(
                    self.maker,
                    cid,
                    now_fn=now_fn,
                    rng=rng,
                    dice_factory=self.dice_factory,
                    master_driver=self.master_driver,
                    on_state_changed=self.on_state_changed,
                )
                processed.append(cid)
            except Exception:  # noqa: BLE001 — one broken campaign must not stall others
                log.exception("не удалось обработать окно сценария для кампании %s", cid)
            finally:
                self._inflight.discard(cid)
        return processed

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.recover_once()
            except Exception:  # noqa: BLE001
                log.exception("ошибка цикла восстановления сценарных ходов")
            await asyncio.sleep(self.interval)
