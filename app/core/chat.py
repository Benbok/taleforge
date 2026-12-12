"""Сообщения чата, история и сеансы игры."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import plot
from app.core.campaigns import AccessDenied, Conflict, Viewer, master_seat
from app.core.linker import autolink
from app.core.scenario_game.slides import journal_audio_for, journal_slides
from app.db.models import Campaign, Character, GameSession, MasterTurn, Message, Seat, now

PENDING_KINDS = ("action", "speech", "whisper")
WHISPER_STATES = ("pending", "processing", "answered", "failed")
TURN_STATES = {"running": "processing", "done": "answered", "failed": "failed"}


def visible(msg: Message, seat_id: str | None) -> bool:
    return msg.visible_to is None or (seat_id is not None and seat_id in msg.visible_to)


def message_payload(
    msg: Message,
    names: dict[str, str] | None = None,
    state: str | None = None,
    *,
    effects: dict[str, str] | None = None,
) -> dict[str, Any]:
    content = autolink(msg.content, {}, effects=effects) if effects and msg.kind == "narration" else msg.content
    data = msg.data
    if (data or {}).get("journal"):
        slides = journal_slides(data)
        data = {**data, "slides": slides, "journal_audio": journal_audio_for(data, slides)}
    return {
        "id": msg.id,
        "seq": msg.seq,
        "kind": msg.kind,
        "seat_id": msg.seat_id,
        "author": (names or {}).get(msg.author_user_id or "", None),
        "content": content,
        "whisper": msg.visible_to is not None,
        "data": data,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
        "state": state,
        "scene_context": (msg.data or {}).get("scene_context"),
        "scope": (msg.data or {}).get("scope")
        or ("private" if msg.visible_to is not None else "party" if (msg.data or {}).get("place") else "public"),
    }


async def next_seq(session: AsyncSession, campaign_id: str) -> int:
    """Атомарно увеличивает счётчик кампании: UPDATE ... RETURNING блокирует строку до конца транзакции."""
    stmt = (
        update(Campaign)
        .where(Campaign.id == campaign_id)
        .values(last_seq=Campaign.last_seq + 1)
        .returning(Campaign.last_seq)
    )
    return (await session.execute(stmt)).scalar_one()


async def active_session(session: AsyncSession, campaign_id: str) -> GameSession | None:
    q = select(GameSession).where(GameSession.campaign_id == campaign_id, GameSession.ended_at.is_(None))
    return (await session.scalars(q)).first()


async def system_message(session: AsyncSession, campaign: Campaign, text: str, game: GameSession | None) -> Message:
    msg = Message(
        campaign_id=campaign.id,
        session_id=game.id if game else None,
        seq=await next_seq(session, campaign.id),
        kind="system",
        content=text,
    )
    session.add(msg)
    await session.flush()
    return msg


async def history(session: AsyncSession, viewer: Viewer, after_seq: int | None, limit: int) -> list[Message]:
    """Сообщения, видимые этому месту: после ``after_seq`` (досылка) или последние ``limit``."""
    q = select(Message).where(Message.campaign_id == viewer.campaign.id)
    if after_seq is not None:
        rows = (await session.scalars(q.where(Message.seq > after_seq).order_by(Message.seq))).all()
    else:
        rows = list(reversed((await session.scalars(q.order_by(Message.seq.desc()).limit(limit * 4))).all()))
    seat_id = viewer.seat.id if viewer.seat else None
    out = [m for m in rows if visible(m, seat_id)]
    return out if after_seq is not None else out[-limit:]


def plan_not_ready(c: Campaign) -> str | None:
    if master_seat(c).occupant_type != "agent":
        return None
    state, error = plot.status(c.settings)
    if state == "generating":
        return "Сюжет ещё готовится: игра откроется, когда архитектор его закончит."
    if state == "failed":
        why = f": {error}" if error else ""
        return f"Сюжет не подготовлен{why}. Запустите генерацию заново на вкладке «Сюжет» в управлении кампанией."
    return None


async def has_ready_player_hero(session: AsyncSession, campaign_id: str) -> bool:
    hero_id = select(Character.id).join(Seat, Seat.id == Character.seat_id).where(
        Character.campaign_id == campaign_id,
        Character.status.in_(("approved", "active")),
        Seat.campaign_id == campaign_id,
        Seat.role == "player",
        Seat.occupant_type == "human",
        Seat.user_id.is_not(None),
    ).limit(1)
    return await session.scalar(hero_id) is not None


async def start_session(session: AsyncSession, viewer: Viewer) -> tuple[GameSession, Message]:
    if not viewer.can_control_session:
        raise AccessDenied("запускает сессию владелец или мастер")
    c = viewer.campaign
    if c.status == "ended":
        raise Conflict("кампания завершена")
    if reason := plan_not_ready(c):
        raise Conflict(reason)
    if await active_session(session, c.id) is not None:
        raise Conflict("сессия уже идёт")
    if c.status == "lobby" and not await has_ready_player_hero(session, c.id):
        raise Conflict("Чтобы начать сессию, нужен хотя бы один готовый герой за столом.")
    game = GameSession(campaign_id=c.id, started_by=viewer.user.id)
    session.add(game)
    c.status = "active"
    await session.flush()
    return game, await system_message(session, c, "Сессия началась.", game)


async def stop_session(session: AsyncSession, viewer: Viewer, reason: str) -> tuple[GameSession | None, Message]:
    if reason not in ("paused", "ended"):
        raise Conflict("причина: paused или ended")
    if not viewer.can_control_session:
        raise AccessDenied("останавливает сессию владелец или мастер")
    c = viewer.campaign
    game = await active_session(session, c.id)
    if game is None:
        if reason == "ended" and c.status != "ended":
            c.status = "ended"
            await session.flush()
            return None, await system_message(session, c, "Кампания завершена.", None)
        raise Conflict("сессия не запущена")
    text = "Сессия на паузе." if reason == "paused" else "Кампания завершена."
    return game, await close_session(session, c, game, reason, text)


async def close_session(session: AsyncSession, c: Campaign, game: GameSession, reason: str, text: str) -> Message:
    game.ended_at, game.end_reason = now(), reason
    c.status = reason
    release_stand_ins(c)
    await session.flush()
    return await system_message(session, c, text, game)


def release_stand_ins(c: Campaign) -> list[str]:
    back = []
    for s in c.seats:
        if s.stand_in_user_id is not None:
            s.stand_in_user_id = None
            back.append(s.id)
        if s.role == "master" and s.occupant_type == "agent" and s.delegated_from and s.delegated_from == s.user_id:
            s.occupant_type, s.delegated_from = "human", None
            back.append(s.id)
    return back


async def message_states(session: AsyncSession, campaign: Campaign, msgs: list[Message]) -> dict[str, str]:
    """Статус сохранённых реплик при чтении истории старых партий."""
    if master_seat(campaign).occupant_type != "agent":
        return {}
    players = {s.id for s in campaign.seats if s.role == "player"}
    mine = [m for m in msgs if m.kind in PENDING_KINDS and m.seat_id in players]
    if not mine:
        return {}
    ids = {m.turn_id for m in mine if m.turn_id}
    status: dict[str, str] = {}
    if ids:
        q = select(MasterTurn.id, MasterTurn.status).where(MasterTurn.id.in_(ids))
        status = dict((await session.execute(q)).all())
    game = await active_session(session, campaign.id)
    live = game is not None
    out: dict[str, str] = {}
    for m in mine:
        w_state = (m.data or {}).get("answer") if m.kind == "whisper" else None
        if w_state in WHISPER_STATES:
            if w_state != "pending" or (live and m.session_id == game.id):
                out[m.id] = w_state
            continue
        if m.turn_id is None:
            if live and m.session_id == game.id:
                out[m.id] = "pending"
        else:
            out[m.id] = TURN_STATES.get(status.get(m.turn_id, "done"), "answered")
    return out
