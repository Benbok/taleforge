"""Scenario session creation, revision locking, initial state, and settings freeze."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import MasterIn
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.projects import is_listed, require_project
from app.core.campaigns import AccessDenied, Conflict, NotFound, create_world, is_admin
from app.core.scenario_game.graph_v2 import (
    is_v2,
    v2_active_node,
    v2_authored_npc_blocks,
    v2_branch_title,
    v2_nodes_index,
    v2_opening_node,
)
from app.core.scenario_game.journal import JournalBlock, opening_fallback, record_journal
from app.core.scenario_game.quest import QuestProgress, quest_progress_view
from app.db.models import (
    AuthorProject,
    Campaign,
    Character,
    ImportedAdventureDraftRevision,
    Message,
    ScenarioRound,
    ScenarioSession,
    User,
    as_utc,
    now,
)
from app.rules.universal.engine import UniversalEngine


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class ScenarioLogEntry(_Contract):
    round_number: int
    summary: str
    action: str | None = None
    roll_total: int | None = None
    roll_success: bool | None = None


def _log_excerpt(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= 220 else line[:219].rsplit(" ", 1)[0] + "…"


async def scenario_log(session: AsyncSession, scenario: ScenarioSession) -> list[ScenarioLogEntry]:
    from app.core.scenario_game.turns import PHASE_COMPLETED

    rows = await session.scalars(
        select(ScenarioRound).where(
            ScenarioRound.session_id == scenario.id,
            ScenarioRound.phase == PHASE_COMPLETED,
        ).order_by(ScenarioRound.round_number.desc())
    )
    entries = []
    for row in rows:
        resolution = row.resolution or {}
        if not (resolution or row.turn_consumed):
            continue
        summary = resolution.get("summary") or resolution.get("narration") or "Ход завершён."
        roll = row.roll_result or {}
        entries.append(ScenarioLogEntry(
            round_number=row.round_number,
            summary=_log_excerpt(summary),
            action=_log_excerpt(row.selected_text) if row.selected_text else None,
            roll_total=roll.get("total"),
            roll_success=roll.get("success"),
        ))
    return entries


class ScenarioGameCreateRequest(_Contract):
    request_key: str = Field(min_length=1, max_length=128)
    turn_limit: int | None = Field(default=None, ge=1, le=500, strict=True)
    collect_duration_sec: int = Field(default=120, ge=1, le=3600, strict=True)
    voting_duration_sec: int = Field(default=60, ge=1, le=3600, strict=True)
    roll_duration_sec: int = Field(default=60, ge=1, le=3600, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    players: int = Field(default=4, ge=1, le=6, strict=True)
    owner_plays: bool = True
    master: MasterIn = Field(default_factory=MasterIn)


class ScenarioSettingsPatch(_Contract):
    turn_limit: int | None = Field(default=None, ge=1, le=500, strict=True)
    collect_duration_sec: int | None = Field(default=None, ge=1, le=3600, strict=True)
    voting_duration_sec: int | None = Field(default=None, ge=1, le=3600, strict=True)
    roll_duration_sec: int | None = Field(default=None, ge=1, le=3600, strict=True)


class ScenarioGameReceipt(_Contract):
    session_id: str
    campaign_id: str
    project_id: str
    draft_id: str
    draft_revision: int
    status: str
    settings_locked: bool
    turn_limit: int | None = None
    collect_duration_sec: int
    voting_duration_sec: int
    roll_duration_sec: int
    turns_played: int
    schema_version: int = 1
    url: str


class ScenarioSummary(_Contract):
    session_id: str
    project_id: str
    draft_id: str
    draft_revision: int
    status: str
    settings_locked: bool
    turn_limit: int | None = None
    collect_duration_sec: int
    voting_duration_sec: int
    roll_duration_sec: int
    turns_played: int
    schema_version: int = 1


class ScenarioPublicView(_Contract):
    session_id: str
    campaign_id: str
    project_id: str
    draft_id: str
    draft_revision: int
    status: str
    settings_locked: bool
    turn_limit: int | None = None
    collect_duration_sec: int
    voting_duration_sec: int
    roll_duration_sec: int
    turns_played: int
    schema_version: int = 1
    turn_number: int | None = None
    node_id: str | None = None
    branch_id: str | None = None
    branch_title: str | None = None
    objective: str | None = None
    ending_id: str | None = None
    situation: dict[str, Any] | None = None
    location: dict[str, Any] | None = None
    passages: list[dict[str, Any]] = Field(default_factory=list)
    quest_progress: QuestProgress | None = None
    revealed_clues: list[dict[str, Any]] = Field(default_factory=list)
    public_facts: list[dict[str, Any]] = Field(default_factory=list)
    npcs: list[dict[str, Any]] = Field(default_factory=list)
    inventories: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


def _request_digest(project_id: str, draft_id: str, draft_revision: int, body: ScenarioGameCreateRequest) -> str:
    payload = {
        "project_id": project_id,
        "draft_id": draft_id,
        "draft_revision": draft_revision,
        "turn_limit": body.turn_limit,
        "collect_duration_sec": body.collect_duration_sec,
        "voting_duration_sec": body.voting_duration_sec,
        "roll_duration_sec": body.roll_duration_sec,
        "name": body.name,
        "players": body.players,
        "owner_plays": body.owner_plays,
        "master": body.master.model_dump(mode="json"),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _receipt(row: ScenarioSession) -> ScenarioGameReceipt:
    return ScenarioGameReceipt(
        session_id=row.id,
        campaign_id=row.campaign_id,
        project_id=row.project_id,
        draft_id=row.draft_id,
        draft_revision=row.draft_revision,
        status=row.status,
        settings_locked=row.settings_locked,
        turn_limit=row.turn_limit,
        collect_duration_sec=row.collect_duration_sec,
        voting_duration_sec=row.voting_duration_sec,
        roll_duration_sec=row.roll_duration_sec,
        turns_played=row.turns_played,
        schema_version=int((row.state or {}).get("schema_version") or 1),
        url=f"/c/{row.campaign_id}",
    )


def summary_of(row: ScenarioSession) -> ScenarioSummary:
    return ScenarioSummary(
        session_id=row.id,
        project_id=row.project_id,
        draft_id=row.draft_id,
        draft_revision=row.draft_revision,
        status=row.status,
        settings_locked=row.settings_locked,
        turn_limit=row.turn_limit,
        collect_duration_sec=row.collect_duration_sec,
        voting_duration_sec=row.voting_duration_sec,
        roll_duration_sec=row.roll_duration_sec,
        turns_played=row.turns_played,
        schema_version=int((row.state or {}).get("schema_version") or 1),
    )


def build_initial_state(document: dict[str, Any]) -> dict[str, Any]:
    """Build initial shared party state from the validated adventure document using author IDs."""
    world = document["world"]
    adventure = document["adventure"]
    start = adventure["initial_state"]
    party_items = list(start["party_item_ids"])
    party_item_set = set(party_items)
    v2 = is_v2(document)
    opening_node = v2_opening_node(document) if v2 else None
    location_fields = (
        {"schema_version": 2, "node_id": opening_node["id"], "turn_number": 0}
        if opening_node is not None
        else {"schema_version": 1, "situation_id": start["situation_id"]}
    )
    return {
        **location_fields,
        "location_id": start["location_id"],
        "passages": {
            p["id"]: {"open": bool(p["open"]), "hidden": bool(p["hidden"])}
            for p in world["passages"]
        },
        "existing_fact_ids": list(start["existing_fact_ids"]),
        "revealed_clue_ids": list(start["revealed_clue_ids"]),
        "npcs": {
            npc["id"]: {
                "location_id": npc["location_id"],
                "attitude": int(npc["attitude"]),
                "known_fact_ids": list(npc["known_fact_ids"]),
                "dynamic": False,
            }
            for npc in world["npcs"]
        },
        "item_placements": {
            item["id"]: {
                "location_id": item["location_id"],
                "container_id": item.get("container_id"),
                "hidden": bool(item.get("hidden", False)),
            }
            for item in world["items"]
            if item["id"] not in party_item_set
        },
        "party_item_ids": party_items,
        "inventories": {},
        "consumed_item_ids": [],
        "history": [],
        "party_name": None,
        "intro_completed": False,
    }


async def get_scenario_session(
    session: AsyncSession, campaign_id: str, *, for_update: bool = False
) -> ScenarioSession | None:
    stmt = select(ScenarioSession).where(ScenarioSession.campaign_id == campaign_id)
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def load_scenario_document(session: AsyncSession, scenario: ScenarioSession) -> dict[str, Any]:
    revision = await session.get(ImportedAdventureDraftRevision, (scenario.draft_id, scenario.draft_revision))
    if revision is None:
        raise NotFound("ревизия приключения не найдена")
    return _playable_document(revision.document)


def _playable_document(source: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(source)


def scenario_settings_dict(row: ScenarioSession) -> dict[str, Any]:
    return {
        "turn_limit": row.turn_limit,
        "collect_duration_sec": row.collect_duration_sec,
        "voting_duration_sec": row.voting_duration_sec,
        "roll_duration_sec": row.roll_duration_sec,
        "settings_locked": row.settings_locked,
    }


async def create_scenario_game(
    session: AsyncSession,
    owner: User,
    project_id: str,
    body: ScenarioGameCreateRequest,
    *,
    catalog_launch: bool = False,
) -> ScenarioGameReceipt:
    """Create a scenario campaign bound to the exact imported adventure revision."""
    if catalog_launch:
        if not is_admin(owner):
            raise AccessDenied("запуск мира доступен только Admin")
        project = await session.get(AuthorProject, project_id)
        if (
            project is None
            or project.archived_at is not None
            or project.imported_draft_id is None
            or project.imported_draft_revision is None
            or not is_listed(project)
        ):
            raise NotFound("мир не найден в каталоге")
    else:
        project = await require_project(session, owner, project_id, allow_imported=True)
        if project.imported_draft_id is None or project.imported_draft_revision is None:
            raise Conflict("для этого проекта нет импортированного приключения")
    if body.master.type != "agent":
        raise Conflict("сценарную игру ведёт ИИ-мастер")

    revision = await session.get(
        ImportedAdventureDraftRevision, (project.imported_draft_id, project.imported_draft_revision)
    )
    if revision is None or (not catalog_launch and revision.owner_id != owner.id):
        raise NotFound("ревизия приключения не найдена")

    document = _playable_document(revision.document)
    if issues := validate_adventure(document):
        raise HTTPException(422, detail={"message": "Ошибка проверки приключения", "issues": issues})

    digest = _request_digest(project.id, revision.draft_id, revision.revision, body)

    async def existing_receipt() -> ScenarioGameReceipt | None:
        existing = await session.scalar(
            select(ScenarioSession).where(
                ScenarioSession.project_id == project.id,
                ScenarioSession.request_key == body.request_key,
            )
        )
        if existing is None:
            return None
        existing_campaign = await session.get(Campaign, existing.campaign_id)
        if existing_campaign is None or existing_campaign.owner_id != owner.id:
            raise Conflict("request_key уже использован для другого запуска")
        if existing.input_digest != digest:
            if "collect_duration_sec" in body.model_fields_set:
                raise Conflict("request_key уже использован для другого запуска")
            # A launch submitted before the default changed may be retried without an explicit duration.
            previous_defaults = body.model_copy(update={"collect_duration_sec": 60})
            previous_digest = _request_digest(project.id, revision.draft_id, revision.revision, previous_defaults)
            if existing.input_digest != previous_digest:
                raise Conflict("request_key уже использован для другого запуска")
        return _receipt(existing)

    if hit := await existing_receipt():
        return hit

    adventure = document["adventure"]
    title = (body.name or adventure["title"] or project.title)[:128]
    effective_turn_limit = None if is_v2(document) else (30 if body.turn_limit is None else body.turn_limit)
    scenario_cfg = {
        "turn_limit": effective_turn_limit,
        "collect_duration_sec": body.collect_duration_sec,
        "voting_duration_sec": body.voting_duration_sec,
        "roll_duration_sec": body.roll_duration_sec,
        "settings_locked": False,
    }
    campaign = await create_world(
        session,
        owner,
        name=title,
        ruleset_version=UniversalEngine.version,
        pack=None,
        difficulty="normal",
        players=body.players,
        master=body.master.model_dump(exclude_none=True),
        public_intro=adventure["premise"],
        settings={
            "tts_enabled": False,
            "audio_enabled": False,
            "sfx_enabled": False,
            "narrative_mode": "strict",
            "scenario": scenario_cfg,
        },
        owner_plays=body.owner_plays,
        brief={},
        purpose="game",
    )

    row = ScenarioSession(
        campaign_id=campaign.id,
        project_id=project.id,
        draft_id=revision.draft_id,
        draft_revision=revision.revision,
        request_key=body.request_key,
        input_digest=digest,
        status="lobby",
        settings_locked=False,
        turn_limit=effective_turn_limit,
        collect_duration_sec=body.collect_duration_sec,
        voting_duration_sec=body.voting_duration_sec,
        roll_duration_sec=body.roll_duration_sec,
        turns_played=0,
        current_round_number=0,
        state=build_initial_state(document),
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        if hit := await existing_receipt():
            return hit
        raise
    return _receipt(row)


async def apply_settings_patch(
    session: AsyncSession,
    scenario: ScenarioSession,
    campaign: Campaign,
    patch: ScenarioSettingsPatch,
) -> bool:
    fixed_fields = ("turn_limit", "voting_duration_sec", "roll_duration_sec")
    locked = scenario.settings_locked or scenario.status != "lobby" or campaign.status != "lobby"
    if locked and any(getattr(patch, field) is not None for field in fixed_fields):
        raise Conflict("настройки партии зафиксированы после старта")
    if (scenario.state or {}).get("schema_version") == 2 and patch.turn_limit is not None:
        raise Conflict("лимит ходов не используется для сценария v2")
    if patch.collect_duration_sec is not None and (scenario.status == "finished" or campaign.status == "ended"):
        raise Conflict("партия завершена")

    duration_changed = (
        patch.collect_duration_sec is not None and patch.collect_duration_sec != scenario.collect_duration_sec
    )
    if duration_changed and scenario.status in ("active", "paused"):
        from app.core.scenario_game.turns import PHASE_COLLECTING, current_round

        current = await current_round(session, scenario.id, scenario.current_round_number)
        timestamp = now()
        if current and current.phase == PHASE_COLLECTING and current.deadline_at:
            deadline = as_utc(current.deadline_at)
            if deadline > timestamp:
                delta = patch.collect_duration_sec - scenario.collect_duration_sec
                current.deadline_at = max(timestamp, deadline + timedelta(seconds=delta))

    for field in (*fixed_fields, "collect_duration_sec"):
        value = getattr(patch, field)
        if value is not None:
            setattr(scenario, field, value)
    settings = dict(campaign.settings or {})
    settings["scenario"] = scenario_settings_dict(scenario)
    campaign.settings = settings
    return duration_changed


def opening_narration(document: dict[str, Any]) -> str:
    """Deterministic opening message presenting the authored hook, immersive arrival, and team-naming prompt."""
    if is_v2(document):
        opening = v2_opening_node(document)
        parts = [
            opening["hook"].strip(),
            opening["description"].strip(),
            opening["team_prompt"].strip(),
        ]
        return "\n\n".join(part for part in parts if part)
    opening = document["adventure"]["opening"]
    parts = [
        opening["hook"].strip(),
        opening["arrival"].strip(),
        opening["team_prompt"].strip(),
    ]
    return "\n\n".join(part for part in parts if part)


def opening_guide(document: dict[str, Any]) -> str | None:
    guide_id = (
        v2_opening_node(document).get("guide_npc_id")
        if is_v2(document)
        else document["adventure"]["opening"].get("guide_npc_id")
    )
    return next((npc["title"] for npc in document["world"]["npcs"] if npc["id"] == guide_id), None)


def _sync_party_inventories(state: dict[str, Any], characters: list[Character]) -> dict[str, Any]:
    updated = copy.deepcopy(state)
    inventories: dict[str, list[str]] = updated.setdefault("inventories", {})
    ready = [ch for ch in characters if ch.status in ("approved", "active")]
    for ch in ready:
        inventories.setdefault(ch.id, [])
    pending_items = list(updated.get("party_item_ids") or [])
    if pending_items and ready:
        first_inv = inventories[ready[0].id]
        for item_id in pending_items:
            if item_id not in first_inv:
                first_inv.append(item_id)
        updated["party_item_ids"] = []
    return updated


async def start_scenario_session(
    session: AsyncSession,
    campaign: Campaign,
    *,
    opening_blocks: list[JournalBlock] | None = None,
    now_fn: callable[[], datetime] = now,
) -> list[Message]:
    """Lock settings, initialize hero inventories, and publish the opening master message on first start."""
    scenario = await get_scenario_session(session, campaign.id, for_update=True)
    if scenario is None:
        return []
    document = await load_scenario_document(session, scenario)
    if issues := validate_adventure(document):
        raise Conflict(f"сценарий не прошёл проверку перед стартом: {issues[0]['message']}")

    first_start = scenario.status == "lobby"
    chars = list((await session.scalars(select(Character).where(Character.campaign_id == campaign.id))).all())
    scenario.state = _sync_party_inventories(scenario.state, chars)
    scenario.settings_locked = True
    scenario.status = "active"
    if first_start and scenario.started_at is None:
        scenario.started_at = now_fn()

    settings = dict(campaign.settings or {})
    settings["scenario"] = scenario_settings_dict(scenario)
    campaign.settings = settings

    published: list[Message] = []
    if first_start:
        if opening_blocks:
            blocks = opening_blocks
        else:
            blocks = opening_fallback(opening_narration(document), opening_guide(document))
            if is_v2(document):
                npc_blocks = v2_authored_npc_blocks(v2_opening_node(document), document, scenario.state)
                if npc_blocks:
                    prompt_block = blocks[-1] if blocks and blocks[-1].get("role") == "master" else None
                    body_blocks = blocks[:-1] if prompt_block else blocks
                    blocks = [*body_blocks, *npc_blocks, *([prompt_block] if prompt_block else [])]
        intro = await record_journal(session, campaign, blocks, round_number=scenario.current_round_number + 1)
        published.append(intro)
    await session.flush()

    from app.core.scenario_game.turns import PHASE_COMPLETED, current_round, open_collecting_round

    latest_round = await current_round(session, scenario.id)
    if latest_round is None or latest_round.phase == PHASE_COMPLETED:
        await open_collecting_round(
            session, scenario, campaign, scene_message_id=published[0].id if published else None, now_fn=now_fn,
        )
    return published


def public_scenario_view(
    scenario: ScenarioSession,
    document: dict[str, Any],
) -> ScenarioPublicView:
    """Build spoiler-free scenario view for players in the campaign."""
    world = document["world"]
    adventure = document["adventure"]
    state = scenario.state or {}
    locations = {loc["id"]: loc for loc in world["locations"]}
    passages_by_id = {p["id"]: p for p in world["passages"]}
    clues_by_id = {c["id"]: c for c in adventure["clues"]}
    facts_by_id = {f["id"]: f for f in adventure["facts"]}
    npcs_by_id = {n["id"]: n for n in world["npcs"]}
    items_by_id = {it["id"]: it for it in world["items"]}

    cur_loc_id = state.get("location_id")
    loc = locations.get(cur_loc_id)
    v2 = is_v2(document)
    turn_number: int | None = None
    node_id: str | None = None
    branch_id: str | None = None
    branch_title: str | None = None
    objective: str | None = None
    if v2:
        turn_number, active_node = v2_active_node(document, state)
        if active_node is not None:
            node_id = active_node["id"]
            branch_id = active_node.get("branch_id")
            branch_title = v2_branch_title(document, active_node)
            objective = active_node.get("objective")
            sit = {"id": active_node["id"], "title": active_node["title"], "description": active_node["description"]}
        else:
            sit = None
    else:
        situations = {s["id"]: s for s in adventure["situations"]}
        cur_sit_id = state.get("situation_id")
        raw_sit = situations.get(cur_sit_id)
        sit = {"id": raw_sit["id"], "title": raw_sit["title"], "description": raw_sit["description"]} if raw_sit else None

    passages_state = state.get("passages") or {}
    visible_passages = []
    for pid, p in passages_by_id.items():
        pst = passages_state.get(pid, {})
        if pst.get("hidden", p.get("hidden", False)):
            continue
        if p["from"] == cur_loc_id or (p["direction"] == "two_way" and p["to"] == cur_loc_id):
            dest_id = p["to"] if p["from"] == cur_loc_id else p["from"]
            dest = locations.get(dest_id, {})
            visible_passages.append(
                {
                    "id": pid,
                    "title": p["title"],
                    "description": p["description"],
                    "to_location_id": dest_id,
                    "to_location_title": dest.get("title", dest_id),
                    "open": bool(pst.get("open", p.get("open", False))),
                }
            )

    revealed_clues = [
        {
            "id": cid,
            "title": clues_by_id[cid]["title"],
            "description": clues_by_id[cid]["description"],
        }
        for cid in (state.get("revealed_clue_ids") or [])
        if cid in clues_by_id
    ]
    public_facts = [
        {
            "id": fid,
            "title": facts_by_id[fid]["title"],
            "description": facts_by_id[fid]["description"],
        }
        for fid in (state.get("existing_fact_ids") or [])
        if fid in facts_by_id and facts_by_id[fid].get("visibility") == "public"
    ]

    npcs_state = state.get("npcs") or {}
    visible_npcs = []
    for nid, nst in npcs_state.items():
        if nst.get("location_id") != cur_loc_id:
            continue
        base = npcs_by_id.get(nid)
        visible_npcs.append(
            {
                "id": nid,
                "title": base["title"] if base else nst.get("title", nid),
                "description": base["description"] if base else nst.get("description", ""),
                "role": base.get("role", "") if base else nst.get("role", ""),
                "attitude": nst.get("attitude", 0),
            }
        )

    inventories: dict[str, list[dict[str, Any]]] = {}
    for ch_id, item_ids in (state.get("inventories") or {}).items():
        inventories[ch_id] = [
            {
                "id": iid,
                "title": items_by_id[iid]["title"] if iid in items_by_id else iid,
                "description": items_by_id[iid]["description"] if iid in items_by_id else "",
            }
            for iid in item_ids
        ]

    return ScenarioPublicView(
        session_id=scenario.id,
        campaign_id=scenario.campaign_id,
        project_id=scenario.project_id,
        draft_id=scenario.draft_id,
        draft_revision=scenario.draft_revision,
        status=scenario.status,
        settings_locked=scenario.settings_locked,
        turn_limit=scenario.turn_limit,
        collect_duration_sec=scenario.collect_duration_sec,
        voting_duration_sec=scenario.voting_duration_sec,
        roll_duration_sec=scenario.roll_duration_sec,
        turns_played=scenario.turns_played,
        schema_version=2 if v2 else 1,
        turn_number=turn_number,
        node_id=node_id,
        branch_id=branch_id,
        branch_title=branch_title,
        objective=objective,
        ending_id=scenario.ending_id,
        situation=sit,
        location={
            "id": loc["id"],
            "title": loc["title"],
            "description": loc["description"],
            "features": list(loc.get("features") or []),
        }
        if loc
        else None,
        passages=visible_passages,
        quest_progress=quest_progress_view(document, state),
        revealed_clues=revealed_clues,
        public_facts=public_facts,
        npcs=visible_npcs,
        inventories=inventories,
    )


async def build_scenario_state(
    session: AsyncSession,
    scenario: ScenarioSession,
    user_id: str,
    *,
    now_fn: Any = now,
) -> dict[str, Any]:
    """Build per-user scenario state payload for WebSocket snapshots and scenario.state events."""
    from app.core.scenario_game.turns import round_view_for_user

    document = await load_scenario_document(session, scenario)
    pub = public_scenario_view(scenario, document)
    round_view = await round_view_for_user(session, scenario, user_id, now_fn=now_fn)
    if is_v2(document):
        ending_entry = v2_nodes_index(document).get(scenario.ending_id) if scenario.ending_id else None
        ending = ending_entry[1] if ending_entry else None
    else:
        ending = (
            next((e for e in document["adventure"]["endings"] if e["id"] == scenario.ending_id), None)
            if scenario.ending_id
            else None
        )
    return {
        "session_id": scenario.id,
        "status": scenario.status,
        "schema_version": pub.schema_version,
        "turn_number": pub.turn_number,
        "node_id": pub.node_id,
        "branch_id": pub.branch_id,
        "branch_title": pub.branch_title,
        "objective": pub.objective,
        **round_view,
        "collect_duration_sec": scenario.collect_duration_sec,
        "voting_duration_sec": scenario.voting_duration_sec,
        "roll_duration_sec": scenario.roll_duration_sec,
        "ending_id": scenario.ending_id,
        "ending_title": ending["title"] if ending else None,
        "ending_description": ending["description"] if ending else None,
        "ending_kind": ending["kind"] if ending else None,
        "situation": pub.situation,
        "location": pub.location,
        "passages": pub.passages,
        "quest_progress": pub.quest_progress.model_dump() if pub.quest_progress is not None else None,
        "revealed_clues": pub.revealed_clues,
        "public_facts": pub.public_facts,
        "npcs": pub.npcs,
        "inventories": pub.inventories,
    }
