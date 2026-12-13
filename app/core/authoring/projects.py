"""Author ownership checks and creation of an isolated project workspace."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authoring.contracts import AuthorProjectCreate
from app.core.campaigns import AccessDenied, NotFound, create_world, is_admin
from app.db.models import AuthorProject, User
from app.rules.universal.engine import UniversalEngine


async def require_project(
    session: AsyncSession, user: User, project_id: str, *, allow_imported: bool = True
) -> AuthorProject:
    project = await session.get(AuthorProject, project_id)
    if not is_admin(user) or project is None or project.owner_id != user.id or project.archived_at is not None:
        raise NotFound("проект не найден")
    return project


async def create_project(session: AsyncSession, owner: User, request: AuthorProjectCreate) -> AuthorProject:
    if not is_admin(owner):
        raise AccessDenied("проекты создаёт только Admin")
    world = await create_world(
        session,
        owner,
        name=request.title,
        ruleset_version=UniversalEngine.version,
        pack=None,
        difficulty=request.difficulty,
        players=None,
        master={**request.master.model_dump(), "type": "agent"},
        owner_plays=False,
        brief=request.brief.model_dump(exclude_defaults=True),
        purpose="author_workspace",
        settings={
            "tts_enabled": False,
            "audio_enabled": False,
            "narrative_mode": "strict",
        },
    )
    project = AuthorProject(
        owner_id=owner.id, title=request.title, workspace_campaign_id=world.id, budget_usd=request.budget_usd
    )
    session.add(project)
    await session.flush()
    return project


def is_listed(project: AuthorProject) -> bool:
    """Hidden worlds stay with their author and are neither shown in the catalog nor launchable by others."""
    return not (project.dependencies or {}).get("catalog_hidden")
