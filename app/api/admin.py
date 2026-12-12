from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.agents.portraits import gemini_image_key
from app.api.auth import user_out
from app.api.deps import SessionDep, SettingsDep, UserDep
from app.api.schemas import UserCreateIn, UserOut
from app.core import image_generation, spend
from app.core.campaigns import AccessDenied, Conflict, is_admin
from app.core.security import hash_password
from app.db.models import User

router = APIRouter(prefix="/api", tags=["admin"])


class ImageGenerationIn(BaseModel):
    provider: image_generation.ImageProvider


class ImageGenerationOut(BaseModel):
    provider: image_generation.ImageProvider | None
    server_provider: image_generation.ImageProvider
    gemini_configured: bool
    gemini_model: str


class ImageGenerationCheckOut(BaseModel):
    provider: image_generation.ImageProvider
    model: str
    latency_ms: int
    preview: str


@router.get("/admin/image-generation")
async def get_image_generation(user: UserDep, session: SessionDep, settings: SettingsDep) -> ImageGenerationOut:
    if not is_admin(user):
        raise AccessDenied("Только администратор")
    return ImageGenerationOut(
        provider=await image_generation.saved_provider(session),
        server_provider=settings.portrait_provider,
        gemini_configured=bool(gemini_image_key()),
        gemini_model=settings.portrait_model,
    )


@router.put("/admin/image-generation")
async def update_image_generation(
    body: ImageGenerationIn, user: UserDep, session: SessionDep, settings: SettingsDep, request: Request
) -> ImageGenerationOut:
    if user.platform_role != "super_admin":
        raise AccessDenied("Только суперадминистратор")
    gemini_configured = bool(gemini_image_key())
    if body.provider == "gemini" and not gemini_configured:
        raise Conflict("Укажите GEMINI_API_KEY в .env сервера и перезапустите приложение.")
    if body.provider == "comfyui" and settings.portrait_provider != "comfyui":
        image_generation.local_portrait_backend(request.app.state, "portrait")
        image_generation.local_portrait_backend(request.app.state, "campaign_cover")
    await image_generation.save_provider(session, body.provider)
    return ImageGenerationOut(
        provider=body.provider,
        server_provider=settings.portrait_provider,
        gemini_configured=gemini_configured,
        gemini_model=settings.portrait_model,
    )


@router.post("/admin/image-generation/check")
async def check_image_generation(
    body: ImageGenerationIn, user: UserDep, session: SessionDep, request: Request
) -> ImageGenerationCheckOut:
    if user.platform_role != "super_admin":
        raise AccessDenied("Только суперадминистратор")
    return ImageGenerationCheckOut(**await image_generation.check_model(session, request.app.state, body.provider))


@router.post("/admin/users", status_code=201)
async def create_user(body: UserCreateIn, user: UserDep, session: SessionDep) -> UserOut:
    """Super Admin заводит админов (и при желании игроков без приглашения)."""
    if user.platform_role != "super_admin":
        raise AccessDenied("только Super Admin")
    if (await session.scalars(select(User).where(User.name == body.name))).first() is not None:
        raise Conflict("имя занято")
    new = User(name=body.name, password_hash=hash_password(body.password), platform_role=body.platform_role)
    session.add(new)
    await session.commit()
    return user_out(new)


@router.get("/admin/users")
async def list_users(user: UserDep, session: SessionDep) -> list[UserOut]:
    if user.platform_role != "super_admin":
        raise AccessDenied("только Super Admin")
    return [user_out(u) for u in (await session.scalars(select(User).order_by(User.created_at))).all()]


@router.get("/admin/spend")
async def get_spend(user: UserDep, session: SessionDep, days: int = 30) -> dict:
    """Расходы на модели за период. Admin — свои кампании, Super Admin — все."""
    if not is_admin(user):
        raise AccessDenied("только Admin")
    return await spend.report(session, user, max(1, min(days, 365)))
