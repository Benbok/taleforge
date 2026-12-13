"""Who may read the secrets an author put into a published world."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuthorProject, Campaign, ScenarioSession, User


async def author_secrets_visible(session: AsyncSession, campaign: Campaign, user: User) -> bool:
    """A game launched from an author project keeps the author's plot and setting from every other administrator,
    including the one who owns the game. A game that was not launched from a project has no author to hide from."""
    owner_id = await session.scalar(
        select(AuthorProject.owner_id)
        .join(ScenarioSession, ScenarioSession.project_id == AuthorProject.id)
        .where(ScenarioSession.campaign_id == campaign.id)
    )
    if owner_id is None:
        return True
    return owner_id == user.id
