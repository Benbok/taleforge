"""Схемы REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat

Name = Field(min_length=2, max_length=64, pattern=r"^[\w .\-]+$")
Password = Field(min_length=6, max_length=128)


class Out(BaseModel):
    """Ответ REST: сервер всегда отдаёт все поля, поэтому и поля со значением по умолчанию в схеме для клиента
    обязательные (иначе в типах клиента они стали бы ``x?: T``)."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class LoginIn(BaseModel):
    name: str
    password: str


class SignupIn(BaseModel):
    name: str = Name
    password: str = Password


class RegisterByInviteIn(BaseModel):
    name: str = Name
    password: str = Password


class TokenOut(Out):
    token: str
    user: UserOut


class UserOut(Out):
    id: str
    name: str
    platform_role: Literal["super_admin", "admin", "player"]
    menu_music: MenuMusicPreferences


class MenuMusicPreferences(Out):
    enabled: bool = True
    volume: float = Field(default=0.2, ge=0, le=1)


class MenuMusicPreferencesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool = True
    volume: StrictFloat = Field(default=0.2, ge=0, le=1)


class UserCreateIn(BaseModel):
    name: str = Name
    password: str = Password
    platform_role: Literal["admin", "player"] = "admin"


Provider = Literal["claude", "gemini", "local", "deepseek"]
TtsProvider = Literal["gemini", "voicestudio"]  # облачный и локальный синтез речи (app/agents/voicing.py)


Amount = Literal["low", "mid", "high"]


class BriefIn(BaseModel):
    """Анкета кампании (app/core/brief.py). Все поля необязательны: без ответа генератор решает сам."""

    length: Literal["oneshot", "short", "long"] | None = None
    pillars: dict[Literal["combat", "exploration", "social", "mystery", "puzzles"], Amount] = Field(
        default_factory=dict
    )
    emotions: list[Literal["heroism", "fear", "mystery", "tragedy", "humor", "adventure", "moral"]] = Field(
        default_factory=list, max_length=3
    )
    threat: Literal["personal", "regional", "world"] | None = None
    wishes: str = Field(default="", max_length=1000)


class PersonaSettingsIn(BaseModel):
    """Характер подачи ИИ-мастера (app/core/personas.py). Механику и сложность не меняет."""

    seriousness: int = Field(default=4, ge=1, le=5)
    humor: Literal["none", "dry", "light", "absurd"] = "dry"
    darkness: int = Field(default=3, ge=1, le=5)
    verbosity: Literal["short", "medium", "long"] = "medium"
    pace: Literal["fast", "even", "slow"] = "even"
    manner: Literal["narrator", "theatrical", "chronicler", "referee"] = "narrator"
    harshness: int = Field(default=3, ge=1, le=5)
    notes: str = Field(default="", max_length=500)


class MasterPersonaIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    settings: PersonaSettingsIn = PersonaSettingsIn()


class MasterPersonaPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    settings: PersonaSettingsIn | None = None


class MasterPersonaOut(Out):
    id: str
    name: str
    settings: dict
    style: str
    updated_at: datetime | None = None


class CanonEntryOut(Out):
    """Запись журнала канона: что мастер сам завёл в мир по ходу игры."""

    event_id: str
    at: datetime | None = None
    tool: str
    kind: str
    name: str
    subject_id: str | None = None
    reason: str | None = None
    turn_id: str | None = None


class CanonJournalOut(Out):
    entries: list[CanonEntryOut]


class PersonaChoiceIn(BaseModel):
    """Выбор персоны мастера: своя из профиля (persona_id), встроенная (preset) или настройки напрямую.
    style — дополнение своими словами поверх персоны."""

    persona_id: str | None = None
    preset: str | None = None
    settings: PersonaSettingsIn | None = None
    style: str | None = Field(default=None, max_length=2000)


class CampaignPersonaOut(Out):
    name: str | None
    source: str | None  # profile | preset | custom | legacy
    settings: dict | None
    style: str | None
    master_preset_id: str | None = None  # пресет мастера, применённый к столу или сохранённый из него


class MasterCharacterIn(BaseModel):
    text: str = Field(default="", max_length=4000)
    fields: dict[str, str] = Field(default_factory=dict)
    core: list[str] | None = None


class MasterIn(BaseModel):
    """ИИ-мастер: профиль модели из админки (model_profile_id) или явные провайдер и модель.
    Без того и другого берётся профиль по умолчанию, а если его нет — Claude."""

    type: Literal["owner", "agent"] = "agent"
    model_profile_id: str | None = None
    provider: Provider | None = None
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    style: str | None = Field(default=None, max_length=2000)
    persona_id: str | None = None
    persona_preset: str | None = None
    persona: PersonaSettingsIn | None = None
    character: MasterCharacterIn | None = None
    preset_id: str | None = None


class MasterPresetIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    model_profile_id: str | None = None
    persona_id: str | None = None
    persona_preset: str | None = None
    persona_settings: PersonaSettingsIn | None = None
    style: str | None = Field(default=None, max_length=2000)
    character: MasterCharacterIn | None = None


class MasterPresetPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    model_profile_id: str | None = None
    persona_id: str | None = None
    persona_preset: str | None = None
    persona_settings: PersonaSettingsIn | None = None
    style: str | None = Field(default=None, max_length=2000)
    character: MasterCharacterIn | None = None


class MasterPresetSaveFromCampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    preset_id: str | None = None


class MasterPresetOut(Out):
    id: str
    name: str
    model_profile_id: str | None = None
    model_profile_name: str | None = None
    model_resolved: str | None = None
    provider: str | None = None
    persona_id: str | None = None
    persona_preset: str | None = None
    persona_settings: dict | None = None
    style: str | None = None
    style_preview: str | None = None
    character: dict | None = None
    updated_at: datetime | None = None


class MasterModelIn(BaseModel):
    """Смена модели ИИ-мастера у существующей кампании."""

    model_profile_id: str | None = None
    provider: Provider | None = None
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)


class MasterModelOut(Out):
    provider: str
    model: str
    resolved_model: str | None
    temperature: float
    api_base: str | None
    model_profile_id: str | None
    model_profile_name: str | None


class ModelProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    provider: Provider
    model: str = Field(default="", max_length=128)
    api_base: str | None = Field(default=None, max_length=255, pattern=r"^https?://\S+$")
    temperature: float = Field(default=0.8, ge=0, le=2)
    is_default: bool = False


class ModelProfilePatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    provider: Provider | None = None
    model: str | None = Field(default=None, max_length=128)
    api_base: str | None = Field(default=None, max_length=255, pattern=r"^https?://\S+$")
    temperature: float | None = Field(default=None, ge=0, le=2)
    is_default: bool | None = None


class ModelProfileOut(Out):
    id: str
    name: str
    provider: str
    model: str
    resolved_model: str | None
    api_base: str | None
    temperature: float
    is_default: bool
    created_by_name: str | None
    last_check: dict
    campaigns: int
    updated_at: datetime


class ModelCheckIn(BaseModel):
    """Проверка ещё не сохранённой модели из формы."""

    provider: Provider
    model: str = Field(default="", max_length=128)
    api_base: str | None = Field(default=None, max_length=255, pattern=r"^https?://\S+$")


class ProviderOut(Out):
    id: str
    title: str
    key_env: str | None
    key_set: bool | None
    main_model: str | None
    technical_model: str | None
    api_base: str | None
    is_active: bool


class ProfileOut(Out):
    user: UserOut
    created_at: datetime
    stats: dict
    can_manage_models: bool
    can_manage_users: bool


class MePatchIn(BaseModel):
    name: str = Name


class PasswordIn(BaseModel):
    old_password: str
    new_password: str = Password


class UserRoleIn(BaseModel):
    platform_role: Literal["super_admin", "admin", "player"]


class CreationRulesIn(BaseModel):
    """Настройки создания персонажа (раздел 5.1)."""

    ability_methods: list[Literal["standard_array", "point_buy", "roll"]] = Field(
        default=["standard_array", "point_buy", "roll"], min_length=1
    )
    start_level: int = Field(default=1, ge=1, le=20)
    review: Literal["master", "auto"] = "master"


class NarrativeSettingsIn(BaseModel):
    mode: Literal["strict", "adaptive"] = "strict"
    policy_version: str | None = None


class NarrativeSettingsOut(Out):
    mode: Literal["strict", "adaptive"] = "strict"
    policy_version: str | None = None


class NarrativePreparationStatusOut(Out):
    status: Literal["pending", "preparing", "ready", "failed"]
    error: str | None = None


class CampaignCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    pack_id: str | None = None
    pack_version: str | None = None
    difficulty: Literal["easy", "normal", "hard", "deadly"] = "normal"
    players: int | None = Field(default=None, ge=1, le=6)
    master: MasterIn = MasterIn()
    public_intro: str = Field(default="", max_length=10000)
    turn_timeout_sec: int = Field(default=300, ge=30, le=300)
    spend_limit_usd: float | None = Field(default=None, ge=0)
    collect_window_sec: int = Field(default=60, ge=0, le=300, description="окно сбора реплик до ответа мастера")
    excluded_themes: list[str] = Field(default_factory=list, max_length=20)
    brief: BriefIn = BriefIn()
    creation_rules: CreationRulesIn = CreationRulesIn()
    leveling: Literal["xp", "milestone"] = Field(
        default="xp", description="рост уровней: xp — по опыту SRD, milestone — по вехам сюжета"
    )
    test_mode: bool = Field(default=False, description="тестовая кампания: видны черновые записи пакета")
    narrative_mode: Literal["strict", "adaptive"] = Field(default="adaptive", description="Режим адаптации сюжета")
    narrative: NarrativeSettingsIn | None = None
    module_id: str | None = Field(default=None, description="готовое приключение вместо анкеты и пакета мира")
    module_hook: str | None = Field(default=None, max_length=32, description="зацепка книги для вступления")
    owner_plays: bool = Field(default=True, description="владелец, если он не мастер, сразу занимает место игрока")
    tts_provider: str = Field(default="gemini", description="TTS Provider")
    tts_enabled: bool = Field(default=True, description="TTS Enabled")
    tts_voice: str | None = Field(default=None, max_length=32, description="голос озвучки мастера (TTS)")
    # каналы озвучки (app/agents/voicing.py): не заданы — умолчания кампании
    tts_line_enabled: bool | None = None
    tts_line_provider: TtsProvider | None = None
    tts_line_voice: str | None = Field(default=None, max_length=32)
    tts_text_enabled: bool | None = None
    tts_text_provider: TtsProvider | None = None
    tts_text_voice: str | None = Field(default=None, max_length=32)
    tts_intro_enabled: bool | None = None  # вступление и знакомство героев, всегда облако
    tts_intro_voice: str | None = Field(default=None, max_length=32)


class CampaignPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    public_intro: str | None = Field(default=None, max_length=10000)
    narrative_mode: Literal["strict", "adaptive"] | None = Field(default=None, description="Режим адаптации сюжета")
    narrative: NarrativeSettingsIn | None = None
    difficulty: Literal["easy", "normal", "hard", "deadly"] | None = None
    turn_timeout_sec: int | None = Field(default=None, ge=30, le=300)
    spend_limit_usd: float | None = Field(default=None, ge=0)
    collect_window_sec: int | None = Field(default=None, ge=0, le=300)
    excluded_themes: list[str] | None = Field(default=None, max_length=20)
    audio_enabled: bool | None = None  # звуковое сопровождение ИИ-мастера
    sfx_enabled: bool | None = None  # локальная генерация; сохранённые эффекты доступны отдельно
    tts_provider: str | None = Field(default=None, max_length=32)
    tts_enabled: bool | None = None  # озвучка реплик мастера (TTS)
    tts_voice: str | None = Field(default=None, max_length=32)  # голос озвучки мастера (TTS)
    # каналы озвучки (app/agents/voicing.py): реплика и весь текст мастера, у каждого свой источник и голос
    tts_line_enabled: bool | None = None
    tts_line_provider: TtsProvider | None = None
    tts_line_voice: str | None = Field(default=None, max_length=32)
    tts_text_enabled: bool | None = None
    tts_text_provider: TtsProvider | None = None
    tts_text_voice: str | None = Field(default=None, max_length=32)
    tts_intro_enabled: bool | None = None  # вступление и знакомство героев, всегда облако
    tts_intro_voice: str | None = Field(default=None, max_length=32)
    leveling: Literal["xp", "milestone"] | None = None  # рост уровней: по опыту или по вехам
    # случайности: auto — сервер сам проверяет их по игровому времени, manual — только когда бросает мастер
    random_events: Literal["auto", "manual"] | None = None
    scene_generation: bool | None = None
    scene_generation_llm: bool | None = None  # имена и описания сцены от технической модели
    location_layouts: bool | None = None  # места каркаса с пространством становятся комплексами при развороте
    location_layouts_llm: bool | None = None  # устройство места предлагает техническая модель
    location_layout_templates: bool | None = None  # проверенные заготовки перед модельной генерацией
    brief: BriefIn | None = None
    turn_limit: int | None = Field(default=None, ge=1, le=500, strict=True)
    collect_duration_sec: int | None = Field(default=None, ge=1, le=3600, strict=True)
    voting_duration_sec: int | None = Field(default=None, ge=1, le=3600, strict=True)
    roll_duration_sec: int | None = Field(default=None, ge=1, le=3600, strict=True)


class SeatOut(Out):
    id: str
    role: Literal["master", "player"]
    position: int
    occupant_type: Literal["human", "agent", "empty"]
    user_id: str | None
    user_name: str | None
    agent_provider: str | None = None


class ScenarioSummaryOut(Out):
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


class CampaignOut(Out):
    id: str
    name: str
    status: Literal["lobby", "active", "paused", "ended"]
    owner_id: str
    is_owner: bool
    my_seat_id: str | None
    my_role: Literal["master", "player"] | None
    ruleset_id: str
    ruleset_version: str
    pack_id: str | None
    pack_version: str | None
    difficulty: str
    party_size_recommended: int
    public_intro: str
    settings: dict
    brief: dict | None = None  # анкета: только владельцу и мастеру, в пожеланиях могут быть спойлеры
    seats: list[SeatOut]
    created_at: datetime
    cover_url: str | None = None  # последняя готовая обложка мира; файл отдаётся только участникам
    cover_thumbnail_url: str | None = None
    scenario: ScenarioSummaryOut | None = None


class InviteCreateIn(BaseModel):
    expires_in_hours: int | None = Field(default=72, ge=1, le=24 * 90)
    max_uses: int | None = Field(default=None, ge=1, le=6)


class InviteOut(Out):
    token: str
    url: str
    campaign_id: str
    expires_at: datetime | None
    max_uses: int | None
    uses: int
    revoked: bool


class InvitePreviewOut(Out):
    campaign_name: str
    public_intro: str
    free_seats: int
    valid: bool
    problem: str | None
    pack_id: str | None = None


class SecretsIn(BaseModel):
    setting: dict | None = None
    plot: dict | None = None


TokenOut.model_rebuild()
