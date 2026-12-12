"""Что зритель может сделать прямо сейчас в сценарной партии."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.campaigns import Viewer
from app.core.chat import active_session
from app.core.scenario_game.session import get_scenario_session


async def available(session: AsyncSession, viewer: Viewer) -> dict[str, Any]:
    c = viewer.campaign
    scenario = await get_scenario_session(session, c.id)
    if scenario is None:
        # Старые сохранённые партии доступны только для чтения истории.
        return {"actions": [], "blocked": {}, "pending": None}

    live = await active_session(session, c.id) is not None
    actions: list[str] = []
    if viewer.can_control_session and c.status != "ended":
        actions.append("session.pause" if live else "session.start")
        actions.append("campaign.end")
    if viewer.is_owner and c.status != "ended":
        actions.append("invite.create")
    return {"actions": actions, "blocked": {}, "pending": None}
