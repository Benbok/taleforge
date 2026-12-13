"""Author workspace API for JSON v2 adventures."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.agents import adventure_editor
from app.api import adventure_drafts
from app.api.deps import SessionDep, UserDep
from app.core.authoring.adventure_document import find_v2_node, validate_adventure, validate_v2_schema
from app.core.authoring.contracts import (
    AuthorProjectRename,
    CatalogVisibility,
    ProjectDetail,
    ProjectDirectoryEntry,
    ProjectSummary,
    ProjectView,
)
from app.core.authoring.projects import is_listed, require_project
from app.core.campaigns import AccessDenied, Conflict, NotFound, is_admin
from app.core.scenario_game.session import (
    ScenarioGameCreateRequest,
    ScenarioGameReceipt,
    create_scenario_game,
)
from app.db.models import AuthorProject, Campaign, ImportedAdventureDraftRevision, User, now

router = APIRouter(prefix="/api/author", tags=["author"])
router.include_router(adventure_drafts.router)


def _detail(project: AuthorProject, world: Campaign) -> ProjectDetail:
    return ProjectDetail(
        id=project.id,
        title=project.title,
        draft_revision=project.imported_draft_revision or project.draft_revision,
        budget_usd=project.budget_usd,
        brief=world.brief or {},
        ruleset_id=world.ruleset_id,
        listed=is_listed(project),
        imported_adventure=True,
    )


@router.get("/projects", response_model=list[ProjectSummary])
async def list_projects(session: SessionDep, user: UserDep) -> list[ProjectSummary]:
    if not is_admin(user):
        raise AccessDenied("пространство автора доступно только Admin")

    rows = list(
        await session.execute(
            select(AuthorProject, ImportedAdventureDraftRevision)
            .join(
                ImportedAdventureDraftRevision,
                (AuthorProject.imported_draft_id == ImportedAdventureDraftRevision.draft_id)
                & (AuthorProject.imported_draft_revision == ImportedAdventureDraftRevision.revision),
            )
            .where(AuthorProject.owner_id == user.id, AuthorProject.archived_at.is_(None))
            .order_by(AuthorProject.updated_at.desc())
        )
    )
    out = []
    for p, rev in rows:
        if not isinstance(rev.document, dict) or rev.document.get("schema_version") != 2:
            continue
        out.append(
            ProjectSummary(
                id=p.id,
                title=p.title,
                draft_revision=p.imported_draft_revision or p.draft_revision,
                budget_usd=p.budget_usd,
                status="draft",
                latest_version=None,
                listed=is_listed(p),
                imported_adventure=True,
            )
        )
    return out


@router.get("/project-directory", response_model=list[ProjectDirectoryEntry])
async def project_directory(session: SessionDep, user: UserDep) -> list[ProjectDirectoryEntry]:
    if not is_admin(user):
        raise AccessDenied("Пространство автора доступно только Admin")

    rows = await session.execute(
        select(
            AuthorProject.id,
            AuthorProject.title,
            AuthorProject.owner_id,
            User.name,
            ImportedAdventureDraftRevision.document["schema_version"].as_json(),
        )
        .select_from(AuthorProject)
        .join(User, User.id == AuthorProject.owner_id)
        .outerjoin(
            ImportedAdventureDraftRevision,
            (ImportedAdventureDraftRevision.draft_id == AuthorProject.imported_draft_id)
            & (ImportedAdventureDraftRevision.revision == AuthorProject.imported_draft_revision)
            & (ImportedAdventureDraftRevision.owner_id == AuthorProject.owner_id),
        )
        .where(AuthorProject.archived_at.is_(None))
        .order_by(AuthorProject.updated_at.desc(), AuthorProject.id)
    )
    return [
        ProjectDirectoryEntry(
            id=project_id, title=title, author_name=name, can_edit=owner_id == user.id and version == 2
        )
        for project_id, title, owner_id, name, version in rows
    ]


@router.put("/projects/{project_id}/catalog", response_model=ProjectDetail)
async def set_catalog_visibility(
    project_id: str, body: CatalogVisibility, session: SessionDep, user: UserDep
) -> ProjectDetail:
    """Take the world out of the catalog or put it back. Running games are not touched."""
    project = await require_project(session, user, project_id)
    rest = {k: v for k, v in (project.dependencies or {}).items() if k != "catalog_hidden"}
    project.dependencies = rest if body.listed else {**rest, "catalog_hidden": True}
    await session.commit()
    return _detail(project, await session.get(Campaign, project.workspace_campaign_id))


@router.post("/projects/{project_id}/archive", status_code=204)
async def archive_project(project_id: str, session: SessionDep, user: UserDep) -> Response:
    """Hide the project everywhere. Nothing is deleted: running games stay as they are."""
    project = await require_project(session, user, project_id)
    project.archived_at = now()
    await session.commit()
    return Response(status_code=204)


@router.patch("/projects/{project_id}", response_model=ProjectDetail)
async def rename(project_id: str, body: AuthorProjectRename, session: SessionDep, user: UserDep) -> ProjectDetail:
    """The title is project metadata: renaming keeps the draft revision."""
    project = await require_project(session, user, project_id)
    world = await session.get(Campaign, project.workspace_campaign_id)
    project.title = world.name = body.title
    await session.commit()
    return _detail(project, world)


@router.get("/projects/{project_id}", response_model=ProjectView)
async def project_view(project_id: str, session: SessionDep, user: UserDep) -> ProjectView:
    project = await require_project(session, user, project_id)
    world = await session.get(Campaign, project.workspace_campaign_id)
    return ProjectView(project=_detail(project, world))


@router.get("/projects/{project_id}/adventure-document", response_model=adventure_drafts.DraftDetail)
async def project_adventure_document(
    project_id: str, session: SessionDep, user: UserDep
) -> adventure_drafts.DraftDetail:
    project = await require_project(session, user, project_id)
    if project.imported_draft_id is None or project.imported_draft_revision is None:
        raise NotFound("у проекта нет импортированного приключения")
    revision = await session.get(
        ImportedAdventureDraftRevision, (project.imported_draft_id, project.imported_draft_revision)
    )
    if revision is None or revision.owner_id != user.id:
        raise NotFound("приключение не найдено")
    return adventure_drafts.detail(revision)


@router.put("/projects/{project_id}/adventure-document", response_model=adventure_drafts.DraftDetail)
async def update_project_adventure_document(
    project_id: str,
    body: adventure_drafts.DraftWrite,
    session: SessionDep,
    user: UserDep,
) -> adventure_drafts.DraftDetail:
    project = await require_project(session, user, project_id)
    if project.imported_draft_id is None or project.imported_draft_revision is None:
        raise NotFound("у проекта нет импортированного приключения")
    if issues := validate_adventure(body.document):
        raise HTTPException(422, detail={"message": "Ошибка проверки приключения", "issues": issues})

    key = project.imported_draft_id
    await adventure_drafts.lock_draft(session, user.id, key)
    project = await session.get(AuthorProject, project_id, populate_existing=True)
    assert project is not None and project.imported_draft_revision is not None
    current = await adventure_drafts.latest(session, user.id, key)
    current_rev = max(project.imported_draft_revision, current.revision if current else 0)
    number = body.expected_revision + 1

    async def conflict_or_idempotent() -> adventure_drafts.DraftDetail:
        existing = await session.get(ImportedAdventureDraftRevision, (key, number))
        if (
            existing is not None
            and existing.owner_id == user.id
            and existing.document == body.document
            and project.imported_draft_revision == number
        ):
            return adventure_drafts.detail(existing)
        raise HTTPException(
            409,
            detail={
                "message": (
                    f"Проект уже обновлён (сохранена ревизия {current_rev}). "
                    "Локальные правки сохранены в редакторе."
                ),
                "current_revision": current_rev,
            },
        )

    if project.imported_draft_revision != body.expected_revision or (
        current is not None and current.revision != body.expected_revision
    ):
        return await conflict_or_idempotent()

    row = ImportedAdventureDraftRevision(
        draft_id=key,
        revision=number,
        owner_id=user.id,
        title=body.document["adventure"]["title"],
        document=body.document,
    )
    session.add(row)
    try:
        await session.flush()
        project.imported_draft_revision = number
        project.title = body.document["adventure"]["title"][:128]
        await session.commit()
    except IntegrityError:
        await session.rollback()
        project = await session.get(AuthorProject, project_id, populate_existing=True)
        current_rev = project.imported_draft_revision if project and project.imported_draft_revision else current_rev
        return await conflict_or_idempotent()
    return adventure_drafts.detail(row)


@router.post("/adventure-assistant/messages", response_model=adventure_editor.AdventureAssistantReply)
async def adventure_assistant_message(
    body: adventure_editor.AdventureAssistantRequest,
    request: Request,
    session: SessionDep,
    user: UserDep,
) -> adventure_editor.AdventureAssistantReply:
    owner_id = adventure_drafts.owner(user)
    source = body.source
    campaign_id: str | None = None

    if source.kind == "preview":
        document = source.document
        base_revision = 0
    elif source.kind == "draft":
        key = str(source.draft_id)
        current = await adventure_drafts.latest(session, owner_id, key)
        if current is None:
            raise NotFound("черновик приключения не найден")
        if await adventure_drafts.promoted_project(session, owner_id, key):
            raise Conflict("Этот черновик уже переведён в проект")
        if current.revision != source.base_revision:
            raise HTTPException(
                409,
                detail={
                    "message": (
                        f"Черновик уже изменился (сохранена ревизия {current.revision}). "
                        "Откройте актуальную ревизию перед запросом к ассистенту"
                    ),
                    "current_revision": current.revision,
                },
            )
        document = source.document if source.document is not None else current.document
        base_revision = current.revision
    else:
        project = await require_project(session, user, source.project_id)
        if project.imported_draft_id is None or project.imported_draft_revision is None:
            raise NotFound("у проекта нет импортированного приключения")
        if project.imported_draft_revision != source.base_revision:
            raise HTTPException(
                409,
                detail={
                    "message": (
                        f"Проект уже обновлён (сохранена ревизия {project.imported_draft_revision}). "
                        "Откройте актуальную ревизию перед запросом к ассистенту"
                    ),
                    "current_revision": project.imported_draft_revision,
                },
            )
        if source.document is not None:
            document = source.document
        else:
            revision = await session.get(
                ImportedAdventureDraftRevision, (project.imported_draft_id, project.imported_draft_revision)
            )
            if revision is None or revision.owner_id != owner_id:
                raise NotFound("приключение не найдено")
            document = revision.document
        campaign_id = project.workspace_campaign_id
        base_revision = project.imported_draft_revision

    if issues := validate_v2_schema(document):
        raise HTTPException(422, detail={"message": "Ошибка проверки приключения v2", "issues": issues})
    if find_v2_node(document, body.node_id) is None:
        raise NotFound("узел приключения не найден")

    llm = getattr(request.app.state, "studio_llm", request.app.state.hero_llm)
    return await adventure_editor.suggest_node_edits(
        session,
        llm,
        campaign_id=campaign_id,
        document=document,
        node_id=body.node_id,
        base_revision=base_revision,
        message=body.message,
        history=body.history,
    )


@router.post("/projects/{project_id}/scenario-games", response_model=ScenarioGameReceipt, status_code=201)
async def create_project_scenario_game(
    project_id: str,
    body: ScenarioGameCreateRequest,
    session: SessionDep,
    user: UserDep,
) -> ScenarioGameReceipt:
    return await create_scenario_game(session, user, project_id, body)
