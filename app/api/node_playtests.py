"""Author-only HTTP transport for ephemeral node playtests."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.agents.master.scenario import ScenarioMasterError
from app.api.deps import SessionDep, UserDep
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.projects import require_project
from app.core.campaigns import NotFound
from app.core.scenario_game.graph_v2 import v2_nodes_index
from app.core.scenario_game.playtest import PlaytestView
from app.core.scenario_game.resolution import ResolutionError

router = APIRouter(prefix="/projects/{project_id}/node-playtests")


class NodePlaytestStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document: dict[str, Any]
    node_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]


class NodePlaytestTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    step: Annotated[int, Field(ge=0, strict=True)]


@router.post("", status_code=201)
async def start_node_playtest(
    project_id: str, body: NodePlaytestStart, request: Request, session: SessionDep, user: UserDep,
) -> PlaytestView:
    project = await require_project(session, user, project_id)
    if project.imported_draft_id is None:
        raise NotFound("у проекта нет импортированного приключения")
    try:
        size = len(json.dumps(body.document, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, detail="Некорректный документ симуляции") from exc
    if size > 1024 * 1024:
        raise HTTPException(413, detail="Документ симуляции больше 1 МБ")
    if issues := validate_adventure(body.document):
        first = issues[0]
        raise HTTPException(422, detail={
            "message": f"Документ не прошёл проверку: {first['path']} — {first['message']}", "issues": issues,
        })
    if body.node_id not in v2_nodes_index(body.document):
        raise HTTPException(422, detail="Выбранного узла нет в документе симуляции")
    return request.app.state.node_playtests.start(project_id, user.id, body.document, body.node_id)


@router.post("/{playtest_id}/turns")
async def playtest_turn(
    project_id: str, playtest_id: str, body: NodePlaytestTurn, request: Request, session: SessionDep, user: UserDep,
) -> PlaytestView:
    await require_project(session, user, project_id)
    run = request.app.state.node_playtests.get(project_id, user.id, playtest_id)
    # Release the read transaction before waiting for the model.
    await session.rollback()
    try:
        return await run.turn(body.text, body.step, request.app.state.hero_llm, request.app.state.dice_factory())
    except ScenarioMasterError as exc:
        raise HTTPException(502, detail="Мастер не вернул допустимое решение. Попробуйте повторить ход.") from exc
    except ResolutionError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
