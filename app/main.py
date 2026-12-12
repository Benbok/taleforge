"""Точка входа сервера: ``uvicorn app.main:app``."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import select

from app.agents.llm import LLM, LiteLLMClient
from app.agents.master import MasterService
from app.agents.stt import SpeechToText
from app.api import (
    admin,
    auth,
    campaigns,
    characters,
    home,
    library,
    models,
    personas,
    profile,
    voice,
)
from app.api import adventures as adventures_api
from app.api import audio as audio_api
from app.api import authoring as authoring_api
from app.api import campaign_covers as campaign_covers_api
from app.api import equipment_artwork as equipment_artwork_api
from app.api import generation as generation_api
from app.api import hero_creation as hero_creation_api
from app.api import library_equipment_artwork as library_equipment_artwork_api
from app.api import location_artwork as location_artwork_api
from app.api import map_backdrop as map_backdrop_api
from app.api import modules as modules_api
from app.api import npc_portraits as npc_portraits_api
from app.api import object_icons as object_icons_api
from app.api import portraits as portraits_api
from app.api import sfx as sfx_api
from app.api import world_covers as world_covers_api
from app.api.errors import validation_handler
from app.config import Settings
from app.core import audio
from app.core.campaigns import AccessDenied, Conflict, NotFound
from app.core.security import hash_password
from app.db.models import User
from app.db.session import make_engine, make_sessionmaker, verify_universal_schema
from app.gateway import ws
from app.gateway.hub import Hub, MemoryBus, RedisBus
from app.gateway.presence import Presence
from app.rules.dice import Dice

log = logging.getLogger("taleforge")
DIST = Path(__file__).parent / "web" / "dist"  # сборка клиента (web/, npm run build)
NOT_BUILT = (
    '<!doctype html><html lang="ru"><meta charset="utf-8"><title>Taleforge</title>'
    "<p>Клиент не собран: выполните <code>npm ci &amp;&amp; npm run build</code> в папке web/.</p></html>"
)


async def bootstrap_superadmin(maker, settings: Settings) -> None:
    """Первый вход: Super Admin из SUPERADMIN_NAME и SUPERADMIN_PASSWORD, если такого ещё нет."""
    if not (settings.superadmin_name and settings.superadmin_password):
        return
    async with maker() as session:
        exists = (await session.scalars(select(User).where(User.name == settings.superadmin_name))).first()
        if exists is None:
            session.add(
                User(
                    name=settings.superadmin_name,
                    password_hash=hash_password(settings.superadmin_password),
                    platform_role="super_admin",
                )
            )
            await session.commit()
            log.info("создан Super Admin %s", settings.superadmin_name)


def create_app(settings: Settings | None = None, llm: LLM | None = None, dice_factory=Dice) -> FastAPI:
    """``llm`` и ``dice_factory`` подменяются в тестах: модель с заданными ответами и кубики с seed."""
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(settings.database_url)
        try:
            await verify_universal_schema(engine)
        except BaseException:
            await engine.dispose()
            raise
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine, info={"settings": settings})
        app.state.hub = hub = Hub()
        app.state.bus = RedisBus(hub, settings.redis_url) if settings.redis_url else MemoryBus(hub)
        await app.state.bus.start()
        await bootstrap_superadmin(app.state.sessionmaker, settings)
        from app.core.artwork_recovery import fail_interrupted_artwork

        await fail_interrupted_artwork(app.state.sessionmaker)  # задачи умершего процесса не ждут конца аренды
        from app.sfx.playback import Delivery
        from app.sfx.worker import Worker

        app.state.sfx_delivery = Delivery(app.state.sessionmaker, settings, app.state.bus)
        app.state.sfx_worker = Worker(app.state.sessionmaker, settings)
        app.state.sfx_delivery.start()
        if settings.sfx_enabled and settings.sfx_worker_embedded:
            app.state.sfx_worker.start()
        app.state.dice_factory = dice_factory
        from datetime import UTC, datetime

        from app.agents.director import LlmNarrativeAuthor, approx_tokens
        from app.agents.tts import TTSManager
        from app.core.narrative.contracts import NarrativePolicy
        from app.core.narrative.service import NarrativeService
        from app.db.narrative_jobs import SqlNarrativeJobs
        from app.gateway.coordination import InMemoryCoordination
        from app.tools.narrative.reader import DbNarrativeReader
        from app.tools.narrative.runtime import NarrativePreparerAdapter, RuntimeNarrativeApplier

        app.state.tts = TTSManager(settings)
        effective_llm = llm or LiteLLMClient()
        app.state.hero_llm = effective_llm
        from app.agents.portraits import create_portrait_generator

        app.state.portraits = create_portrait_generator(settings)
        from app.agents.technical_portrait_translation import TechnicalPortraitTranslator

        app.state.portrait_translator = (
            TechnicalPortraitTranslator(effective_llm, settings) if settings.portrait_provider == "comfyui" else None
        )
        app.state.portrait_media_dir = settings.media_dir
        from app.agents.campaign_images import create_cover_generator, create_cover_translator

        app.state.campaign_cover_generator = create_cover_generator(settings)
        app.state.campaign_cover_translator = create_cover_translator(effective_llm, settings)
        app.state.campaign_cover_media_dir = settings.media_dir
        from app.agents.location_images import create_location_generator, create_location_translator

        app.state.location_artwork_generator = (
            create_location_generator(settings) if settings.location_artwork_enabled else None
        )
        app.state.location_artwork_translator = (
            create_location_translator(effective_llm, settings) if settings.location_artwork_enabled else None
        )
        app.state.location_artwork_media_dir = settings.media_dir
        from app.agents.map_backdrop_images import create_map_backdrop_generator, create_map_backdrop_translator

        app.state.map_backdrop_generator = (
            create_map_backdrop_generator(settings) if settings.map_backdrop_enabled else None
        )
        app.state.map_backdrop_translator = (
            create_map_backdrop_translator(effective_llm, settings) if settings.map_backdrop_enabled else None
        )
        app.state.map_backdrop_media_dir = settings.media_dir
        from app.agents.object_icon_images import create_object_icon_generator, create_object_icon_translator

        # Same switch as the map backdrop: both use the local ComfyUI and are started by an administrator.
        app.state.object_icon_generator = (
            create_object_icon_generator(settings) if settings.map_backdrop_enabled else None
        )
        app.state.object_icon_translator = (
            create_object_icon_translator(effective_llm, settings) if settings.map_backdrop_enabled else None
        )
        app.state.object_icon_media_dir = settings.media_dir
        from app.agents.equipment_images import create_equipment_generator, create_equipment_translator

        app.state.equipment_artwork_generator = (
            create_equipment_generator(settings) if settings.equipment_artwork_enabled else None
        )
        app.state.equipment_artwork_translator = (
            create_equipment_translator(effective_llm, settings) if settings.equipment_artwork_enabled else None
        )
        app.state.equipment_artwork_media_dir = settings.media_dir
        from app.agents.npc_images import create_npc_generator, create_npc_translator

        app.state.npc_portrait_generator = create_npc_generator(settings) if settings.npc_portraits_enabled else None
        app.state.npc_portrait_translator = (
            create_npc_translator(effective_llm, settings) if settings.npc_portraits_enabled else None
        )
        app.state.npc_portrait_media_dir = settings.media_dir
        app.state.coordination = InMemoryCoordination()
        app.state.narrative_jobs = SqlNarrativeJobs(app.state.sessionmaker)
        app.state.narrative_reader = DbNarrativeReader(
            app.state.sessionmaker,
            policy_provider=lambda _cid=None: NarrativePolicy(mode="adaptive"),
        )
        app.state.narrative_applier = RuntimeNarrativeApplier(
            app.state.sessionmaker,
            app.state.bus,
            coordination=app.state.coordination,
            policy_provider=lambda _cid: NarrativePolicy(mode="adaptive"),
            dice_factory=dice_factory,
        )
        app.state.narrative_author = LlmNarrativeAuthor(
            effective_llm,
            token_counter=approx_tokens,
            session_maker=app.state.sessionmaker,
        )
        app.state.narrative_service = NarrativeService(
            reader=app.state.narrative_reader,
            author=app.state.narrative_author,
            applier=app.state.narrative_applier,
            jobs=app.state.narrative_jobs,
            clock=lambda: datetime.now(UTC),
        )
        app.state.narrative_preparer = NarrativePreparerAdapter(
            app.state.narrative_service,
            session_maker=app.state.sessionmaker,
            quota_check=getattr(effective_llm, "check_quota", None),
        )

        app.state.master = MasterService(
            app.state.sessionmaker,
            app.state.bus,
            effective_llm,
            dice_factory,
            media_dir=settings.media_dir,
            tts=app.state.tts,
            coordination=app.state.coordination,
            narrative_preparer=app.state.narrative_preparer,
        )
        from app.core.authoring.runner import AuthorRunner
        from app.core.scenario_game.recovery import ScenarioRunner
        from app.gateway.scenario_events import drive_and_publish_scenario, publish_scenario_state

        app.state.author_runner = AuthorRunner(app.state.master)
        app.state.author_runner.start()  # незавершённые этапы автора подхватываются после перезапуска
        app.state.scenario_runner = ScenarioRunner(
            app.state.sessionmaker,
            dice_factory=dice_factory,
            master_driver=lambda cid: drive_and_publish_scenario(app, cid),
            on_state_changed=lambda cid: publish_scenario_state(app.state.sessionmaker, app.state.bus, app.state.hub, cid),
        )
        await app.state.scenario_runner.recover_once()
        app.state.scenario_runner.start()
        app.state.presence = Presence(app.state.sessionmaker, app.state.bus, hub, app.state.master)
        app.state.master.presence = app.state.presence
        app.state.stt = SpeechToText(
            settings.stt_api_base, settings.stt_model, settings.stt_language, settings.stt_concurrency
        )
        try:
            yield
        finally:
            await app.state.scenario_runner.stop()
            await app.state.author_runner.stop()
            await app.state.presence.stop()
            await app.state.master.stop()
            await app.state.sfx_worker.stop()
            await app.state.sfx_delivery.stop()
            await app.state.bus.stop()
            await engine.dispose()

    app = FastAPI(title="Taleforge", version="0.3.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.audio = audio.configure(settings.audio_dir)

    for exc, code in ((NotFound, 404), (AccessDenied, 403), (Conflict, 409)):

        async def handler(_: Request, e: Exception, code: int = code) -> JSONResponse:
            return JSONResponse({"detail": str(e)}, status_code=code)

        app.add_exception_handler(exc, handler)
    app.add_exception_handler(RequestValidationError, validation_handler)

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(authoring_api.router)
    app.include_router(adventures_api.router)
    app.include_router(campaigns.router)
    app.include_router(characters.router)
    app.include_router(home.router)
    app.include_router(library.router)
    app.include_router(hero_creation_api.router)
    app.include_router(portraits_api.router)
    app.include_router(npc_portraits_api.router)
    app.include_router(location_artwork_api.router)
    app.include_router(campaign_covers_api.router)
    app.include_router(world_covers_api.router)
    app.include_router(map_backdrop_api.router)
    app.include_router(object_icons_api.router)
    app.include_router(equipment_artwork_api.router)
    app.include_router(library_equipment_artwork_api.router)
    app.include_router(models.router)
    app.include_router(modules_api.router)
    app.include_router(generation_api.router)
    app.include_router(personas.router)
    app.include_router(profile.router)
    app.include_router(voice.router)
    app.include_router(audio_api.router)
    app.include_router(sfx_api.router)
    app.include_router(ws.router)

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/assets/{path:path}", include_in_schema=False)
    async def asset(path: str) -> FileResponse:
        file_path = (DIST / "assets" / path).resolve()
        assets_dir = (DIST / "assets").resolve()
        if not file_path.is_relative_to(assets_dir) or not file_path.is_file():
            raise HTTPException(404)
        return FileResponse(file_path, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # Все остальные адреса — страницы одностраничного клиента, маршруты разбирает он сам.
    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path.startswith(("api/", "assets/")) or path == "ws":
            raise HTTPException(404)
        if path:
            candidate = (DIST / path).resolve()
            if candidate.is_file() and candidate.is_relative_to(DIST):
                return FileResponse(candidate)
        index = DIST / "index.html"
        if not index.is_file():
            # разработка сервера и тесты: клиент не собран
            return HTMLResponse(NOT_BUILT, status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
