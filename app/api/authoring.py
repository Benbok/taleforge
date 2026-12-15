"""Author workspace API for JSON v2 adventures."""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.agents import adventure_editor, adventure_proposal
from app.api import adventure_drafts, node_playtests
from app.api.deps import SessionDep, UserDep
from app.core.authoring.adventure_document import find_v2_node, validate_adventure
from app.core.authoring.assistant_proposal import safe_validate_v2_schema
from app.core.authoring.contracts import (
    AuthorProjectRename,
    CatalogVisibility,
    ProjectDetail,
    ProjectDirectoryEntry,
    ProjectLaunchSettings,
    ProjectSummary,
    ProjectView,
)
from app.core.authoring.graph_edit.analyze import analyze_graph_edit
from app.core.authoring.graph_edit.telemetry import log_graph_edit_event
from app.core.authoring.graph_edit.transaction import plan_manual_graph_edit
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
router.include_router(node_playtests.router)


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


def _launch_settings(project: AuthorProject) -> ProjectLaunchSettings:
    return ProjectLaunchSettings(
        collect_duration_sec=project.collect_duration_sec,
        voting_duration_sec=project.voting_duration_sec,
        roll_duration_sec=project.roll_duration_sec,
        players=project.players,
    )


@router.get("/projects/{project_id}/launch-settings", response_model=ProjectLaunchSettings)
async def project_launch_settings(
    project_id: str, session: SessionDep, user: UserDep
) -> ProjectLaunchSettings:
    """Return the saved defaults for a new test scenario game of this project."""
    project = await require_project(session, user, project_id)
    return _launch_settings(project)


@router.put("/projects/{project_id}/launch-settings", response_model=ProjectLaunchSettings)
async def update_project_launch_settings(
    project_id: str,
    body: ProjectLaunchSettings,
    session: SessionDep,
    user: UserDep,
) -> ProjectLaunchSettings:
    """Persist the author's timing and player-slot defaults for future test games."""
    project = await require_project(session, user, project_id)
    project.collect_duration_sec = body.collect_duration_sec
    project.voting_duration_sec = body.voting_duration_sec
    project.roll_duration_sec = body.roll_duration_sec
    project.players = body.players
    await session.commit()
    return _launch_settings(project)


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


async def _resolve_assistant_source(
    session: SessionDep,
    user: UserDep,
    source: adventure_editor.AssistantSource,
) -> tuple[dict, dict | None, int, str | None, str]:
    owner_id = adventure_drafts.owner(user)
    campaign_id: str | None = None
    saved_document: dict | None = None

    if source.kind == "preview":
        return source.document, None, 0, None, "preview"

    if source.kind == "draft":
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
        saved_document = current.document
        document = source.document if source.document is not None else current.document
        return document, saved_document, current.revision, None, key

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
    revision = await session.get(
        ImportedAdventureDraftRevision, (project.imported_draft_id, project.imported_draft_revision)
    )
    if revision is None or revision.owner_id != owner_id:
        raise NotFound("приключение не найдено")
    saved_document = revision.document
    document = source.document if source.document is not None else revision.document
    campaign_id = project.workspace_campaign_id
    return document, saved_document, project.imported_draft_revision, campaign_id, source.project_id


def _ensure_saved_revision_valid(saved_document: dict | None) -> None:
    if saved_document is None:
        saved_issues = [{"path": "(корень)", "message": "Сохранённая ревизия не содержит JSON-объект."}]
    else:
        saved_issues = safe_validate_v2_schema(saved_document)
    if saved_issues:
        raise HTTPException(
            409,
            detail={
                "message": (
                    "Сохранённая ревизия повреждена и не проходит проверку схемы v2; "
                    "запрос к ассистенту не отправлен."
                ),
                "issues": saved_issues,
            },
        )


@router.post("/adventure-assistant/proposals", response_model=adventure_proposal.AdventureProposalReply)
async def adventure_assistant_proposal(
    body: adventure_proposal.AdventureProposalRequest,
    request: Request,
    session: SessionDep,
    user: UserDep,
) -> adventure_proposal.AdventureProposalReply:
    document, saved_document, base_revision, campaign_id, source_ref = await _resolve_assistant_source(
        session, user, body.source
    )
    if body.source.kind != "preview":
        _ensure_saved_revision_valid(saved_document)

    if any(0xD800 <= ord(char) <= 0xDFFF for char in body.node_id):
        raise HTTPException(
            422,
            detail={"message": "Идентификатор узла содержит некорректные символы Unicode"},
        )

    replacing_full_document = (
        body.workspace is not None
        and body.workspace.scope == "document"
        and body.workspace.editor_text is not None
    )
    if not replacing_full_document:
        if issues := safe_validate_v2_schema(document):
            raise HTTPException(422, detail={"message": "Ошибка проверки приключения v2", "issues": issues})
        if find_v2_node(document, body.node_id) is None:
            raise NotFound("узел приключения не найден")

    llm = getattr(request.app.state, "studio_llm", getattr(request.app.state, "hero_llm", None))
    return await adventure_proposal.propose_adventure_edits(
        session,
        llm,
        campaign_id=campaign_id,
        document=document,
        saved_document=saved_document,
        node_id=body.node_id,
        base_revision=base_revision,
        message=body.message,
        history=body.history,
        workspace=body.workspace,
        source_kind=body.source.kind,
        source_ref=source_ref,
    )


@router.post("/adventure-assistant/messages", response_model=adventure_editor.AdventureAssistantReply)
async def adventure_assistant_message(
    body: adventure_editor.AdventureAssistantRequest,
    session: SessionDep,
    user: UserDep,
) -> adventure_editor.AdventureAssistantReply:
    source = body.source
    document, _saved_document, base_revision, _campaign_id, source_ref = await _resolve_assistant_source(
        session, user, source
    )

    if any(0xD800 <= ord(char) <= 0xDFFF for char in body.node_id):
        raise HTTPException(
            422,
            detail={"message": "Идентификатор узла содержит некорректные символы Unicode"},
        )
    context = {
        "node_id": body.node_id,
        "text": body.graph_edit.text,
        "request_id": body.graph_edit.request_id,
        "base_revision": base_revision,
        "source_scope": source.kind,
        "source_ref": source_ref,
    }
    if isinstance(body.graph_edit, adventure_editor.GraphEditManualContext):
        started = time.perf_counter()
        analysis = await asyncio.to_thread(
            plan_manual_graph_edit,
            document,
            expected_snapshot=body.graph_edit.expected_snapshot,
            decisions=body.graph_edit.decisions,
            **context,
        )
        log_graph_edit_event(
            mode="manual",
            source_scope=source.kind,
            graph_data=analysis,
            duration_ms=round((time.perf_counter() - started) * 1000),
            input_chars=len(body.graph_edit.text),
        )
    else:
        started = time.perf_counter()
        analysis = await asyncio.to_thread(analyze_graph_edit, document, **context)
        log_graph_edit_event(
            mode="analyze",
            source_scope=source.kind,
            graph_data=analysis,
            duration_ms=round((time.perf_counter() - started) * 1000),
            input_chars=len(body.graph_edit.text),
        )
    return adventure_editor.AdventureAssistantReply(
        message="Решения проверены." if body.graph_edit.mode == "manual" else "Анализ связей выполнен.",
        node_id=body.node_id,
        base_revision=base_revision,
        graph_edit=adventure_editor.GraphEditReply(**analysis),
    )


@router.post("/projects/{project_id}/scenario-games", response_model=ScenarioGameReceipt, status_code=201)
async def create_project_scenario_game(
    project_id: str,
    body: ScenarioGameCreateRequest,
    session: SessionDep,
    user: UserDep,
) -> ScenarioGameReceipt:
    return await create_scenario_game(session, user, project_id, body)
