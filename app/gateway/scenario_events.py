"""Real-time publishing helpers for scenario state and AI master turns."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.agents.master.scenario import ScenarioMasterError, drive_scenario_round
from app.core.scenario_game.session import build_scenario_state, get_scenario_session
from app.db.models import Campaign, Message
from app.gateway.events import envelope, publish_message

log = logging.getLogger(__name__)


async def publish_scenario_state(maker, bus, hub, campaign_id: str) -> None:
    """Broadcast personalized scenario.state to every connected or seated user in the campaign."""
    online = set(hub.online_users(campaign_id)) if hub is not None else set()
    async with maker() as session:
        scenario = await get_scenario_session(session, campaign_id)
        if scenario is None:
            return
        campaign = await session.get(Campaign, campaign_id)
        target_users = set(online)
        if campaign is not None:
            target_users.add(campaign.owner_id)
            for seat in campaign.seats:
                if seat.user_id:
                    target_users.add(seat.user_id)
        for uid in target_users:
            payload = await build_scenario_state(session, scenario, uid)
            await bus.publish(
                campaign_id,
                envelope("scenario.state", campaign_id, payload),
                [f"user:{uid}"],
            )


async def publish_scenario_message(bus, master, campaign: Campaign, msg: Message, names=None) -> None:
    await publish_message(bus, msg, names)
    if msg.kind == "narration" and (msg.data or {}).get("journal") and master.narration_voice(campaign) is not None:
        master.schedule_message_audio(msg.id)


async def drive_and_publish_scenario(app, campaign_id: str) -> None:
    """Run the AI master step for a scenario round and publish new feed messages + state."""
    maker = app.state.sessionmaker
    bus = app.state.bus
    hub = app.state.hub
    master = app.state.master
    llm = master.llm
    lock = master.turn_lock(campaign_id)

    async with lock:
        async with maker() as session:
            campaign = await session.get(Campaign, campaign_id)
            if campaign is None:
                return
            prev_seq = campaign.last_seq

        try:
            await drive_scenario_round(maker, campaign_id, llm)
        except ScenarioMasterError as exc:
            log.warning("ход мастера сценария %s отложен для повтора: %s", campaign_id, exc)
            return
        except Exception:  # noqa: BLE001
            log.exception("ошибка мастера сценария для кампании %s", campaign_id)
            return

        async with maker() as session:
            campaign = await session.get(Campaign, campaign_id)
            if campaign is None:
                return
            scenario = await get_scenario_session(session, campaign_id)
            names = {s.user_id: s.user.name for s in campaign.seats if s.user is not None}
            new_msgs = list(
                (
                    await session.scalars(
                        select(Message)
                        .where(Message.campaign_id == campaign_id, Message.seq > prev_seq)
                        .order_by(Message.seq)
                    )
                ).all()
            )
            finished = scenario is not None and scenario.status == "finished"

    for msg in new_msgs:
        await publish_scenario_message(bus, master, campaign, msg, names)
    if finished:
        await bus.publish(campaign_id, envelope("session.ended", campaign_id, {"status": "ended"}), None)
    await publish_scenario_state(maker, bus, hub, campaign_id)
