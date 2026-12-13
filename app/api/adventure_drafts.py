"""Private, versioned storage for adventure JSON previews."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import SessionDep, UserDep
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.contracts import AuthorProjectCreate
from app.core.authoring.projects import create_project
from app.core.campaigns import AccessDenied, Conflict, NotFound, is_admin
from app.db.models import AuthorProject
from app.db.models import ImportedAdventureDraftRevision as Revision

router = APIRouter(prefix="/adventure-drafts")


class DraftWrite(BaseModel):
    expected_revision: Annotated[int, Field(ge=0, lt=2_147_483_647, strict=True)]
    document: dict[str, Any]


class DraftSummary(BaseModel):
    id: str
    revision: int
    title: str


class DraftDetail(DraftSummary):
    document: dict[str, Any]


class PromoteAdventureDraft(BaseModel):
    expected_revision: Annotated[int, Field(ge=1, strict=True)]


class PromotedAdventureProject(BaseModel):
    project_id: str


def owner(user: UserDep) -> str:
    if not is_admin(user):
        raise AccessDenied("пространство автора доступно только Admin")
    return user.id


def detail(row: Revision) -> DraftDetail:
    return DraftDetail(id=row.draft_id, revision=row.revision, title=row.title, document=row.document)


async def latest(session: SessionDep, owner_id: str, draft_id: str) -> Revision | None:
    return await session.scalar(
        select(Revision)
        .where(Revision.draft_id == draft_id, Revision.owner_id == owner_id)
        .order_by(Revision.revision.desc())
        .limit(1)
    )


async def lock_draft(session: SessionDep, owner_id: str, draft_id: str) -> None:
    # The oldest surviving revision stays fixed as new revisions are appended.
    owned = (Revision.draft_id == draft_id, Revision.owner_id == owner_id)
    oldest = select(func.min(Revision.revision)).where(*owned).scalar_subquery()
    await session.execute(
        update(Revision)
        .where(*owned, Revision.revision == oldest)
        .values(title=Revision.title)
        .execution_options(synchronize_session=False)
    )


async def promoted_project(session: SessionDep, owner_id: str, draft_id: str) -> AuthorProject | None:
    return await session.scalar(
        select(AuthorProject).where(AuthorProject.imported_draft_id == draft_id, AuthorProject.owner_id == owner_id)
    )


@router.get("", response_model=list[DraftSummary])
async def list_drafts(session: SessionDep, user: UserDep) -> list[DraftSummary]:
    owner_id = owner(user)
    latest_revisions = (
        select(Revision.draft_id, func.max(Revision.revision).label("number"))
        .where(
            Revision.owner_id == owner_id,
            ~select(AuthorProject.id).where(AuthorProject.imported_draft_id == Revision.draft_id).exists(),
        )
        .group_by(Revision.draft_id)
        .subquery()
    )
    rows = await session.execute(
        select(Revision.draft_id, Revision.revision, Revision.title, Revision.document)
        .join(latest_revisions, (latest_revisions.c.draft_id == Revision.draft_id)
              & (latest_revisions.c.number == Revision.revision))
        .where(Revision.owner_id == owner_id)
        .order_by(Revision.created_at.desc(), Revision.draft_id)
    )
    return [
        DraftSummary(id=row.draft_id, revision=row.revision, title=row.title)
        for row in rows
        if isinstance(row.document, dict) and row.document.get("schema_version") == 2
    ]


@router.get("/{draft_id}", response_model=DraftDetail)
async def get_draft(draft_id: UUID, session: SessionDep, user: UserDep) -> DraftDetail:
    row = await latest(session, owner(user), str(draft_id))
    if row is None:
        raise NotFound("черновик приключения не найден")
    return detail(row)


@router.put("/{draft_id}", response_model=DraftDetail)
async def put_draft(draft_id: UUID, body: DraftWrite, session: SessionDep, user: UserDep) -> DraftDetail:
    owner_id, key = owner(user), str(draft_id)
    await lock_draft(session, owner_id, key)
    current = await latest(session, owner_id, key)
    if current is None and body.expected_revision:
        raise NotFound("черновик приключения не найден")
    if issues := validate_adventure(body.document):
        raise HTTPException(422, detail={"message": "Ошибка проверки приключения", "issues": issues})

    number = body.expected_revision + 1

    async def previous_result() -> DraftDetail:
        row = await session.get(Revision, (key, number))
        if row is not None and row.owner_id == owner_id and row.document == body.document:
            return detail(row)
        if row is not None and row.owner_id != owner_id:
            raise NotFound("черновик приключения не найден")
        latest_rev = current.revision if current else 0
        raise HTTPException(
            409,
            detail={
                "message": (
                    f"Черновик уже изменился (сохранена ревизия {latest_rev}). "
                    "Откройте сохранённую ревизию перед повторным сохранением"
                ),
                "current_revision": latest_rev,
            },
        )

    if current and current.revision != body.expected_revision:
        return await previous_result()
    if current and await promoted_project(session, owner_id, key):
        raise Conflict("Этот черновик уже переведён в проект")

    row = Revision(
        draft_id=key,
        revision=number,
        owner_id=owner_id,
        title=body.document["adventure"]["title"],
        document=body.document,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return await previous_result()
    return detail(row)


@router.post("/{draft_id}/project", response_model=PromotedAdventureProject)
async def promote_draft(
    draft_id: UUID, body: PromoteAdventureDraft, session: SessionDep, user: UserDep
) -> PromotedAdventureProject:
    owner_id, key = owner(user), str(draft_id)
    await lock_draft(session, owner_id, key)
    current = await latest(session, owner_id, key)
    if current is None:
        raise NotFound("черновик приключения не найден")
    if current.revision != body.expected_revision:
        raise Conflict("Черновик изменился. Откройте актуальную ревизию перед переводом в проект")
    if issues := validate_adventure(current.document):
        raise HTTPException(422, detail={"message": "Ошибка проверки приключения", "issues": issues})
    existing = await promoted_project(session, owner_id, key)
    if existing is not None:
        return PromotedAdventureProject(project_id=existing.id)

    project = await create_project(session, user, AuthorProjectCreate(title=current.title[:128]))
    project.imported_draft_id = key
    project.imported_draft_revision = current.revision
    await session.commit()
    return PromotedAdventureProject(project_id=project.id)
