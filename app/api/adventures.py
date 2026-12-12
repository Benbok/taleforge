"""Library of published adventures (own projects) and independent game launch."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from sqlalchemy import func, select

from app.api.authoring import version_out
from app.api.deps import SessionDep, UserDep
from app.core.authoring.contracts import CatalogEntryOut, LaunchReceipt, LaunchRequest, VersionOut
from app.core.authoring.projects import is_listed
from app.core.campaign_covers import read_thumbnail, ready_covers
from app.core.campaigns import AccessDenied, Conflict, NotFound, Viewer, is_admin
from app.core.scenario_game.session import (
    ScenarioGameCreateRequest,
    ScenarioGameReceipt,
    create_scenario_game,
)
from app.db.models import (
    AdventureVersion,
    AuthorProject,
    Campaign,
    ImportedAdventureDraftRevision,
    User,
)

router = APIRouter(prefix="/api/adventures", tags=["adventures"])


@router.get("", response_model=list[VersionOut])
async def library(session: SessionDep, user: UserDep) -> list[VersionOut]:
    """Own published versions with a public summary; the bundle is never part of a list."""
    if not is_admin(user):
        raise AccessDenied("библиотека доступна только Admin")
    rows = await session.execute(
        select(AdventureVersion, AuthorProject.title)
        .join(AuthorProject, AuthorProject.id == AdventureVersion.project_id)
        .where(AuthorProject.owner_id == user.id)
        .order_by(AdventureVersion.published_at.desc())
    )
    return [version_out(v, title) for v, title in rows]


@router.get("/catalog", response_model=list[CatalogEntryOut])
async def catalog(session: SessionDep, user: UserDep) -> list[CatalogEntryOut]:
    """Latest published Studio worlds and imported JSON adventure projects, newest first."""
    latest = (
        select(AdventureVersion.project_id, func.max(AdventureVersion.version).label("version"))
        .group_by(AdventureVersion.project_id)
        .subquery()
    )
    rows = list(
        await session.execute(
            select(AdventureVersion, AuthorProject, User.name)
            .join(
                latest,
                (latest.c.project_id == AdventureVersion.project_id) & (latest.c.version == AdventureVersion.version),
            )
            .join(AuthorProject, AuthorProject.id == AdventureVersion.project_id)
            .join(User, User.id == AuthorProject.owner_id)
            .where(AuthorProject.archived_at.is_(None), AuthorProject.imported_draft_id.is_(None))
            .order_by(AdventureVersion.published_at.desc())
        )
    )
    imported_rows = list(
        await session.execute(
            select(ImportedAdventureDraftRevision, AuthorProject, User.name)
            .join(
                AuthorProject,
                (AuthorProject.imported_draft_id == ImportedAdventureDraftRevision.draft_id)
                & (AuthorProject.imported_draft_revision == ImportedAdventureDraftRevision.revision),
            )
            .join(User, User.id == AuthorProject.owner_id)
            .where(AuthorProject.archived_at.is_(None))
            .order_by(ImportedAdventureDraftRevision.created_at.desc())
        )
    )
    workspace_ids = {project.workspace_campaign_id for _, project, _ in rows} | {
        project.workspace_campaign_id for _, project, _ in imported_rows
    }
    covers = await ready_covers(session, workspace_ids)
    entries = [
        CatalogEntryOut(
            version_id=v.id,
            project_id=v.project_id,
            title=project.title,
            author_name=author,
            version=v.version,
            public_summary={
                **v.public_summary,
                "difficulty": v.public_summary.get("difficulty")
                or (v.bundle.get("meta") or {}).get("difficulty")
                or (v.bundle.get("setting") or {}).get("studio", {}).get("difficulty")
                or "normal",
            },
            published_at=v.published_at.isoformat(),
            cover_thumbnail_url=(
                f"/api/adventures/catalog/{v.project_id}/cover/{image}/thumbnail"
                if (image := covers.get(project.workspace_campaign_id))
                else None
            ),
            imported_adventure=False,
        )
        for v, project, author in rows
        if is_listed(project)
    ]
    for rev, project, author in imported_rows:
        if not is_listed(project):
            continue
        doc = rev.document or {}
        adv = doc.get("adventure") or {}
        world = doc.get("world") or {}
        image = covers.get(project.workspace_campaign_id)
        entries.append(
            CatalogEntryOut(
                version_id=f"imported:{project.id}:{rev.revision}",
                project_id=project.id,
                title=project.title,
                author_name=author,
                version=rev.revision,
                public_summary={
                    "title": project.title,
                    "intro": str(adv.get("premise") or world.get("description") or ""),
                    "world_title": str(world.get("title") or ""),
                    "difficulty": "normal",
                },
                published_at=rev.created_at.isoformat(),
                cover_thumbnail_url=(
                    f"/api/adventures/catalog/{project.id}/cover/{image}/thumbnail" if image else None
                ),
                imported_adventure=True,
            )
        )
    entries.sort(key=lambda item: item.published_at, reverse=True)
    return entries


@router.get("/catalog/{project_id}/cover/{image_id}/thumbnail")
async def catalog_cover(project_id: str, image_id: str, user: UserDep, session: SessionDep, request: Request):
    """Small cover of a world that is listed in the catalog; anything else is simply not found."""
    project = await session.get(AuthorProject, project_id)
    if project is None or project.archived_at is not None or not is_listed(project):
        raise NotFound("обложка не найдена")
    viewer = Viewer(user, await session.get(Campaign, project.workspace_campaign_id), None)
    path, mime = await read_thumbnail(session, viewer, image_id, request.app.state.campaign_cover_media_dir)
    return FileResponse(
        path,
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "Vary": "Authorization",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/catalog/{project_id}/games", response_model=ScenarioGameReceipt, status_code=201)
async def launch_catalog_imported(
    project_id: str, body: ScenarioGameCreateRequest, session: SessionDep, user: UserDep
) -> ScenarioGameReceipt:
    """Launch an imported JSON adventure directly from the Worlds catalog."""
    return await create_scenario_game(session, user, project_id, body, catalog_launch=True)


@router.post("/{version_id}/games", response_model=LaunchReceipt, status_code=201)
async def launch(
    version_id: str, body: LaunchRequest, request: Request, session: SessionDep, user: UserDep
) -> LaunchReceipt:
    raise Conflict("запуск прежних версий приключений отключён: используйте сценарный вход")
