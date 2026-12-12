"""Контракт событий WebSocket: какие события шлёт сервер и что лежит в их ``payload``.

Каждое событие сервера описано здесь моделью Pydantic. Из этих моделей собирается OpenAPI-схема приложения
(``app/contract.py``), а из неё — типы клиента (``web/src/lib/api.gen.ts``). Поэтому новое событие или новое
поле начинается здесь: без записи в ``SERVER_EVENTS`` тесты не пройдут, а клиент о нём не узнает.

В тестах ``envelope()`` проверяет каждое отправленное событие по его модели (``STRICT``), так что поле,
переименованное на сервере, ловится тестом сервера, а поле, которое клиент ждёт иначе, — проверкой типов клиента.

Поле ``x: T | None`` есть всегда и может быть null, ``x: T | None = None`` может и отсутствовать, а
``x: T = absent()`` либо отсутствует, либо не null. Модели ``_Strict`` не допускают лишних полей. Большие формы
(карточка сущности, схема места, ответ инструмента мастера) пока описаны открытыми моделями ``_Open``:
известные поля проверяются, новые пропускаются.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, create_model

from app.core.scenario_game.quest import QuestProgress
from app.core.scene_presentation import LocationPresentation
from app.core.views import CompanionPublic, HeroPublic, TurnEconomy, absent
from app.rules.universal.contracts import UniversalGameCard

# В тестах — True: каждое событие проверяется по своей модели (tests/conftest.py).
STRICT = False
# Нарушения контракта при STRICT: событие могло уйти из фоновой задачи, где исключение только пишется в лог,
# поэтому тест проверяет и этот список.
VIOLATIONS: list[str] = []


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")


class Option(_Strict):
    id: str
    label: str


# --- общие формы ---


class StandIn(_Strict):
    user_id: str = absent()
    name: str
    ai: bool = absent()


class PendingReply(_Strict):
    id: str
    created_at: str | None


class Turn(_Strict):
    round: int
    actor_id: str
    name: str
    seat_id: str | None
    deadline: float | None
    submitted: bool
    economy: TurnEconomy = absent()


class SceneContext(_Strict):
    location_id: str
    location_name: str | None = None
    presentation: dict[str, Any] | None = None


class ChatMessage(_Strict):
    """Сообщение чата. ``data`` — свободная форма: карточка броска, голосовая запись, место части отряда."""

    id: str
    seq: int
    kind: str
    seat_id: str | None
    author: str | None
    content: str
    whisper: bool
    data: dict[str, Any] | None
    created_at: str | None
    state: Literal["pending", "processing", "answered", "failed"] | None
    scene_context: SceneContext | None = None
    scope: Literal["public", "party", "private"] | None = None


class Vote(_Strict):
    vote_id: str
    seat_id: str
    subject: Literal["player", "master"]
    who: str
    hero: str | None
    options: list[Option]
    voters: list[str]
    voted: list[str]
    tally: dict[str, int]
    deadline: float


class ReactionPrompt(_Strict):
    prompt_id: str
    character_id: str
    trigger: str
    options: list[Option]
    expires_at: float


class SessionSummary(_Strict):
    recap: str
    events: list[str]
    quests: list[str]


class SceneEntity(_Open):
    id: str
    name: str
    kind: str
    zone: str


class OrderEntry(_Strict):
    id: str
    name: str
    initiative: int | None
    side: Literal["hero", "enemy", "ally"]
    seat_id: str | None = absent()
    out: str | None
    companions: list[CompanionPublic] = absent()


class PartyPart(_Strict):
    id: str | None
    place: str | None
    names: list[str]
    here: bool


class Place(_Strict):
    id: str
    name: str
    description: str = absent()


class Scene(_Open):
    mode: Literal["free", "combat"]
    round: int
    location: Place | None
    presentation: LocationPresentation | None = None
    party: list[PartyPart] = absent()
    entities: list[SceneEntity]
    order: list[OrderEntry] = absent()
    turn: Turn | None


class AudioAttribution(_Strict):
    author: str = absent()
    url: str = absent()
    license: str = absent()
    license_url: str = absent()


class AudioTrack(_Open):
    id: str
    title: str
    layer: str
    url: str
    gain_db: float
    attribution: AudioAttribution = absent()


class AudioState(_Open):
    enabled: bool
    v: int
    now: float
    music: AudioTrack | None
    cues: list[AudioTrack] = []


class AudioSfxReady(_Strict):
    event_id: str
    request_id: str
    asset_id: str
    track: AudioTrack
    duration_seconds: float
    place_id: str | None
    mode: str
    round: int
    now: float
    expires_at: float


class SeatState(_Strict):
    id: str
    role: Literal["master", "player"]
    position: int
    occupant_type: Literal["human", "agent", "empty"]
    user_name: str | None
    presence: Literal["online", "reconnecting", "offline"] | None
    stand_in: StandIn | None


class SnapshotCampaign(_Strict):
    id: str
    name: str
    status: Literal["lobby", "active", "paused", "ended"]
    public_intro: str
    ruleset_id: str = "universal"


class SnapshotSession(_Strict):
    id: str
    started_at: str


class SnapshotMe(_Strict):
    user_id: str
    seat_id: str | None
    role: Literal["master", "player"] | None
    is_owner: bool
    stand_in_for: list[str]


# --- payload событий ---


class ScenarioCard(_Strict):
    card_id: str
    user_id: str
    seat_id: str
    user_name: str | None = None
    character_id: str | None = None
    character_name: str | None = None
    text: str
    votes: int | None = None


class ScenarioMyEntry(_Strict):
    draft_text: str
    submitted_text: str | None = None
    submitted: bool
    vote_card_id: str | None = None
    voted: bool


class ScenarioDecisionPublic(_Strict):
    kind: str
    action_summary: str | None = None
    actor_character_id: str | None = None
    actor_name: str | None = None
    trait: str | None = None
    difficulty: int | None = None
    risk: str | None = None
    narration: str | None = None


class ScenarioRollResult(_Open):
    natural: int
    modifier: int
    total: int
    difficulty: int
    success: bool
    critical: bool = False
    critical_failure: bool = False
    trait: str
    actor_character_id: str | None = None
    actor_name: str | None = None
    auto_rolled: bool = False


class ScenarioNamedRef(_Strict):
    id: str
    title: str
    description: str


class ScenarioLocationView(_Strict):
    id: str
    title: str
    description: str
    features: list[str]


class ScenarioPassageView(_Strict):
    id: str
    title: str
    description: str
    to_location_id: str
    to_location_title: str
    open: bool


class ScenarioNpcView(_Strict):
    id: str
    title: str
    description: str
    role: str
    attitude: int


class ScenarioItemView(_Strict):
    id: str
    title: str
    description: str


class ScenarioStatePayload(_Strict):
    session_id: str
    status: str
    schema_version: int = 1
    turn_number: int | None = None
    node_id: str | None = None
    branch_id: str | None = None
    branch_title: str | None = None
    objective: str | None = None
    round_number: int
    round_kind: Literal["intro", "turn"] = "turn"
    party_name: str | None = None
    phase: str
    scene_message_id: str | None = None
    scene_ready_count: int = 0
    scene_ready: bool = False
    server_now: str
    deadline_at: str | None
    turns_played: int
    turn_limit: int | None = None
    collect_duration_sec: int
    voting_duration_sec: int
    roll_duration_sec: int
    is_participant: bool
    participants_count: int
    submitted_count: int
    voted_count: int
    my_entry: ScenarioMyEntry | None
    cards: list[ScenarioCard]
    selected_card_id: str | None
    selected_user_id: str | None
    can_roll: bool
    decision: ScenarioDecisionPublic | None
    roll_result: ScenarioRollResult | None
    ending_id: str | None
    ending_title: str | None
    ending_description: str | None
    ending_kind: str | None
    situation: ScenarioNamedRef | None
    location: ScenarioLocationView | None
    passages: list[ScenarioPassageView]
    quest_progress: QuestProgress | None = None
    revealed_clues: list[ScenarioNamedRef]
    public_facts: list[ScenarioNamedRef]
    npcs: list[ScenarioNpcView]
    inventories: dict[str, list[ScenarioItemView]]


class StateSnapshot(_Strict):
    protocol: int
    master_stage: str | None = None
    campaign: SnapshotCampaign
    session: SnapshotSession | None
    me: SnapshotMe
    seats: list[SeatState]
    votes: list[Vote]
    turn: Turn | None
    reaction: ReactionPrompt | None
    summary: SessionSummary | None
    heroes: list[HeroPublic]
    scene: Scene
    audio: AudioState | None
    actions: list[str]
    blocked: dict[str, str]
    pending: PendingReply | None
    messages: list[ChatMessage]
    replay: bool
    collect_window_sec: int
    scenario: ScenarioStatePayload | None = None


class StateActions(_Strict):
    actions: list[str]
    blocked: dict[str, str]
    pending: PendingReply | None
    as_seat: str = absent()


class AuthOk(_Strict):
    user_id: str
    name: str


class Empty(_Strict):
    pass


class Error(_Strict):
    code: str
    message: str


class CampaignPlan(_Strict):
    plan: dict[str, Any]
    poster: Any = None
    public_intro: str


class CampaignStatusChanged(_Strict):
    status: Literal["lobby", "active", "paused", "ended"]


class Epilogue(_Open):
    chronicle: str


class CharacterBonds(_Strict):
    character_id: str
    bonds: dict[str, Any]


class CharacterReviewFailed(_Strict):
    character_id: str
    error: str
    attempt_id: str = absent()


class CharacterReviewStarted(_Strict):
    character_id: str
    attempt_id: str
    started_at: str


class CharacterReviewed(_Strict):
    status: str
    comment: str | None
    character: UniversalGameCard = absent()
    attempt_id: str = absent()


class CharacterSheet(_Strict):
    character: UniversalGameCard
    event_id: str | None = absent()


class CharacterUpdated(_Strict):
    character: HeroPublic


class EntityCard(_Open):
    id: str
    error: str = absent()
    memory: bool = absent()  # карточка по памяти: вещь сейчас не видна, нынешнего состояния нет


class KnowledgeRevealed(_Strict):
    entity_id: str | None
    name: str | None
    level: Any = None


class MapChanged(_Strict):
    place_id: str = absent()


class MapPlace(_Strict):
    id: str
    name: str
    parent_id: str | None
    status: Literal["here", "visited", "known"]


class MapHere(_Strict):
    id: str
    name: str
    description: str | None


class MapExit(_Strict):
    id: str | None
    room_ref: str | None = None
    name: str
    via: str | None
    bearing: str | None
    visited: bool
    kind: str | None = None
    state: str | None = None
    width: int | None = None
    passage_ref: str | None = None
    cells: list[list[int]] | None = None


class MapLink(_Strict):
    a: str
    b: str
    label: str | None


class MapHero(_Strict):
    id: str
    name: str
    mine: bool
    zone: str | None
    bearing: str | None
    elevation: str
    cover: str
    cell: tuple[int, int] | None
    down: bool


class MapContainer(_Strict):
    open: bool
    locked: bool
    contents: Literal["unexamined", "pending", "ready", "blocked"]


class MapThing(_Strict):
    id: str
    name: str
    type: Literal["creature", "npc", "item", "landmark"]
    visual_key: str | None = None
    zone: str | None
    zone_name: str | None
    bearing: str | None
    elevation: str
    cover: str
    cell: tuple[int, int] | None
    condition: str | None = None
    companion_of: str | None = None
    container: MapContainer | None = absent()  # контейнер: доступ и состояние содержимого (поставка 6)


class MapArea(_Strict):
    id: str
    name: str
    zone: str | None
    bearing: str | None
    radius_ft: int


class MapToken(_Strict):
    id: str
    name: str
    mine: bool
    room: str
    x: float
    y: float
    down: bool
    type: Literal["hero", "creature", "npc", "item", "landmark"] = absent()
    cell: tuple[int, int] = absent()
    visual_key: str | None = None


class MapBookRoom(_Strict):
    number: str
    x: float
    y: float
    status: Literal["here", "visited", "known"]
    name: str | None
    cells: list[list[int]] = absent()


class MapBookGrid(_Strict):
    cols: int
    rows: int
    left: float
    top: float
    right: float
    bottom: float


class MapBook(_Strict):
    module_id: str
    map_id: str
    name: str
    grid: MapBookGrid | None
    here: str | None
    rooms: list[MapBookRoom]
    tokens: list[MapToken]


class MapSketchExit(_Strict):
    name: str
    side: Literal["n", "e", "s", "w"]
    at: int
    kind: str
    state: str | None = None
    to: str | None = None
    room_ref: str | None = None
    beyond: str | None = None
    hidden: bool = False
    width: int | None = None  # участок комплекса: ширина проёма, живой проход и клетки проёма
    passage_ref: str | None = None
    cells: list[list[int]] | None = None
    route_ref: str | None = None  # authored geography route; travel by it, not by a Blueprint passage


class MapSketchFeature(_Strict):
    id: str | None = None
    entity_id: str | None = None
    entity_type: str | None = None
    visual_key: str | None = None
    name: str
    kind: str
    cells: list[list[int]]
    cover: str | None = None
    hidden: bool = False
    solid: bool = False
    access_sides: list[Literal["n", "e", "s", "w"]] | None = None


class MapSketchEdge(_Strict):
    side: Literal["n", "e", "s", "w"]
    start: int
    length: int
    meaning: Literal["obstacle", "continuation", "boundary"]


class MapSketchTerrain(_Strict):
    kind: Literal["road", "path", "stream", "bridge"]
    cells: list[list[int]]


class MapUnplacedExit(_Strict):
    name: str
    to: str | None = None
    room_ref: str | None = None


class MapSketch(_Strict):
    edit_rev: int | None = None
    placement_rev: int | None = None
    shape: str
    cols: int
    rows: int
    party: tuple[int, int]
    walls: list[list[int]]
    mask: list[str] | None = None
    edges: list[MapSketchEdge] | None = None
    terrain: list[MapSketchTerrain] | None = None
    material: str | None = None
    environment: str | None = None
    exits: list[MapSketchExit]
    features: list[MapSketchFeature]
    book: bool = False
    unplaced_exits: list[MapUnplacedExit] = absent()


class MapKnownArea(_Strict):
    id: str
    name: str
    offset: tuple[int, int]
    level: int
    status: Literal["here", "remembered", "prepared"]
    revision: int
    observed_at: datetime | None = None
    sketch: MapSketch
    disclosed_to: list[str] | None = None


class MapLocationPlan(_Strict):
    root_id: str
    here_id: str | None
    areas: list[MapKnownArea]


class MapSceneToken(_Strict):
    id: str
    name: str
    type: Literal["hero", "creature", "npc", "item", "landmark"]
    visual_key: str | None = None
    companion_of: str | None = None
    mine: bool
    down: bool
    zone: str | None
    bearing: str | None
    cell: tuple[int, int] | None
    companion_of: str | None = None


class MapState(_Strict):
    here: MapHere | None
    around: list[MapThing]
    scene_view: list[MapSceneToken]
    party: list[MapHero]
    areas: list[MapArea]
    mode: Literal["free", "combat"]
    exits: list[MapExit]
    places: list[MapPlace]
    links: list[MapLink]
    bearings: dict[str, str]
    sketch: MapSketch | None
    book: MapBook | None
    location_map: MapLocationPlan | None = None
    request_id: str | None = None
    as_seat: str | None = None


class MapStepResult(_Open):
    request_id: str | None
    ok: bool


class MapTraverseResult(_Open):
    request_id: str | None
    ok: bool
    moved: bool = False
    reason: str | None = None
    error: str | None = None
    area_id: str | None = None
    area: str | None = None
    passage: str | None = None
    cell: tuple[int, int] | None = None
    from_cell: tuple[int, int] | None = None


class MasterStatus(_Strict):
    stage: str


class MessageChunk(_Strict):
    id: str
    seq: int
    seat_id: str | None
    kind: str
    chunk: str
    reset: bool = absent()
    scene_context: SceneContext | None = None
    scope: Literal["public", "party", "private"] | None = None


class MessageNotice(_Strict):
    text: str
    message_id: str


class MessageRejected(_Strict):
    reason: str
    client_id: str | None = None
    text: str = absent()


class MessageState(_Strict):
    ids: list[str]
    state: Literal["pending", "processing", "answered", "failed"]


class MessageWithdrawn(_Strict):
    id: str
    seq: int = absent()
    text: str = absent()


class PresenceChanged(_Strict):
    seat_id: str
    status: Literal["online", "reconnecting", "offline"]


class SeatChanged(_Strict):
    seat_id: str


class StatExplained(_Open):
    stat: str
    character_id: str
    error: str = absent()


# Тип события → модель его payload. Порядок — по алфавиту, как события видит клиент.
SERVER_EVENTS: dict[str, type[BaseModel]] = {
    "audio.sfx_ready": AudioSfxReady,
    "audio.state": AudioState,
    "auth.ok": AuthOk,
    "campaign.deleted": Empty,
    "campaign.epilogue": Epilogue,
    "campaign.plan": CampaignPlan,
    "character.bonds": CharacterBonds,
    "character.review_failed": CharacterReviewFailed,
    "character.review_started": CharacterReviewStarted,
    "character.reviewed": CharacterReviewed,
    "character.sheet": CharacterSheet,
    "character.updated": CharacterUpdated,
    "entity.card": EntityCard,
    "error": Error,
    "knowledge.revealed": KnowledgeRevealed,
    "map.changed": MapChanged,
    "map.state": MapState,
    "map.step.result": MapStepResult,
    "map.traverse.result": MapTraverseResult,
    "master.status": MasterStatus,
    "message.chunk": MessageChunk,
    "message.new": ChatMessage,
    "message.notice": MessageNotice,
    "message.rejected": MessageRejected,
    "message.state": MessageState,
    "message.withdrawn": MessageWithdrawn,
    "pong": Empty,
    "presence.changed": PresenceChanged,
    "scenario.state": ScenarioStatePayload,
    "scene.updated": Scene,
    "seat.changed": SeatChanged,
    "session.ended": CampaignStatusChanged,
    "session.paused": CampaignStatusChanged,
    "session.started": CampaignStatusChanged,
    "session.summary": SessionSummary,
    "stat.explained": StatExplained,
    "state.actions": StateActions,
    "state.snapshot": StateSnapshot,
}


def _envelope_model(type_: str, payload: type[BaseModel]) -> type[BaseModel]:
    name = "Event_" + type_.replace(".", "_")
    return create_model(
        name,
        __base__=_Strict,
        type=(Literal[type_], ...),  # type: ignore[valid-type]
        campaign_id=(str | None, ...),
        seq=(int | None, ...),
        payload=(payload, ...),
    )


EVENT_MODELS = [_envelope_model(t, m) for t, m in SERVER_EVENTS.items()]


# Любое событие сервера: объединение по полю ``type`` (в схеме — ServerEvent).
ServerEvent = Annotated[Union[tuple(EVENT_MODELS)], Field(discriminator="type")]  # noqa: UP007


class UnknownEvent(ValueError):
    pass


def check(type_: str, payload: dict[str, Any]) -> None:
    """Проверка события по контракту (только при ``STRICT``)."""
    model = SERVER_EVENTS.get(type_)
    try:
        if model is None:
            raise UnknownEvent(f"событие {type_!r} не описано в app/gateway/protocol.py")
        model.model_validate(payload)
    except ValueError as e:
        VIOLATIONS.append(f"{type_}: {e}")
        raise
