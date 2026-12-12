"""Отслеживание подключения участников в кампании (без разделения отряда и ИИ-замещений)."""

from __future__ import annotations

import asyncio
from typing import Any

from app.db.models import Seat
from app.gateway.events import envelope
from app.gateway.hub import Connection, Hub


class Presence:
    """Статусы подключения мест по кампаниям."""

    def __init__(self, maker, bus, hub: Hub, master=None) -> None:
        self.maker = maker
        self.bus = bus
        self.hub = hub
        self.master = master
        self._away: dict[tuple[str, str], str] = {}

    def status(self, campaign_id: str, seat: Seat) -> str | None:
        if seat.user_id is None or seat.occupant_type == "empty":
            return None
        if seat.user_id in self.hub.online_users(campaign_id):
            return "online"
        return self._away.get((campaign_id, seat.id), "offline")

    def away(self, campaign_id: str) -> set[str]:
        return set()

    def votes(self, campaign_id: str) -> list[dict[str, Any]]:
        return []

    async def before_join(self, user_id: str, campaign_id: str) -> None:
        return None

    async def joined(self, conn: Connection) -> None:
        if conn.seat_id is None:
            return
        self._away.pop((conn.campaign_id, conn.seat_id), None)
        await self.bus.publish(
            conn.campaign_id,
            envelope("presence.changed", conn.campaign_id, {"seat_id": conn.seat_id, "status": "online"}),
            None,
        )

    def leave(self, conn: Connection) -> None:
        if conn.seat_id is None or conn.user_id in self.hub.online_users(conn.campaign_id):
            return
        self._away[(conn.campaign_id, conn.seat_id)] = "offline"
        asyncio.create_task(
            self.bus.publish(
                conn.campaign_id,
                envelope("presence.changed", conn.campaign_id, {"seat_id": conn.seat_id, "status": "offline"}),
                None,
            )
        )

    async def session_stopped(self, campaign_id: str) -> None:
        for key in [k for k in self._away if k[0] == campaign_id]:
            self._away.pop(key, None)

    async def stop(self) -> None:
        self._away.clear()
