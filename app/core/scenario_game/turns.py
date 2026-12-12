"""Server-authoritative group turn loop: collecting, voting, deciding, rolling, resolving."""

from __future__ import annotations

import copy
import random
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import chat
from app.core.campaigns import AccessDenied, Conflict, NotFound
from app.core.scenario_game.journal import (
    JournalBlock,
    master_prompt,
    record_journal,
    selected_proposal,
    turn_goal_prompt,
)
from app.core.scenario_game.session import load_scenario_document
from app.db.models import (
    Campaign,
    Character,
    GameSession,
    Message,
    ScenarioEntry,
    ScenarioRound,
    ScenarioSession,
    Seat,
    as_utc,
    now,
)
from app.rules.dice import Dice
from app.rules.universal.profiles import resolve_check

PHASE_PRESENTING = "presenting"
PHASE_COLLECTING = "collecting"
PHASE_VOTING = "voting"
PHASE_DECIDING = "deciding"
PHASE_AWAITING_ROLL = "awaiting_roll"
PHASE_RESOLVING = "resolving"
PHASE_COMPLETED = "completed"

TIMED_PHASES = (PHASE_PRESENTING, PHASE_COLLECTING, PHASE_VOTING, PHASE_AWAITING_ROLL)
PRESENTATION_SECONDS = 60


async def _lock_session_and_campaign(
    session: AsyncSession, campaign_id: str
) -> tuple[ScenarioSession, Campaign]:
    res = await session.execute(
        update(ScenarioSession)
        .where(ScenarioSession.campaign_id == campaign_id)
        .values(current_round_number=ScenarioSession.current_round_number)
        .execution_options(synchronize_session=False)
    )
    if not res.rowcount:
        raise NotFound("сценарная сессия не найдена")
    scenario = await session.scalar(
        select(ScenarioSession)
        .where(ScenarioSession.campaign_id == campaign_id)
        .execution_options(populate_existing=True)
    )
    campaign = await session.get(Campaign, campaign_id, populate_existing=True)
    if scenario is None or campaign is None:
        raise NotFound("сценарная сессия не найдена")
    return scenario, campaign


async def current_round(
    session: AsyncSession, session_id: str, round_number: int | None = None
) -> ScenarioRound | None:
    if round_number is None:
        stmt = (
            select(ScenarioRound)
            .where(ScenarioRound.session_id == session_id)
            .order_by(ScenarioRound.round_number.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
    else:
        stmt = (
            select(ScenarioRound)
            .where(ScenarioRound.session_id == session_id, ScenarioRound.round_number == round_number)
            .execution_options(populate_existing=True)
        )
    return await session.scalar(stmt)


async def _snapshot_participants(session: AsyncSession, campaign: Campaign) -> list[dict[str, Any]]:
    seats = list(
        (
            await session.scalars(
                select(Seat)
                .where(Seat.campaign_id == campaign.id, Seat.role == "player")
                .order_by(Seat.position)
            )
        ).all()
    )
    chars = list((await session.scalars(select(Character).where(Character.campaign_id == campaign.id))).all())
    by_seat = {
        ch.seat_id: ch
        for ch in chars
        if ch.seat_id and ch.status in ("approved", "active")
    }
    participants: list[dict[str, Any]] = []
    for seat in seats:
        if seat.occupant_type != "human" or not seat.user_id:
            continue
        ch = by_seat.get(seat.id)
        participants.append(
            {
                "user_id": seat.user_id,
                "seat_id": seat.id,
                "user_name": seat.user.name if seat.user else None,
                "character_id": ch.id if ch else None,
                "character_name": ch.name if ch else None,
            }
        )
    return participants


async def open_collecting_round(
    session: AsyncSession,
    scenario: ScenarioSession,
    campaign: Campaign,
    *,
    scene_message_id: str | None = None,
    inherited_presentation: dict | None = None,
    now_fn: Callable[[], datetime] = now,
) -> ScenarioRound:
    """Open a new collecting window with a fresh round_number and frozen participant list."""
    if scenario.status != "active":
        raise Conflict("сессия не активна")
    if scenario.turn_limit is not None and scenario.turns_played >= scenario.turn_limit:
        raise Conflict("лимит ходов исчерпан")
    participants = await _snapshot_participants(session, campaign)
    if not participants:
        raise Conflict("в партии нет игроков для начала хода")
    scenario.current_round_number += 1
    current_time = as_utc(now_fn())
    duration = PRESENTATION_SECONDS if scene_message_id else scenario.collect_duration_sec
    presentation = inherited_presentation
    if scene_message_id:
        presentation = {"message_id": scene_message_id, "ready_user_ids": []}
    row = ScenarioRound(
        session_id=scenario.id,
        round_number=scenario.current_round_number,
        phase=PHASE_PRESENTING if scene_message_id else PHASE_COLLECTING,
        deadline_at=current_time + timedelta(seconds=duration),
        presentation=presentation,
        participants=participants,
        cards=[],
    )
    session.add(row)
    await session.flush()
    return row


def _start_collection(scenario: ScenarioSession, row: ScenarioRound, timestamp: datetime) -> ScenarioRound:
    row.phase = PHASE_COLLECTING
    row.deadline_at = timestamp + timedelta(seconds=scenario.collect_duration_sec)
    return row


async def mark_scene_ready(
    session: AsyncSession, campaign_id: str, user_id: str, round_number: int, *, now_fn: Callable[[], datetime] = now,
) -> ScenarioRound:
    scenario, _ = await _lock_session_and_campaign(session, campaign_id)
    row = await current_round(session, scenario.id, round_number)
    if (
        row and row.phase == PHASE_COLLECTING and scenario.status == "active"
        and scenario.current_round_number == round_number
    ):
        _require_participant(row, user_id)
        return row
    row = _assert_active_round(scenario, row, round_number, PHASE_PRESENTING)
    _require_participant(row, user_id)
    presentation = row.presentation or {}
    ready = set(presentation.get("ready_user_ids", []))
    ready.add(user_id)
    row.presentation = {**presentation, "ready_user_ids": sorted(ready)}
    if all(participant["user_id"] in ready for participant in row.participants or []):
        _start_collection(scenario, row, as_utc(now_fn()))
    await session.flush()
    return row


def _require_participant(round_row: ScenarioRound, user_id: str) -> dict[str, Any]:
    for participant in round_row.participants or []:
        if participant["user_id"] == user_id:
            return participant
    raise AccessDenied("вы не участвуете в текущем окне хода")


async def _get_or_create_entry(
    session: AsyncSession, round_row: ScenarioRound, participant: dict[str, Any]
) -> ScenarioEntry:
    entry = await session.scalar(
        select(ScenarioEntry)
        .where(ScenarioEntry.round_id == round_row.id, ScenarioEntry.user_id == participant["user_id"])
        .execution_options(populate_existing=True)
    )
    if entry is not None:
        return entry
    entry = ScenarioEntry(
        round_id=round_row.id,
        user_id=participant["user_id"],
        seat_id=participant["seat_id"],
        draft_text="",
    )
    try:
        async with session.begin_nested():
            session.add(entry)
            await session.flush()
    except IntegrityError:
        entry = await session.scalar(
            select(ScenarioEntry).where(
                ScenarioEntry.round_id == round_row.id,
                ScenarioEntry.user_id == participant["user_id"],
            )
        )
        assert entry is not None
    return entry


async def _entries_by_user(session: AsyncSession, round_id: str) -> dict[str, ScenarioEntry]:
    rows = (await session.scalars(select(ScenarioEntry).where(ScenarioEntry.round_id == round_id))).all()
    return {row.user_id: row for row in rows}


def _assert_active_round(
    scenario: ScenarioSession,
    round_row: ScenarioRound | None,
    round_number: int,
    expected_phase: str,
) -> ScenarioRound:
    if scenario.status != "active":
        raise Conflict("сессия не активна")
    if round_row is None or not round_row.round_number == scenario.current_round_number == round_number:
        raise Conflict("окно хода уже сменилось")
    if round_row.phase != expected_phase:
        raise Conflict("фаза хода изменилась")
    return round_row


async def _close_collecting(
    session: AsyncSession,
    scenario: ScenarioSession,
    campaign: Campaign,
    round_row: ScenarioRound,
    *,
    now_fn: Callable[[], datetime] = now,
) -> ScenarioRound:
    entries = await _entries_by_user(session, round_row.id)
    cards: list[dict[str, Any]] = []
    for participant in round_row.participants or []:
        entry = entries.get(participant["user_id"])
        if entry is None:
            continue
        raw = entry.submitted_text if entry.submitted_at is not None else entry.draft_text
        text = (raw or "").strip()
        if not text:
            continue
        cards.append(
            {
                "card_id": f"c_{participant['user_id']}",
                "user_id": participant["user_id"],
                "seat_id": participant["seat_id"],
                "user_name": participant.get("user_name"),
                "character_id": participant.get("character_id"),
                "character_name": participant.get("character_name"),
                "text": text,
                "votes": 0,
            }
        )

    if not cards:
        round_row.cards = []
        round_row.phase = PHASE_COMPLETED
        round_row.deadline_at = None
        await session.flush()
        return await open_collecting_round(
            session, scenario, campaign,
            inherited_presentation=round_row.presentation, now_fn=now_fn,
        )

    round_row.cards = cards
    if len(cards) == 1:
        winner = cards[0]
        round_row.selected_card_id = winner["card_id"]
        round_row.selected_user_id = winner["user_id"]
        round_row.selected_seat_id = winner["seat_id"]
        round_row.selected_text = winner["text"]
        round_row.phase = PHASE_DECIDING
        round_row.deadline_at = None
        await session.flush()
        return round_row

    current_time = as_utc(now_fn())
    round_row.phase = PHASE_VOTING
    round_row.deadline_at = current_time + timedelta(seconds=scenario.voting_duration_sec)
    await session.flush()
    return round_row


async def _close_voting(
    session: AsyncSession,
    round_row: ScenarioRound,
    *,
    rng: random.Random | None = None,
) -> ScenarioRound:
    entries = await _entries_by_user(session, round_row.id)
    counts: dict[str, int] = {}
    for entry in entries.values():
        if entry.vote_card_id:
            counts[entry.vote_card_id] = counts.get(entry.vote_card_id, 0) + 1

    cards = [
        {**card, "votes": counts.get(card["card_id"], 0)}
        for card in (round_row.cards or [])
    ]
    round_row.cards = cards
    max_votes = max(card["votes"] for card in cards)
    leaders = [card for card in cards if card["votes"] == max_votes]
    if len(leaders) == 1:
        winner = leaders[0]
    else:
        chooser = rng or random.SystemRandom()
        winner = chooser.choice(leaders)

    round_row.selected_card_id = winner["card_id"]
    round_row.selected_user_id = winner["user_id"]
    round_row.selected_seat_id = winner["seat_id"]
    round_row.selected_text = winner["text"]
    round_row.phase = PHASE_DECIDING
    round_row.deadline_at = None
    await session.flush()
    return round_row


async def save_draft(
    session: AsyncSession,
    campaign_id: str,
    user_id: str,
    round_number: int,
    text: str,
    *,
    now_fn: Callable[[], datetime] = now,
) -> ScenarioEntry:
    """Save or clear a participant's private draft during collecting."""
    scenario, _ = await _lock_session_and_campaign(session, campaign_id)
    row = await current_round(session, scenario.id, round_number)
    phase = PHASE_PRESENTING if row and row.phase == PHASE_PRESENTING else PHASE_COLLECTING
    round_row = _assert_active_round(scenario, row, round_number, phase)
    participant = _require_participant(round_row, user_id)
    current_time = as_utc(now_fn())
    if phase == PHASE_COLLECTING and round_row.deadline_at is not None and current_time > as_utc(round_row.deadline_at):
        raise Conflict("время сбора заявок истекло")

    entry = await _get_or_create_entry(session, round_row, participant)
    if entry.submitted_at is not None:
        raise Conflict("заявка уже отправлена")
    entry.draft_text = text
    entry.draft_updated_at = current_time
    await session.flush()
    return entry


async def submit_proposal(
    session: AsyncSession,
    campaign_id: str,
    user_id: str,
    round_number: int,
    text: str,
    *,
    now_fn: Callable[[], datetime] = now,
) -> ScenarioRound:
    """Finalize a participant's proposal; closes collecting early when all participants submit."""
    scenario, campaign = await _lock_session_and_campaign(session, campaign_id)
    round_row = _assert_active_round(
        scenario,
        await current_round(session, scenario.id, round_number),
        round_number,
        PHASE_COLLECTING,
    )
    participant = _require_participant(round_row, user_id)
    current_time = as_utc(now_fn())
    if round_row.deadline_at is not None and current_time > as_utc(round_row.deadline_at):
        raise Conflict("время сбора заявок истекло")

    cleaned = (text or "").strip()
    if not cleaned:
        raise Conflict("заявка не может быть пустой")

    entry = await _get_or_create_entry(session, round_row, participant)
    if entry.submitted_at is not None:
        raise Conflict("вы уже отправили заявку в этом окне")
    entry.draft_text = cleaned
    entry.draft_updated_at = current_time
    entry.submitted_text = cleaned
    entry.submitted_at = current_time
    await session.flush()

    entries = await _entries_by_user(session, round_row.id)
    all_submitted = all(
        (e := entries.get(p["user_id"])) is not None and e.submitted_at is not None
        for p in (round_row.participants or [])
    )
    if all_submitted:
        return await _close_collecting(session, scenario, campaign, round_row, now_fn=now_fn)
    return round_row


async def cast_vote(
    session: AsyncSession,
    campaign_id: str,
    user_id: str,
    round_number: int,
    card_id: str,
    *,
    now_fn: Callable[[], datetime] = now,
    rng: random.Random | None = None,
) -> ScenarioRound:
    """Cast a final vote for a card; closes voting early when all participants vote."""
    scenario, _ = await _lock_session_and_campaign(session, campaign_id)
    round_row = _assert_active_round(
        scenario,
        await current_round(session, scenario.id, round_number),
        round_number,
        PHASE_VOTING,
    )
    participant = _require_participant(round_row, user_id)
    current_time = as_utc(now_fn())
    if round_row.deadline_at is not None and current_time > as_utc(round_row.deadline_at):
        raise Conflict("время голосования истекло")

    valid_ids = {card["card_id"] for card in (round_row.cards or [])}
    if card_id not in valid_ids:
        raise NotFound("карточка не найдена")

    entry = await _get_or_create_entry(session, round_row, participant)
    if entry.voted_at is not None:
        raise Conflict("голос уже отдан")
    entry.vote_card_id = card_id
    entry.voted_at = current_time
    await session.flush()

    entries = await _entries_by_user(session, round_row.id)
    all_voted = all(
        (e := entries.get(p["user_id"])) is not None and e.voted_at is not None
        for p in (round_row.participants or [])
    )
    if all_voted:
        return await _close_voting(session, round_row, rng=rng)
    return round_row


async def apply_master_decision(
    session: AsyncSession,
    campaign_id: str,
    round_number: int,
    decision: dict[str, Any],
    *,
    now_fn: Callable[[], datetime] = now,
) -> tuple[ScenarioRound, list[Message]]:
    """Apply the AI master's typed decision for the winning card.

    ``decision['kind']`` is one of:
    - ``impossible``: explains why without consuming a turn and opens a new collecting window.
    - ``clarification``: moves to ``resolving`` for an answer without consuming a turn.
    - ``obvious``: moves directly to ``resolving`` (no dice roll).
    - ``check``: persists check parameters and moves to ``awaiting_roll`` with a timer.
    """
    scenario, campaign = await _lock_session_and_campaign(session, campaign_id)
    round_row = _assert_active_round(
        scenario,
        await current_round(session, scenario.id, round_number),
        round_number,
        PHASE_DECIDING,
    )
    kind = decision.get("kind")
    if kind not in ("impossible", "obvious", "check", "clarification"):
        raise Conflict("недопустимый тип решения мастера")

    round_row.decision = copy.deepcopy(decision)
    published: list[Message] = []
    current_time = as_utc(now_fn())

    if kind == "impossible":
        narration = (decision.get("narration") or "").strip()
        if narration:
            document = await load_scenario_document(session, scenario)
            published.append(
                await record_journal(
                    session, campaign,
                    [*selected_proposal(round_row), {"role": "narration", "text": narration},
                     turn_goal_prompt(document, scenario.state or {})],
                    round_number=round_number,
                )
            )
        round_row.resolution = {"kind": "impossible", "narration": narration}
        round_row.turn_consumed = False
        round_row.phase = PHASE_COMPLETED
        round_row.deadline_at = None
        await session.flush()
        next_round = await open_collecting_round(
            session, scenario, campaign, scene_message_id=published[0].id if published else None, now_fn=now_fn,
        )
        return next_round, published

    if kind in ("obvious", "clarification"):
        round_row.phase = PHASE_RESOLVING
        round_row.deadline_at = None
        await session.flush()
        return round_row, published

    round_row.phase = PHASE_AWAITING_ROLL
    round_row.deadline_at = current_time + timedelta(seconds=scenario.roll_duration_sec)
    blocks = selected_proposal(round_row)
    if narration := (decision.get("narration") or "").strip():
        blocks.append({"role": "narration", "text": narration})
    actor = decision.get("actor_name")
    check_prompt = f"{actor}, бросьте кубик." if actor else "Автор выбранной заявки, бросьте кубик."
    blocks.append(master_prompt(check_prompt, "roll"))
    published.append(await record_journal(session, campaign, blocks, round_number=round_number))
    await session.flush()
    return round_row, published


async def _execute_roll(
    session: AsyncSession,
    scenario: ScenarioSession,
    round_row: ScenarioRound,
    *,
    auto: bool,
    user_id: str | None,
    now_fn: Callable[[], datetime],
    dice: Dice,
) -> ScenarioRound:
    if round_row.roll_result is not None:
        return round_row
    decision = round_row.decision or {}
    trait = decision.get("trait", "wis")
    difficulty = int(decision.get("difficulty", 10))
    actor_character_id = decision.get("actor_character_id")
    score = 10
    actor_name = decision.get("actor_name")
    if actor_character_id:
        ch = await session.get(Character, actor_character_id)
        if ch is not None and ch.campaign_id == scenario.campaign_id:
            abilities = (ch.sheet or {}).get("abilities") or {}
            if trait in abilities:
                score = int(abilities[trait])
            actor_name = actor_name or ch.name
    modifier = (score - 10) // 2
    outcome = resolve_check(dice, score, False, difficulty)
    current_time = as_utc(now_fn())
    round_row.roll_result = {
        "natural": outcome.natural,
        "modifier": modifier,
        "total": outcome.total,
        "difficulty": difficulty,
        "success": outcome.success,
        "critical": outcome.critical,
        "critical_failure": outcome.critical_failure,
        "trait": trait,
        "actor_character_id": actor_character_id,
        "actor_name": actor_name,
        "auto_rolled": auto,
        "rolled_by_user_id": None if auto else user_id,
        "rolled_at": current_time.isoformat(),
    }
    round_row.phase = PHASE_RESOLVING
    round_row.deadline_at = None
    await session.flush()
    return round_row


async def roll_check(
    session: AsyncSession,
    campaign_id: str,
    user_id: str,
    round_number: int,
    *,
    now_fn: Callable[[], datetime] = now,
    dice: Dice | None = None,
) -> ScenarioRound:
    """Manual dice roll triggered by the winning proposal's author."""
    scenario, _ = await _lock_session_and_campaign(session, campaign_id)
    round_row = _assert_active_round(
        scenario,
        await current_round(session, scenario.id, round_number),
        round_number,
        PHASE_AWAITING_ROLL,
    )
    if user_id != round_row.selected_user_id:
        raise AccessDenied("бросить кубик может только автор победившей заявки")
    current_time = as_utc(now_fn())
    if round_row.deadline_at is not None and current_time > as_utc(round_row.deadline_at):
        raise Conflict("время ожидания броска истекло")
    return await _execute_roll(
        session,
        scenario,
        round_row,
        auto=False,
        user_id=user_id,
        now_fn=now_fn,
        dice=dice or Dice(),
    )


async def finish_round_resolution(
    session: AsyncSession,
    campaign_id: str,
    round_number: int,
    *,
    state_patch: dict[str, Any] | None = None,
    resolution_data: dict[str, Any] | None = None,
    narration_text: str | None = None,
    journal: list[JournalBlock] | None = None,
    ending_id: str | None = None,
    consume_turn: bool = True,
    expected_phase: str = PHASE_RESOLVING,
    decision_patch: dict[str, Any] | None = None,
    now_fn: Callable[[], datetime] = now,
) -> tuple[ScenarioSession, ScenarioRound | None, list[Message]]:
    """Transactionally persist the resolved outcome, public message, turn count, and next round or ending."""
    scenario, campaign = await _lock_session_and_campaign(session, campaign_id)
    round_row = _assert_active_round(
        scenario,
        await current_round(session, scenario.id, round_number),
        round_number,
        expected_phase,
    )
    current_time = as_utc(now_fn())
    if decision_patch is not None:
        round_row.decision = copy.deepcopy(decision_patch)
    if state_patch is not None:
        scenario.state = copy.deepcopy(state_patch)

    round_row.resolution = copy.deepcopy(resolution_data or {})
    if consume_turn and not round_row.turn_consumed:
        round_row.turn_consumed = True
        scenario.turns_played += 1

    published: list[Message] = []
    game: GameSession | None = await chat.active_session(session, campaign.id)
    blocks = journal
    if not blocks and narration_text and narration_text.strip():
        blocks = [{"role": "narration", "text": narration_text.strip()}]
    if blocks:
        if journal and round_row.roll_result is None:
            blocks = [*selected_proposal(round_row), *blocks]
        published.append(
            await record_journal(
                session, campaign, blocks, round_number=round_number, roll=round_row.roll_result,
            )
        )

    round_row.phase = PHASE_COMPLETED
    round_row.deadline_at = None

    resolved_ending_id = ending_id
    if resolved_ending_id is None and scenario.turn_limit is not None and scenario.turns_played >= scenario.turn_limit:
        doc = await load_scenario_document(session, scenario)
        if doc.get("schema_version") != 2:
            resolved_ending_id = next(
                (e["id"] for e in doc["adventure"]["endings"] if e["kind"] == "limit"),
                None,
            )

    if resolved_ending_id is not None:
        if published:
            await session.flush()
            round_row.presentation = {"message_id": published[0].id, "ready_user_ids": []}
        scenario.status = "finished"
        scenario.ending_id = resolved_ending_id
        scenario.finished_at = current_time
        if game is not None:
            game.ended_at = current_time
            game.end_reason = "ended"
        campaign.status = "ended"
        await session.flush()
        return scenario, None, published

    await session.flush()
    next_round = await open_collecting_round(
        session, scenario, campaign, scene_message_id=published[0].id if journal and published else None, now_fn=now_fn,
    )
    return scenario, next_round, published


async def advance_due_round(
    session: AsyncSession,
    campaign_id: str,
    *,
    now_fn: Callable[[], datetime] = now,
    rng: random.Random | None = None,
    dice: Dice | None = None,
) -> ScenarioRound | None:
    """Advance the current timed phase if its deadline has arrived; safe under concurrent workers."""
    scenario, campaign = await _lock_session_and_campaign(session, campaign_id)
    if scenario.status != "active":
        return None
    round_row = await current_round(session, scenario.id, scenario.current_round_number)
    if round_row is None or round_row.phase not in TIMED_PHASES or round_row.deadline_at is None:
        return None
    current_time = as_utc(now_fn())
    if current_time < as_utc(round_row.deadline_at):
        return None

    if round_row.phase == PHASE_PRESENTING:
        return _start_collection(scenario, round_row, current_time)
    if round_row.phase == PHASE_COLLECTING:
        return await _close_collecting(session, scenario, campaign, round_row, now_fn=now_fn)
    if round_row.phase == PHASE_VOTING:
        return await _close_voting(session, round_row, rng=rng)
    if round_row.phase == PHASE_AWAITING_ROLL:
        return await _execute_roll(
            session,
            scenario,
            round_row,
            auto=True,
            user_id=None,
            now_fn=now_fn,
            dice=dice or Dice(),
        )
    return None


async def round_view_for_user(
    session: AsyncSession,
    scenario: ScenarioSession,
    user_id: str,
    *,
    now_fn: Callable[[], datetime] = now,
) -> dict[str, Any]:
    """Build per-user projection of the current round respecting draft/tally privacy."""
    round_row = await current_round(session, scenario.id, scenario.current_round_number)
    state = scenario.state or {}
    round_kind = "turn" if state.get("intro_completed") else "intro"
    party_name = state.get("party_name")
    if round_row is None:
        return {
            "round_number": 0,
            "round_kind": round_kind,
            "party_name": party_name,
            "phase": "idle",
            "server_now": as_utc(now_fn()).isoformat(),
            "deadline_at": None,
            "turns_played": scenario.turns_played,
            "turn_limit": scenario.turn_limit,
            "is_participant": False,
            "participants_count": 0,
            "submitted_count": 0,
            "voted_count": 0,
            "my_entry": None,
            "cards": [],
            "selected_card_id": None,
            "selected_user_id": None,
            "can_roll": False,
            "decision": None,
            "roll_result": None,
        }

    entries = await _entries_by_user(session, round_row.id)
    my_entry = entries.get(user_id)
    is_participant = any(p["user_id"] == user_id for p in (round_row.participants or []))
    phase = round_row.phase

    cards: list[dict[str, Any]] = []
    if phase not in (PHASE_COLLECTING, PHASE_PRESENTING):
        show_votes = phase != PHASE_VOTING
        for card in round_row.cards or []:
            cards.append(
                {
                    "card_id": card["card_id"],
                    "user_id": card["user_id"],
                    "seat_id": card["seat_id"],
                    "user_name": card.get("user_name"),
                    "character_id": card.get("character_id"),
                    "character_name": card.get("character_name"),
                    "text": card["text"],
                    "votes": card.get("votes", 0) if show_votes else None,
                }
            )

    decision_public = None
    if round_row.decision:
        d = round_row.decision
        decision_public = {
            "kind": d.get("kind"),
            "action_summary": d.get("action_summary"),
            "actor_character_id": d.get("actor_character_id"),
            "actor_name": d.get("actor_name"),
            "trait": d.get("trait"),
            "difficulty": d.get("difficulty"),
            "risk": d.get("risk"),
            "narration": d.get("narration"),
        }

    presentation = round_row.presentation or {}
    ready = presentation.get("ready_user_ids", [])
    return {
        "round_number": round_row.round_number,
        "round_kind": round_kind,
        "party_name": party_name,
        "phase": phase,
        "scene_message_id": presentation.get("message_id"),
        "scene_ready_count": len(ready),
        "scene_ready": user_id in ready,
        "server_now": as_utc(now_fn()).isoformat(),
        "deadline_at": as_utc(round_row.deadline_at).isoformat() if round_row.deadline_at else None,
        "turns_played": scenario.turns_played,
        "turn_limit": scenario.turn_limit,
        "is_participant": is_participant,
        "participants_count": len(round_row.participants or []),
        "submitted_count": sum(entry.submitted_at is not None for entry in entries.values()),
        "voted_count": sum(entry.voted_at is not None for entry in entries.values()),
        "my_entry": {
            "draft_text": my_entry.draft_text if my_entry else "",
            "submitted_text": my_entry.submitted_text if my_entry else None,
            "submitted": bool(my_entry and my_entry.submitted_at is not None),
            "vote_card_id": my_entry.vote_card_id if my_entry else None,
            "voted": bool(my_entry and my_entry.voted_at is not None),
        }
        if is_participant
        else None,
        "cards": cards,
        "selected_card_id": round_row.selected_card_id,
        "selected_user_id": round_row.selected_user_id,
        "can_roll": phase == PHASE_AWAITING_ROLL and round_row.selected_user_id == user_id,
        "decision": decision_public,
        "roll_result": round_row.roll_result,
    }
