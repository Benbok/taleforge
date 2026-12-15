"""Author API contracts. Public summaries never contain editor content."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.schemas import BriefIn, MasterIn


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class AuthorProjectCreate(Contract):
    title: str = Field(min_length=1, max_length=128)
    brief: BriefIn = Field(default_factory=BriefIn)
    difficulty: Literal["easy", "normal", "hard", "deadly"] = "normal"
    master: MasterIn = Field(default_factory=MasterIn)
    budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class CatalogVisibility(Contract):
    listed: bool


class AuthorProjectRename(Contract):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class ProjectSummary(Contract):
    id: str
    title: str
    draft_revision: int
    budget_usd: float | None = None
    status: Literal["draft", "published", "changed"] = "draft"
    latest_version: int | None = None
    listed: bool = True
    imported_adventure: bool = True


class ProjectDetail(ProjectSummary):
    ruleset_id: str = "universal"
    brief: BriefIn = Field(default_factory=BriefIn)


class ProjectDirectoryEntry(Contract):
    id: str
    title: str
    author_name: str
    can_edit: bool


class ProjectView(Contract):
    project: ProjectDetail


class ProjectLaunchSettings(Contract):
    collect_duration_sec: int = Field(ge=1, le=3600, strict=True)
    voting_duration_sec: int = Field(ge=1, le=3600, strict=True)
    roll_duration_sec: int = Field(ge=1, le=3600, strict=True)
    players: int = Field(ge=1, le=6, strict=True)


class CatalogEntryOut(Contract):
    """A listed JSON v2 world in the shared catalog: public summary only, never the author document."""

    version_id: str
    project_id: str
    title: str
    author_name: str
    version: int
    public_summary: dict
    published_at: str
    cover_thumbnail_url: str | None = None
    imported_adventure: bool = True
