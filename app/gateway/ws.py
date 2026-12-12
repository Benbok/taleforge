"""WebSocket-шлюз сценарного игрового чата и чтения истории."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.catalog import campaign_catalog
from app.core import chat
from app.core.actions import available
from app.core.campaigns import AccessDenied, Conflict, NotFound, Viewer, get_viewer, stand_in_seats
from app.core.linker import effect_names
from app.core.scenario_game.session import build_scenario_state, get_scenario_session
from app.core.scenario_game.turns import (
    PHASE_DECIDING,
    PHASE_RESOLVING,
    advance_due_round,
    mark_scene_ready,
)
from app.core.scenario_game.turns import (
    cast_vote as scenario_cast_vote,
)
from app.core.scenario_game.turns import (
    roll_check as scenario_roll_check,
)
from app.core.scenario_game.turns import (
    save_draft as scenario_save_draft,
)
from app.core.scenario_game.turns import (
    submit_proposal as scenario_submit_proposal,
)
from app.core.security import read_token
from app.db.models import Campaign, Character, Entity, User
from app.gateway.events import PROTOCOL_VERSION, envelope
from app.gateway.hub import Connection
from app.gateway.scenario_events import drive_and_publish_scenario, publish_scenario_state

log = logging.getLogger(__name__)
router = APIRouter()

LEGACY_WS_COMMANDS = frozenset(
    {
        "message.send",
        "message.withdraw",
        "message.retry",
        "turn.pass",
        "reaction.choose",
        "master.tool",
        "vote.cast",
        "entity.inspect",
    }
)
MAP_WS_COMMANDS = frozenset({"map.get", "map.step", "map.traverse"})

_tasks: set[asyncio.Task] = set()


def _background(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)

    def done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("фоновая задача сокета упала", exc_info=t.exception())

    task.add_done_callback(done)


def _error(code: str, message: str, campaign_id: str | None = None) -> dict[str, Any]:
    return envelope("error", campaign_id, {"code": code, "message": message})


async def _names(session: AsyncSession, campaign: Campaign) -> dict[str, str]:
    return {s.user_id: s.user.name for s in campaign.seats if s.user is not None}


def _stand_in(s) -> dict | None:
    if s.stand_in is not None:
        return {"user_id": s.stand_in.id, "name": s.stand_in.name}
    if s.occupant_type == "agent" and s.delegated_from:
        return {"ai": True, "name": "ИИ-мастер" if s.role == "master" else "ИИ"}
    return None


async def _heroes(session: AsyncSession, campaign_id: str) -> list[dict]:
    from sqlalchemy import select

    from app.core.characters import public_view

    q = select(Character).where(
        Character.campaign_id == campaign_id, Character.status.in_(("approved", "active", "dead"))
    )
    entities = {e.id: e for e in (await session.scalars(select(Entity).where(Entity.campaign_id == campaign_id))).all()}
    return [public_view(ch, entities.values()) for ch in (await session.scalars(q)).all()]


async def _snapshot(
    session: AsyncSession,
    viewer: Viewer,
    last_seq: int | None,
    history_limit: int,
    master=None,
    presence=None,
    dice_factory=None,
) -> dict:
    from app.agents import memory

    c = viewer.campaign
    await session.refresh(c, ["last_seq", "status"])
    names = await _names(session, c)
    owner = await session.get(User, c.owner_id)
    names[c.owner_id] = owner.name
    msgs = await chat.history(session, viewer, last_seq, history_limit)
    effects = effect_names(await campaign_catalog(session, c), conditions_only=True) if c.content_chain else {}
    states = await chat.message_states(session, c, msgs)
    game = await chat.active_session(session, c.id)
    seat_id = viewer.seat.id if viewer.seat else None
    last = None if game else await memory.latest(session, c.id)

    scenario_row = await get_scenario_session(session, c.id)
    scenario_payload: dict[str, Any] | None = None
    if scenario_row is not None:
        if scenario_row.status == "active":
            advanced = await advance_due_round(
                session,
                c.id,
                dice=dice_factory() if dice_factory is not None else None,
            )
            if advanced is not None:
                await session.commit()
                scenario_row = await get_scenario_session(session, c.id)
        scenario_payload = await build_scenario_state(session, scenario_row, viewer.user.id)
        loc = scenario_payload.get("location")
        scene = {
            "mode": "free",
            "round": scenario_payload.get("turns_played", 0),
            "location": {"id": loc["id"], "name": loc["title"], "description": loc["description"]} if loc else None,
            "entities": [],
            "turn": None,
        }
    else:
        # Read-only legacy history snapshot without starting or touching world generation.
        scene = {"mode": "free", "round": 0, "location": None, "entities": [], "turn": None}

    from app.core.universal.references import project_history

    message_payloads = await project_history(
        session,
        c,
        msgs,
        [chat.message_payload(m, names, states.get(m.id), effects=effects) for m in msgs],
    )
    return envelope(
        "state.snapshot",
        c.id,
        {
            "protocol": PROTOCOL_VERSION,
            "master_stage": None,
            "campaign": {
                "id": c.id,
                "name": c.name,
                "status": c.status,
                "public_intro": c.public_intro,
                "ruleset_id": c.ruleset_id,
            },
            "session": {"id": game.id, "started_at": game.started_at.isoformat()} if game else None,
            "me": {
                "user_id": viewer.user.id,
                "seat_id": viewer.seat.id if viewer.seat else None,
                "role": viewer.seat.role if viewer.seat else None,
                "is_owner": viewer.is_owner,
                "stand_in_for": stand_in_seats(c, viewer.user.id),
            },
            "seats": [
                {
                    "id": s.id,
                    "role": s.role,
                    "position": s.position,
                    "occupant_type": s.occupant_type,
                    "user_name": s.user.name if s.user else None,
                    "presence": "online" if s.id == seat_id else presence.status(c.id, s) if presence else None,
                    "stand_in": _stand_in(s),
                }
                for s in c.seats
            ],
            "votes": [],
            "turn": None,
            "reaction": None,
            "summary": memory.public_summary(last.content) if last is not None else None,
            "heroes": await _heroes(session, c.id),
            "scene": scene,
            "audio": None,
            **await available(session, viewer),
            "messages": message_payloads,
            "replay": last_seq is not None,
            "collect_window_sec": int((c.settings or {}).get("collect_window_sec", 60)),
            "scenario": scenario_payload,
        },
        seq=c.last_seq,
    )


def _parse_round_number(payload: dict) -> int | None:
    rn = payload.get("round_number")
    return rn if type(rn) is int and rn >= 1 else None


async def _scenario_scene_ready(app, user: User, conn: Connection, payload: dict) -> None:
    round_number = _parse_round_number(payload)
    if round_number is None:
        await conn.send(_error("bad_request", "некорректный номер хода", conn.campaign_id))
        return
    async with app.state.sessionmaker() as session:
        try:
            await mark_scene_ready(session, conn.campaign_id, user.id, round_number)
            await session.commit()
        except (Conflict, AccessDenied, NotFound) as exc:
            await session.rollback()
            await conn.send(_error("scenario_rejected", str(exc), conn.campaign_id))
            return
    await publish_scenario_state(app.state.sessionmaker, app.state.bus, app.state.hub, conn.campaign_id)


async def _scenario_draft_save(app, user: User, conn: Connection, payload: dict) -> None:
    round_number = _parse_round_number(payload)
    text = payload.get("text")
    if round_number is None or not isinstance(text, str) or len(text) > app.state.settings.message_max_len:
        await conn.send(_error("bad_request", "некорректные данные черновика", conn.campaign_id))
        return
    async with app.state.sessionmaker() as session:
        try:
            await scenario_save_draft(session, conn.campaign_id, user.id, round_number, text)
            await session.commit()
            scenario = await get_scenario_session(session, conn.campaign_id)
            state = await build_scenario_state(session, scenario, user.id) if scenario else None
        except (Conflict, AccessDenied, NotFound) as exc:
            await session.rollback()
            await conn.send(_error("scenario_rejected", str(exc), conn.campaign_id))
            return
    if state is not None:
        await conn.send(envelope("scenario.state", conn.campaign_id, state))


async def _scenario_proposal_submit(app, user: User, conn: Connection, payload: dict) -> None:
    round_number = _parse_round_number(payload)
    text = payload.get("text")
    if round_number is None or not isinstance(text, str) or len(text) > app.state.settings.message_max_len:
        await conn.send(_error("bad_request", "некорректные данные заявки", conn.campaign_id))
        return
    async with app.state.sessionmaker() as session:
        try:
            round_row = await scenario_submit_proposal(session, conn.campaign_id, user.id, round_number, text)
            await session.commit()
            phase = round_row.phase
        except (Conflict, AccessDenied, NotFound) as exc:
            await session.rollback()
            await conn.send(_error("scenario_rejected", str(exc), conn.campaign_id))
            return
    await publish_scenario_state(app.state.sessionmaker, app.state.bus, app.state.hub, conn.campaign_id)
    if phase == PHASE_DECIDING:
        _background(drive_and_publish_scenario(app, conn.campaign_id))


async def _scenario_vote_cast(app, user: User, conn: Connection, payload: dict) -> None:
    round_number = _parse_round_number(payload)
    card_id = payload.get("card_id")
    if round_number is None or not isinstance(card_id, str) or not card_id:
        await conn.send(_error("bad_request", "некорректные данные голоса", conn.campaign_id))
        return
    async with app.state.sessionmaker() as session:
        try:
            round_row = await scenario_cast_vote(session, conn.campaign_id, user.id, round_number, card_id)
            await session.commit()
            phase = round_row.phase
        except (Conflict, AccessDenied, NotFound) as exc:
            await session.rollback()
            await conn.send(_error("scenario_rejected", str(exc), conn.campaign_id))
            return
    await publish_scenario_state(app.state.sessionmaker, app.state.bus, app.state.hub, conn.campaign_id)
    if phase == PHASE_DECIDING:
        _background(drive_and_publish_scenario(app, conn.campaign_id))


async def _scenario_roll_request(app, user: User, conn: Connection, payload: dict) -> None:
    round_number = _parse_round_number(payload)
    if round_number is None:
        await conn.send(_error("bad_request", "некорректный идентификатор окна", conn.campaign_id))
        return
    async with app.state.sessionmaker() as session:
        try:
            round_row = await scenario_roll_check(
                session, conn.campaign_id, user.id, round_number, dice=app.state.dice_factory()
            )
            await session.commit()
            phase = round_row.phase
        except (Conflict, AccessDenied, NotFound) as exc:
            await session.rollback()
            await conn.send(_error("scenario_rejected", str(exc), conn.campaign_id))
            return
    await publish_scenario_state(app.state.sessionmaker, app.state.bus, app.state.hub, conn.campaign_id)
    if phase == PHASE_RESOLVING:
        _background(drive_and_publish_scenario(app, conn.campaign_id))


async def _explain(maker, user: User, conn: Connection, payload: dict) -> None:
    from app.content.catalog import campaign_catalog
    from app.core.explain import ExplainError, explain_for

    stat = str(payload.get("stat") or "")
    character_id = str(payload.get("character_id") or "")
    base = {"stat": stat, "character_id": character_id}
    async with maker() as session:
        try:
            viewer = await get_viewer(session, user, conn.campaign_id, payload.get("as_seat") or None)
            ch = await session.get(Character, character_id)
            if ch is None or ch.campaign_id != viewer.campaign.id:
                raise ExplainError("нет такого героя")
            mine = viewer.seat is not None and ch.seat_id == viewer.seat.id
            if not (mine or viewer.is_master):
                raise ExplainError("чужой лист закрыт: разбор видит только игрок этого героя и мастер")
            out = await explain_for(session, ch, await campaign_catalog(session, viewer.campaign), stat)
        except (ExplainError, NotFound) as e:
            await conn.send(envelope("stat.explained", conn.campaign_id, {**base, "error": str(e)}))
            return
    await conn.send(envelope("stat.explained", conn.campaign_id, {**base, **out}))


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    app = ws.app
    settings, maker, hub = app.state.settings, app.state.sessionmaker, app.state.hub
    presence = app.state.presence
    await ws.accept()

    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=settings.ws_auth_timeout_sec)
    except (TimeoutError, WebSocketDisconnect, ValueError):
        await ws.close(code=4401)
        return
    ok = isinstance(first, dict) and first.get("type") == "auth" and isinstance(first.get("payload"), dict)
    token = first["payload"].get("token") if ok else None
    user_id = read_token(token, settings.jwt_secret) if isinstance(token, str) else None
    async with maker() as session:
        user = await session.get(User, user_id) if user_id else None
    if user is None:
        await ws.send_json(_error("unauthorized", "нужен вход"))
        await ws.close(code=4401)
        return
    await ws.send_json(envelope("auth.ok", None, {"user_id": user.id, "name": user.name}))

    conn: Connection | None = None
    try:
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                await ws.send_json(_error("bad_request", "ожидается объект {type, payload}"))
                continue
            kind = msg.get("type")
            payload = msg.get("payload") or {}

            if kind == "ping":
                await ws.send_json(envelope("pong", None, {}))
                continue

            if kind == "campaign.join":
                campaign_id = payload.get("campaign_id") or msg.get("campaign_id")
                last_seq = payload.get("last_seq")
                if conn is not None:
                    hub.remove(conn)
                    if conn.campaign_id != str(campaign_id):
                        presence.leave(conn)
                    conn = None
                await presence.before_join(user.id, str(campaign_id))
                async with maker() as session:
                    try:
                        viewer = await get_viewer(session, user, str(campaign_id))
                    except NotFound as e:
                        await ws.send_json(_error("not_found", str(e), campaign_id))
                        continue
                    conn = Connection(ws, user.id, viewer.campaign.id, viewer.seat.id if viewer.seat else None)
                    snap = await _snapshot(
                        session,
                        viewer,
                        int(last_seq) if last_seq is not None else None,
                        settings.history_on_join,
                        app.state.master,
                        presence,
                        app.state.dice_factory,
                    )
                    await conn.send_lock.acquire()
                    hub.add(conn)
                try:
                    await ws.send_json(snap)
                finally:
                    conn.send_lock.release()
                await presence.joined(conn)
                sc_snap = snap["payload"].get("scenario")
                if sc_snap and sc_snap.get("status") == "active" and sc_snap.get("phase") in (
                    PHASE_DECIDING,
                    PHASE_RESOLVING,
                ):
                    _background(drive_and_publish_scenario(app, conn.campaign_id))
                continue

            if conn is None:
                await ws.send_json(_error("not_joined", "сначала campaign.join"))
                continue

            if kind in MAP_WS_COMMANDS:
                await conn.send(_error("map_disabled", "карты отключены в игровом чате", conn.campaign_id))
                continue

            if kind in LEGACY_WS_COMMANDS:
                await conn.send(_error("legacy_loop_disabled", "прежний игровой цикл отключён", conn.campaign_id))
                continue

            if kind == "actions.get":
                async with maker() as session:
                    as_seat = payload.get("as_seat")
                    try:
                        viewer = await get_viewer(session, user, conn.campaign_id, as_seat)
                    except NotFound as e:
                        await conn.send(_error("not_found", str(e), conn.campaign_id))
                        continue
                    out = await available(session, viewer)
                await conn.send(envelope("state.actions", conn.campaign_id, out))
                continue

            if kind == "scenario.scene.ready":
                await _scenario_scene_ready(app, user, conn, payload)
                continue

            if kind == "scenario.draft.save":
                await _scenario_draft_save(app, user, conn, payload)
                continue

            if kind == "scenario.proposal.submit":
                await _scenario_proposal_submit(app, user, conn, payload)
                continue

            if kind == "scenario.vote.cast":
                await _scenario_vote_cast(app, user, conn, payload)
                continue

            if kind == "scenario.roll.request":
                await _scenario_roll_request(app, user, conn, payload)
                continue

            if kind == "stat.explain":
                await _explain(maker, user, conn, payload)
                continue

            await conn.send(_error("unknown_type", f"неизвестное событие {kind!r}", conn.campaign_id))
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.exception("ошибка WebSocket")
    finally:
        if conn is not None:
            hub.remove(conn)
            presence.leave(conn)
