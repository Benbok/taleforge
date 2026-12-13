"""Голосовые реплики: запись из браузера хранится на сервере, расшифровывает её локальная модель Whisper.

Порядок: клиент загружает запись (POST .../voice) и шлёт по сокету ``message.send`` с ``voice`` вместо текста.
Сервер расшифровывает запись и дальше обрабатывает реплику как обычную: те же проверки хода, шёпота и
видимости. В чате у сообщения — плеер записи и расшифровка; мастер работает с расшифровкой.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import String, cast, select

from app.agents.stt import MAX_AUDIO_BYTES, SpeechToText, STTError
from app.agents.tts import TTSManager, TTSRateLimited
from app.api.deps import SessionDep, UserDep
from app.core import voice
from app.core.campaigns import AccessDenied, Conflict, NotFound, get_viewer, is_admin, stand_in_seats
from app.core.chat import visible
from app.core.scenario_game.slides import journal_audio_for, journal_slides
from app.db.models import Message

router = APIRouter(prefix="/api", tags=["voice"])


def stt(request: Request) -> SpeechToText:
    return request.app.state.stt


@router.get("/voice")
async def voice_status(request: Request, user: UserDep) -> dict:
    """Включён ли голосовой ввод: клиент рисует кнопку микрофона только тогда."""
    return {"enabled": stt(request).enabled}


@router.post("/campaigns/{campaign_id}/voice", status_code=201)
async def upload_voice(campaign_id: str, request: Request, user: UserDep, session: SessionDep) -> dict:
    """Запись телом запроса (audio/webm, audio/ogg, audio/mp4). В чат она попадёт с ``message.send``."""
    await get_viewer(session, user, campaign_id)
    body = await _read_audio(request)
    saved = voice.save(
        request.app.state.settings.media_dir, campaign_id, user.id, body, request.headers.get("content-type")
    )
    return {"voice_id": saved["id"]}


async def _read_audio(request: Request) -> bytes:
    if not stt(request).enabled:
        raise HTTPException(409, "голосовой ввод выключен: на сервере не задан адрес расшифровки STT_API_BASE")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "запись слишком длинная: разбейте реплику на части")
        body.extend(chunk)
    if not body:
        raise Conflict("пустая запись: микрофон ничего не передал")
    return bytes(body)


@router.post("/campaigns/{campaign_id}/voice/transcribe")
async def transcribe_voice(campaign_id: str, request: Request, user: UserDep, session: SessionDep) -> dict[str, str]:
    """Расшифровка диктовки для черновика заявки без сохранения записи."""
    await get_viewer(session, user, campaign_id)
    body = await _read_audio(request)
    mime = voice.mime_of(request.headers.get("content-type"))
    try:
        result = await stt(request).transcribe(body, mime)
    except STTError as exc:
        raise HTTPException(502, str(exc)) from exc
    text = result["text"]
    if not text:
        raise Conflict("Речь не распознана. Попробуйте записать ещё раз.")
    return {"text": text}


@router.get("/campaigns/{campaign_id}/voice/{voice_id}")
async def get_voice(campaign_id: str, voice_id: str, request: Request, user: UserDep, session: SessionDep) -> Response:
    """Запись слышит тот, кто видит её сообщение в чате."""
    viewer = await get_viewer(session, user, campaign_id)
    q = select(Message).where(Message.campaign_id == campaign_id, Message.data["voice"]["id"].as_string() == voice_id)
    msg = (await session.scalars(q)).first()
    if msg is None:
        # длинное повествование озвучено частями (data.voices): ищем по тексту данных и сверяем id точно
        q = select(Message).where(Message.campaign_id == campaign_id, cast(Message.data, String).contains(voice_id))
        msg = next(
            (
                m
                for m in (await session.scalars(q)).all()
                if _has_voice(m.data or {}, voice_id)
            ),
            None,
        )
    seats = [viewer.seat.id] if viewer.seat else []
    seats += stand_in_seats(viewer.campaign, user.id)
    # запись отдаётся только вместе с видимым сообщением: голос мастера прикрепляется к тексту хода при коммите
    if msg is None or not any(visible(msg, s) for s in seats or [None]):
        raise NotFound("запись не найдена")
    meta, audio = voice.read(request.app.state.settings.media_dir, campaign_id, voice_id)
    return Response(audio, media_type=meta["mime"], headers={"Cache-Control": "private, max-age=86400"})


def _has_voice(data: dict, voice_id: str) -> bool:
    voices = list(data.get("voices") or [])
    voices.extend(entry.get("voice") for entry in (data.get("journal_audio") or {}).values())
    return any(isinstance(v, dict) and v.get("id") == voice_id for v in voices)


@router.post("/campaigns/{campaign_id}/messages/{message_id}/voice", status_code=202)
async def voice_message(
    campaign_id: str, message_id: str, request: Request, response: Response, user: UserDep, session: SessionDep,
    slide: int | None = None,
    force: bool = False,
) -> dict:
    """Озвучка текста мастера по просьбе игрока. Запись делается в фоне и прикрепляется к сообщению."""
    viewer = await get_viewer(session, user, campaign_id)
    msg = await session.get(Message, message_id)
    seats = [viewer.seat.id] if viewer.seat else []
    seats += stand_in_seats(viewer.campaign, user.id)
    if msg is None or msg.campaign_id != campaign_id or msg.kind != "narration":
        raise NotFound("сообщение не найдено")
    if not any(visible(msg, s) for s in seats or [None]):
        raise NotFound("сообщение не найдено")
    master = request.app.state.master
    if force and not is_admin(user):
        raise AccessDenied("переозвучка доступна только администратору")
    if master.narration_voice(viewer.campaign) is None:
        raise Conflict("озвучка мастера выключена или источник голоса недоступен")
    data = msg.data or {}
    if slide is not None:
        slides = journal_slides(data)
        if not 0 <= slide < len(slides):
            raise NotFound("фрагмент не найден")
        recordings = journal_audio_for(data, slides)
        recorded = recordings.get(str(slide), {}).get("voice")
        if any(not recordings.get(str(index), {}).get("voice") for index in range(slide, len(slides))):
            master.schedule_slide_audio(message_id, slide)
        if recorded:
            response.status_code = 200
            return {"status": "voiced", "voice": recorded}
    elif not force and data.get("voice_parts"):
        response.status_code = 200
        return {"status": "voiced"}
    else:
        master.schedule_message_audio(message_id, force=force)
    return {"status": "started"}


@router.get("/admin/voice")
async def admin_voice(request: Request, user: UserDep) -> dict:
    if not is_admin(user):
        raise AccessDenied("настройка голосового ввода доступна Admin и Super Admin")
    return stt(request).status()


@router.post("/admin/voice/check")
async def admin_voice_check(request: Request, user: UserDep) -> dict:
    if not is_admin(user):
        raise AccessDenied("настройка голосового ввода доступна Admin и Super Admin")
    return await stt(request).check()


@router.get("/voice/tts-test")
async def tts_test(request: Request, user: UserDep, provider: str = "gemini", voice: str = "Fenrir") -> Response:
    """Генерация тестовой аудиозаписи для проверки настроек TTS."""
    if not is_admin(user):
        raise AccessDenied("проверка озвучки доступна Admin и Super Admin: синтез речи платный")
    tts_manager: TTSManager = request.app.state.tts
    engine = tts_manager.get_engine(provider)
    if not engine.enabled:
        raise HTTPException(400, "Провайдер выключен или не настроен в .env")

    text_ru = f"Приветствую! Это проверка синтеза речи. Выбранный провайдер: {provider}. Надеюсь, звучит отлично!"
    try:
        res = await engine.synthesize(text_ru, voice_name=voice if provider in ("gemini", "voicestudio") else None)
    except TTSRateLimited as exc:
        raise HTTPException(429, "Достигнут лимит запросов Gemini на озвучку") from exc
    if not res:
        raise HTTPException(500, "Ошибка синтеза речи")

    audio_bytes, mime, dur = res
    return Response(content=audio_bytes, media_type=mime)


@router.get("/voice/vs-profiles")
async def get_vs_profiles(user: UserDep):
    import httpx

    from app.config import settings

    url = f"{settings.voicestudio_api_base.replace('/v1', '')}/profiles"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            res = await client.get(url)
            if res.status_code == 200:
                return res.json()
    except Exception:
        pass
    return []
