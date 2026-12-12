// Кампания вне игры: создание по шагам, кабинет владельца, настройки мастера. Подписи вариантов приходят
// с сервера (/api/campaign-options), здесь только типы и то, что собирает запросы.
import type { InstanceOptions, ScenarioSummaryOut, VersionOut } from "./api.gen";

export interface Seat {
  id: string;
  role: "master" | "player";
  position: number;
  occupant_type: "human" | "agent" | "empty";
  user_id: string | null;
  user_name: string | null;
  agent_provider?: string | null;
}

export interface Brief {
  length?: string;
  threat?: string;
  pillars?: Record<string, string>;
  emotions?: string[];
  wishes?: string;
}

/** Кампания, как её видит участник (GET /api/campaigns/{id}). brief — только владельцу и мастеру. */
export interface Room {
  id: string;
  name: string;
  status: string;
  owner_id: string;
  is_owner: boolean;
  ruleset_id?: string;
  scenario?: ScenarioSummaryOut | null;
  my_seat_id: string | null;
  my_role: "master" | "player" | null;
  pack_id: string | null;
  difficulty: string;
  party_size_recommended: number;
  public_intro: string;
  settings: {
    turn_timeout_sec?: number;
    collect_window_sec?: number;
    spend_limit_usd?: number | null;
    excluded_themes?: string[];
    audio_enabled?: boolean;
    sfx_enabled?: boolean;
    scene_generation?: boolean;
    scene_generation_llm?: boolean;
    location_layouts?: boolean;
    location_layouts_llm?: boolean;
    tts_enabled?: boolean;
    tts_voice?: string | null;
    tts_provider?: string;
    leveling?: "xp" | "milestone";
    random_events?: "auto" | "manual";
    poster?: Poster | null;
    [k: string]: unknown;
  };
  brief: Brief | null;
  seats: Seat[];
  cover_url?: string | null;
  cover_thumbnail_url?: string | null;
}

export interface TtsVoiceOption {
  id: string;
  name: string;
  gender: "мужской" | "женский" | "универсальный";
  description: string;
}

export interface VoiceStudioProfile {
  id: string;
  name: string;
  kind?: "clone" | "design" | string;
  language?: string;
  instruct?: string;
  ref_text?: string;
  description?: string;
  is_demo?: number | boolean;
}

export const TTS_VOICES: TtsVoiceOption[] = [
  { id: "Fenrir", name: "Fenrir", gender: "мужской", description: "Глубокий, повествовательный тон (по умолчанию)" },
  { id: "Charon", name: "Charon", gender: "мужской", description: "Низкий, мрачный, таинственный" },
  { id: "Puck", name: "Puck", gender: "универсальный", description: "Живой, озорной, выразительный" },
  { id: "Kore", name: "Kore", gender: "женский", description: "Спокойный, мягкий, атмосферный" },
  { id: "Aoede", name: "Aoede", gender: "женский", description: "Мелодичный, драматический, эпический" },
];

export interface Poster {
  title?: string;
  tagline?: string;
  tags?: string[];
}

export interface BriefOptions {
  length: Record<string, string>;
  pillars: Record<string, string>;
  amounts: Record<string, string>;
  emotions: Record<string, string>;
  threat: Record<string, string>;
  max_emotions: number;
}

export type PersonaSettings = Record<string, string | number>;

export interface CampaignOptions {
  brief: BriefOptions;
  persona: Record<string, Record<string, string>> & { default: PersonaSettings };
  presets: { id: string; name: string; settings: PersonaSettings; style: string }[];
}

export interface Persona {
  id: string;
  name: string;
  settings: PersonaSettings;
  style: string;
}

export interface MasterCharacterSheet {
  text: string;
  fields: Record<string, string>;
  core: string[];
}

export interface MasterPreset {
  id: string;
  name: string;
  model_profile_id: string | null;
  model_profile_name: string | null;
  model_resolved: string | null;
  provider: string | null;
  persona_id: string | null;
  persona_preset: string | null;
  persona_settings: PersonaSettings | null;
  style: string | null;
  style_preview: string | null;
  character: MasterCharacterSheet | null;
  updated_at: string | null;
}

export interface ModelCheck {
  at?: string;
  ok?: boolean;
  latency_ms?: number;
  reply?: string;
  error?: string;
}

export interface ModelProfile {
  id: string;
  name: string;
  provider: "claude" | "gemini" | "local" | "deepseek";
  model: string;
  resolved_model: string | null;
  api_base: string | null;
  temperature: number;
  is_default: boolean;
  last_check: ModelCheck;
  campaigns: number;
}

export interface Provider {
  id: string;
  name?: string;
  title: string;
  key_env: string | null;
  key_set: boolean | null;
  main_model?: string | null;
  technical_model?: string | null;
  default_model?: string | null;
  api_base: string | null;
  is_active?: boolean;
}

export interface Pack {
  id: string;
  version: string;
  name: string;
  counts?: Record<string, number>;
  imported_at?: string;
  is_base?: boolean;
}

export const PROVIDER_RU: Record<string, string> = { claude: "Claude", gemini: "Gemini", deepseek: "DeepSeek", local: "LM Studio" };
export const ROLE_RU: Record<string, string> = { super_admin: "Суперадмин", admin: "Админ", player: "Игрок" };
export const DIFFICULTY_RU: Record<string, string> = {
  easy: "Лёгкая",
  normal: "Обычная",
  hard: "Сложная",
  deadly: "Смертельная",
};

export const LEVELING_RU: Record<string, string> = {
  xp: "По опыту",
  milestone: "По вехам сюжета",
};
export const LEVELING_HINT: Record<string, string> = {
  xp: "Опыт за побеждённых врагов, задачи и квесты делится поровну между героями; уровень растёт сам по таблице SRD.",
  milestone: "Опыт не копится: мастер поднимает уровень всему отряду на вехах сюжета.",
};

/** Выбор персоны в одном поле: своя из профиля, встроенная или никакой. */
export type PersonaPick = "" | `my:${string}` | `pre:${string}`;

export function personaBody(pick: PersonaPick): { persona_id?: string; preset?: string } {
  if (pick.startsWith("my:")) return { persona_id: pick.slice(3) };
  if (pick.startsWith("pre:")) return { preset: pick.slice(4) };
  return {};
}

// --- черновик новой кампании: живёт в браузере, пока кампания не создана ---

/** Опубликованное готовое приключение для мастера создания кампании (GET /api/modules). */
export interface PublishedModule {
  id: string;
  title: string;
  summary: string;
  levels: { start?: number | null; end?: number | null } | null;
  party_size: number | null;
  hooks: { id: string; title: string; text: string }[];
  maps: number;
}

export interface CampaignDraft {
  step: number;
  name: string;
  /** Откуда сюжет: своя анкета для архитектора или готовое приключение из библиотеки. */
  source: "plot" | "module";
  module_id: string;
  /** Опубликованное приключение автора (id версии) — вместо книги; запускается как снимок версии. */
  adventure_id: string;
  /** Зацепка книги для вступления; пусто — первая из книги. */
  module_hook: string;
  pack_id: string;
  difficulty: string;
  /** Рост уровней: по опыту SRD или по вехам сюжета. */
  leveling: "xp" | "milestone";
  players: number | null;
  /** "owner" — ведёт сам, иначе id профиля модели ("" — модель по умолчанию). */
  master: string;
  persona: PersonaPick;
  master_preset_id: string | null;
  master_character: MasterCharacterSheet | null;
  master_style: string;
  owner_plays: boolean;
  review: "master" | "auto";
  brief: Brief;
  excluded: string;
  public_intro: string;
  plan_now: boolean;
}

export const EMPTY_DRAFT: CampaignDraft = {
  step: 0,
  name: "",
  source: "plot",
  module_id: "",
  adventure_id: "",
  module_hook: "",
  pack_id: "",
  difficulty: "normal",
  leveling: "xp",
  players: null,
  master: "",
  persona: "pre:storyteller",
  master_preset_id: null,
  master_character: null,
  master_style: "",
  owner_plays: true,
  review: "master",
  brief: {},
  excluded: "",
  public_intro: "",
  plan_now: true,
};

export const WIZARD_STEPS = ["Мир", "Мастер", "Чего ждёте", "Вводная"] as const;

const DRAFT_KEY = "tf-campaign-draft";

export function loadDraft(userId: string): CampaignDraft | null {
  try {
    const raw = JSON.parse(localStorage.getItem(DRAFT_KEY) ?? "null");
    if (!raw || raw.user !== userId) return null;
    return { ...EMPTY_DRAFT, ...raw.draft };
  } catch {
    return null;
  }
}

export function saveDraft(userId: string, draft: CampaignDraft | null): void {
  try {
    if (draft) localStorage.setItem(DRAFT_KEY, JSON.stringify({ user: userId, draft }));
    else localStorage.removeItem(DRAFT_KEY);
  } catch {
    /* приватный режим: черновик живёт, пока открыта вкладка */
  }
}

export function splitThemes(s: string): string[] {
  return s
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean)
    .slice(0, 20);
}

/** Анкета без пустых полей: чего не выбрали, решает мастер. Средние доли не шлём — это и так по умолчанию. */
export function cleanBrief(b: Brief): Brief {
  const out: Brief = {};
  if (b.length) out.length = b.length;
  if (b.threat) out.threat = b.threat;
  const pillars = Object.fromEntries(Object.entries(b.pillars ?? {}).filter(([, v]) => v && v !== "mid"));
  if (Object.keys(pillars).length) out.pillars = pillars;
  if (b.emotions?.length) out.emotions = b.emotions;
  if (b.wishes?.trim()) out.wishes = b.wishes.trim();
  return out;
}

function masterBody(d: CampaignDraft): Record<string, unknown> {
  if (d.master === "owner") return { type: "owner" };
  const persona = personaBody(d.persona);
  return {
    type: "agent",
    ...(d.master ? { model_profile_id: d.master } : {}),
    ...(persona.preset ? { persona_preset: persona.preset } : {}),
    ...(persona.persona_id ? { persona_id: persona.persona_id } : {}),
    ...(d.master_style ? { style: d.master_style } : {}),
    ...(d.master_character ? { character: d.master_character } : {}),
    ...(d.master_preset_id ? { preset_id: d.master_preset_id } : {}),
  };
}

/** Выбрано приключение автора: кампания создаётся запуском его опубликованной версии. */
export function isAuthored(d: CampaignDraft): boolean {
  return d.source === "module" && !!d.adventure_id;
}

export function createBody(d: CampaignDraft): Record<string, unknown> {
  const owner = d.master === "owner";
  const master = masterBody(d);
  const module = d.source === "module" && d.module_id;
  return {
    name: d.name.trim(),
    ...(module
      ? { module_id: d.module_id, ...(d.module_hook ? { module_hook: d.module_hook } : {}), pack_id: null }
      : { pack_id: d.pack_id || null }),
    difficulty: d.difficulty,
    leveling: module ? "milestone" : d.leveling,
    ...(d.players ? { players: d.players } : {}),
    master,
    public_intro: d.public_intro,
    brief: cleanBrief(d.brief),
    excluded_themes: splitThemes(d.excluded),
    creation_rules: { review: d.review },
    owner_plays: !owner && d.owner_plays,
  };
}

/** Настройки стола для запуска версии приключения автора. Сюжет, мир и сложность — из версии. */
export function launchBody(d: CampaignDraft): InstanceOptions {
  const owner = d.master === "owner";
  return {
    name: d.name.trim(),
    players: d.players ?? 4,
    master: masterBody(d) as InstanceOptions["master"],
    owner_plays: !owner && d.owner_plays,
    excluded_themes: splitThemes(d.excluded),
    creation_rules: { review: d.review },
    leveling: d.leveling,
    public_intro: d.public_intro.trim() || null, // пусто — вступление автора
  };
}

/** По одной строке на проект — последняя версия; выбранная раньше старая версия остаётся в списке. */
export function latestAdventures(versions: VersionOut[], selectedId: string): VersionOut[] {
  const seen = new Set<string>();
  const latest = versions.filter((v) => !seen.has(v.project_id) && seen.add(v.project_id));
  const selected = versions.find((v) => v.id === selectedId);
  return selected && !latest.includes(selected) ? [...latest, selected] : latest;
}

/** Что мешает перейти дальше с шага: пустой список — можно. */
export function stepProblems(d: CampaignDraft, step: number): string[] {
  if (step === 0 && !d.name.trim()) return ["Назовите кампанию"];
  if (step === 0 && d.source === "module" && !d.module_id && !d.adventure_id) return ["Выберите приключение"];
  return [];
}
