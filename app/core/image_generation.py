"""Select an image backend and test it independently of the saved provider."""

import asyncio
import base64
from dataclasses import replace
from time import monotonic
from typing import Literal

from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.agents import campaign_images, equipment_images, location_images, object_icon_images
from app.agents.portraits import GeminiPortraitGenerator, PortraitError, create_portrait_generator
from app.agents.technical_portrait_translation import TechnicalPortraitTranslator
from app.core.campaigns import Conflict
from app.core.equipment_artwork import thumbnail
from app.db.models import ImageGenerationSettings, LlmCall

ImageProvider = Literal["comfyui", "gemini"]

TEST_PORTRAIT = {
    "identity": "Fictional fantasy traveler",
    "appearance": "A smiling traveler wearing a bright blue cloak against a plain warm background.",
    "personality": "Friendly and curious",
}

CHECK_ERRORS = {
    "not_configured": "Укажите GEMINI_API_KEY в .env сервера и перезапустите приложение.",
    "quota": "Gemini вернул 429. Проверьте квоту и лимиты API.",
    "comfyui_unavailable": "Сервер ComfyUI недоступен. Проверьте запуск и PORTRAIT_COMFYUI_URL.",
    "comfyui_timeout": "ComfyUI не завершил генерацию вовремя. Проверьте очередь.",
    "comfyui_execution_error": "ComfyUI не смог выполнить workflow. Проверьте модель и журнал ComfyUI.",
    "invalid_image": "Модель вернула повреждённое изображение или неподдерживаемый формат.",
    "no_image": "Модель завершила запрос без изображения.",
    "timeout": "Модель не завершила генерацию вовремя.",
}

GEMINI_ART_DIRECTION = {
    "portrait": (None, "1:1"),
    "npc_portrait": (None, "1:1"),
    "campaign_cover": (campaign_images.COVER_INSTRUCTIONS, "16:9"),
    "location_artwork": (location_images.LOCATION_STYLE, "3:2"),
    "object_icon": (object_icon_images.OBJECT_ICON_STYLE, "1:1"),
    "equipment_artwork": (equipment_images.EQUIPMENT_STYLE, "1:1"),
    "map_backdrop": (
        "Draw a flat orthographic game map looking directly down. Use painted terrain, paths, buildings and props "
        "from the description. Keep paths and openings aligned to the supplied layout. "
        "Environment only, without characters, text, interface or frame.",
        "1:1",
    ),
}


async def saved_provider(session) -> str | None:
    row = await session.get(ImageGenerationSettings, 1)
    return row.provider if row else None


async def save_provider(session, provider: ImageProvider) -> None:
    insert = postgres_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
    statement = insert(ImageGenerationSettings).values(id=1, provider=provider)
    await session.execute(statement.on_conflict_do_update(index_elements=["id"], set_={"provider": provider}))
    await session.commit()


async def image_backend(session, state, kind: str, *, provider: ImageProvider | None = None):
    generator = state.portraits if kind == "portrait" else getattr(state, f"{kind}_generator")
    if generator is None:
        return None, None
    translator = getattr(state, f"{kind}_translator", None)
    if provider is None:
        provider = await saved_provider(session)
    if provider == "gemini":
        instructions, aspect_ratio = GEMINI_ART_DIRECTION[kind]
        return (
            GeminiPortraitGenerator(
                state.settings.portrait_model, instructions=instructions, aspect_ratio=aspect_ratio
            ),
            None,
        )
    if (
        provider == "comfyui"
        and state.settings.portrait_provider != "comfyui"
        and kind in {"portrait", "campaign_cover"}
    ):
        return local_portrait_backend(state, kind)
    return generator, translator


async def check_model(session, state, provider: ImageProvider) -> dict:
    generator, _ = await image_backend(session, state, "portrait", provider=provider)
    if generator is None:
        raise Conflict("Генерация изображений на сервере не настроена.")

    started = monotonic()
    reply = None
    error = None
    http_status = None
    preview = b""
    try:
        async with asyncio.timeout(generator.timeout_seconds + 10):
            reply = await generator.generate(TEST_PORTRAIT)
        preview = await asyncio.to_thread(thumbnail, reply.data, reply.mime)
    except PortraitError as exc:
        reply = reply or exc.reply
        error = str(exc)
        http_status = exc.diagnostics.get("provider_http_status")
    except TimeoutError:
        error = "timeout"

    latency_ms = int((monotonic() - started) * 1000)
    model = reply.model if reply else generator.model
    session.add(
        LlmCall(
            purpose="image_generation_check",
            model=model,
            tokens_in=reply.tokens_in if reply else 0,
            tokens_out=reply.tokens_out if reply else 0,
            tokens_reasoning=reply.tokens_reasoning if reply else 0,
            cost=reply.cost if reply else 0.0,
            cost_known=reply.cost_known if reply else False,
            error=error,
            latency_ms=latency_ms,
        )
    )
    await session.commit()

    if error:
        if provider == "gemini" and http_status in (400, 401, 403, 404):
            raise Conflict(f"Gemini вернул HTTP {http_status}. Проверьте ключ API и доступ к модели.")
        label = "Gemini" if provider == "gemini" else "ComfyUI"
        raise Conflict(CHECK_ERRORS.get(error, f"{label} не смог создать тестовое изображение."))
    return {
        "provider": provider,
        "model": model,
        "latency_ms": latency_ms,
        "preview": "data:image/webp;base64," + base64.b64encode(preview).decode("ascii"),
    }


def local_portrait_backend(state, kind: Literal["portrait", "campaign_cover"]):
    """Keep the local adapter and its translation cache when the server default is Gemini."""
    cache_name = f"local_{kind}_backend"
    cached = getattr(state, cache_name, None)
    if cached is not None:
        return cached

    settings = replace(state.settings, portrait_provider="comfyui")
    try:
        if kind == "portrait":
            backend = create_portrait_generator(settings), TechnicalPortraitTranslator(state.hero_llm, settings)
        else:
            backend = (
                campaign_images.create_cover_generator(settings),
                campaign_images.create_cover_translator(state.hero_llm, settings),
            )
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
        raise Conflict(
            "Не удалось загрузить workflow ComfyUI. Проверьте PORTRAIT_COMFYUI_WORKFLOW на сервере."
        ) from exc
    setattr(state, cache_name, backend)
    return backend
