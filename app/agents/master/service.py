"""ИИ-мастер: ход от реплик игроков до повествования (ТЗ, разделы 5, 7, 7.1, 9).

Ход мастера:
1. Сбор реплик. Мастер отвечает на пакет: когда написали все игроки с персонажами или истекло окно сбора.
2. Фаза решения. Модель видит таблицу сцены из БД и вызывает инструменты (не больше 8). Каждый вызов проверяет
   валидатор, результат с кубиками возвращается модели. Контракт намерения: на каждое действие игрока нужен
   вызов или явный отказ; если модель промолчала, её просят ещё раз, потом код сам фиксирует отказ.
3. Фаза повествования. Отдельный запрос без инструментов: только результаты хода и сцена.
4. Аудитор разметки. Сущности в тексте размечены [[id|текст]]; id не из реестра — повтор, затем разметка снимается.
5. Транзакция хода. События, шёпоты и повествование фиксируются вместе. Сбой — откат всего хода.

Не вошли в этап 3: парсер намерений и маршрутизатор механик (этап 4), сводки и поиск по правилам (этап 5).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.agents import voiceover, voicing
from app.agents.llm import LLM
from app.agents.tts import MARKUP_RE, TTSRateLimited
from app.core.scenario_game.journal import journal_text
from app.core.scenario_game.slides import journal_audio_for, journal_slides, slide_voice_key
from app.core.world_generation.service import Orchestrator
from app.db.models import Campaign, Message
from app.gateway.coordination import Coordination, InMemoryCoordination
from app.rules.dice import Dice

log = logging.getLogger(__name__)
GEMINI_WHOLE_TURN_CHARS = 1800


class MasterService:
    """Сервис контекста ИИ и вспомогательных задач (Студия, генерация героев, озвучка, локи кампаний)."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker,
        bus,
        llm: LLM,
        dice_factory=Dice,
        media_dir: Path | None = None,
        tts: Any = None,
        coordination: Coordination | None = None,
        narrative_preparer: Any = None,
    ):
        self.maker = sessionmaker
        self.review_process_id = uuid.uuid4().hex
        self._reviews: dict[tuple[str, str], str] = {}
        self.maker.configure(
            info={
                **(self.maker.kw.get("info") or {}),
                "review_process_id": self.review_process_id,
                "review_running": self._reviews,
            }
        )
        self.bus = bus
        self.llm = llm
        self.dice_factory = dice_factory
        self.media_dir = media_dir
        self.tts = tts
        # замки кампаний и открытые кнопки реакций: единственное место, которое меняется, когда серверов станет
        # больше одного (app/gateway/coordination.py)
        self.coordination = coordination or InMemoryCoordination()
        # исполнитель подготовок мира: ход ждёт его перед описанием, восстановитель доводит активированные фазы
        self.preparer = Orchestrator(self.coordination, bus, dice_factory=dice_factory, llm=llm)
        self.narrative_preparer = narrative_preparer
        self._tasks: dict[str, asyncio.Task] = {}
        self._background: set[asyncio.Task] = set()
        self._voicing: set[tuple[str, int | None]] = set()
        self._slide_requests: dict[str, dict[int, None]] = {}
        self.presence = None

    def turn_lock(self, cid: str) -> asyncio.Lock:
        return self.coordination.turn_lock(cid)

    def intro_lock(self, cid: str) -> asyncio.Lock:
        return self.coordination.intro_lock(cid)

    def narration_voice(self, campaign: Campaign) -> voicing.Channel | None:
        settings = voicing.master_settings(campaign.settings)
        if not settings["tts_enabled"] or self.tts is None or self.media_dir is None:
            return None
        provider = settings["tts_provider"]
        engine = self.tts.get_engine(provider)
        return voicing.Channel(provider, settings["tts_voice"]) if engine.enabled else None

    def schedule_message_audio(self, message_id: str, *, force: bool = False) -> None:
        self._spawn(self.voice_message(message_id, force=force))

    def schedule_slide_audio(self, message_id: str, slide: int) -> None:
        """Общая очередь игроков для одного ответа мастера."""
        if message_id in self._slide_requests:
            self._slide_requests[message_id].setdefault(slide, None)
            return
        self._slide_requests[message_id] = {slide: None}
        self._spawn(self._voice_slide_queue(message_id, slide))

    async def _voice_slide_queue(self, message_id: str, start: int) -> None:
        requested = self._slide_requests[message_id]
        try:
            async with self.maker() as s:
                msg = await s.get(Message, message_id)
                if msg is None:
                    return
                count = len(journal_slides(msg.data))
            processed: set[int] = set()
            next_slide = start + 1
            # Просьба игрока идёт перед фоновой работой; текущий синтез продолжается.
            while True:
                slide = next(iter(requested), None)
                if slide is None:
                    while next_slide < count and next_slide in processed:
                        next_slide += 1
                    if next_slide >= count:
                        break
                    slide = next_slide
                requested.setdefault(slide, None)
                await self.voice_message(message_id, slide)
                requested.pop(slide, None)
                processed.add(slide)
                next_slide = min(next_slide, slide + 1)
        finally:
            self._slide_requests.pop(message_id, None)

    async def voice_message(self, message_id: str, slide: int | None = None, *, force: bool = False) -> None:
        """Озвучивает опубликованный текст мастера и прикрепляет записи по мере готовности."""
        key = (message_id, slide)
        if key in self._voicing:
            return
        self._voicing.add(key)
        try:
            async with self.maker() as s:
                msg = await s.get(Message, message_id)
                if msg is None or msg.kind != "narration":
                    return
                data = msg.data or {}
                if slide is None:
                    if not force and data.get("voice_parts"):
                        return
                    journal = data.get("journal")
                    if isinstance(journal, list):
                        text = journal_text([b for b in journal if b.get("role") != "hero"])
                    else:
                        text = msg.content
                    if not text.strip():
                        return
                else:
                    slides = journal_slides(data)
                    recording = journal_audio_for(data, slides).get(str(slide), {})
                    if not 0 <= slide < len(slides) or recording.get("voice") or slides[slide].get("role") == "hero":
                        return
                    text = slides[slide]["text"]
                    slide_key = slide_voice_key(text)
                campaign = await s.get(Campaign, msg.campaign_id)
                voice = self.narration_voice(campaign) if campaign else None
                if voice is None:
                    return
                s.expunge(msg)

            async def synth(part: str) -> dict | None:
                return await self.tts.voice_for_narration(
                    self.media_dir, msg.campaign_id, part, provider=voice.provider, voice_name=voice.voice
                )

            text = MARKUP_RE.sub(r"\2", text)
            if slide is not None:
                try:
                    clip = await synth(text)
                except TTSRateLimited:
                    clip = None
                except Exception:
                    log.warning("Не удалось озвучить слайд", exc_info=True)
                    clip = None
                await voiceover.attach_slide(self, msg, slide_key, clip)
                return
            # Текст уже опубликован, поэтому короткий ход можно отправить одним запросом к Gemini.
            whole = voice.provider == voicing.CLOUD and len(text) <= GEMINI_WHOLE_TURN_CHARS
            job = voiceover.VoiceJob(synth)
            tasks = job.finish(text, whole=whole)
            try:
                if tasks:
                    await voiceover.start(self, msg, len(tasks))
                    await voiceover.attach(self, msg, tasks)
            finally:
                job.cancel()
        finally:
            self._voicing.discard(key)

    def schedule_bonds(self, campaign_id: str, character_id: str) -> None:
        from app.agents import prelude

        self._spawn(prelude.ask_questions(self, campaign_id, character_id))

    def schedule_hook(self, campaign_id: str, character_id: str) -> None:
        from app.agents import prelude

        self._spawn(prelude.make_hook(self, campaign_id, character_id))

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._background.add(t)
        t.add_done_callback(self._background.discard)

    async def stop(self) -> None:
        tasks = [*self._tasks.values(), *self._background]
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
