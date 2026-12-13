"""Catalog of JSON v2 adventures and independent game launch."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.api.deps import SessionDep, UserDep
from app.core.authoring.contracts import CatalogEntryOut
from app.core.authoring.projects import is_listed
from app.core.campaign_covers import read_thumbnail, ready_covers
from app.core.campaigns import NotFound, Viewer
from app.core.scenario_game.session import (
    ScenarioGameCreateRequest,
    ScenarioGameReceipt,
    create_scenario_game,
)
from app.db.models import (
    AuthorProject,
    Campaign,
    ImportedAdventureDraftRevision,
    User,
)

router = APIRouter(prefix="/api/adventures", tags=["adventures"])


@router.get("/catalog", response_model=list[CatalogEntryOut])
async def catalog(session: SessionDep, user: UserDep) -> list[CatalogEntryOut]:
    """Listed JSON v2 adventure projects, newest first."""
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
    v2_rows = [
        (rev, project, author)
        for rev, project, author in imported_rows
        if is_listed(project) and isinstance(rev.document, dict) and rev.document.get("schema_version") == 2
    ]
    workspace_ids = {project.workspace_campaign_id for _, project, _ in v2_rows}
    covers = await ready_covers(session, workspace_ids)
    entries = []
    for rev, project, author in v2_rows:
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
    """Launch an imported JSON v2 adventure directly from the Worlds catalog."""
    return await create_scenario_game(session, user, project_id, body, catalog_launch=True)
