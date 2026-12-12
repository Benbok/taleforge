"""Подготовка мира по запросу (docs/world-objects-delivery3.md): команды только принимают подготовку и отдают
квитанцию ``{accepted, operation_ref}``; наполняет исполнитель (``app/core/world_generation/service.py``) после
фиксации хода. Чтение статуса ничего не запускает."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.layout.intent import LayoutIntent
from app.core.preparation import receipt
from app.core.world_generation import storage
from app.tools.master.items import _accessible_container, _approach, container_contents
from app.tools.registry import ToolContext, ToolError, tool

# Команды ведущего: ИИ-мастер их не видит (app/agents/master/common.py)
HOST_TOOLS = frozenset(
    {
        "retry_preparation",
        "bind_plot_anchor",
        "prepare_complex",
        "preparation_cost",
    }
)


class RetryPreparationArgs(BaseModel):
    operation_ref: str = Field(description="operation_ref заблокированной подготовки")


@tool(
    "retry_preparation",
    "Команда ведущего: повторить заблокированную подготовку с тем же резервом и seed. Герои ничего не тратят.",
    RetryPreparationArgs,
    closes=False,
)
async def retry_preparation(ctx: ToolContext, a: RetryPreparationArgs) -> dict:
    from app.db.models import WorldGenerationState

    row = await ctx.session.get(WorldGenerationState, a.operation_ref)
    if row is None or row.campaign_id != ctx.campaign.id:
        raise ToolError("подготовка не найдена")
    if row.status != "blocked":
        raise ToolError("повторить можно только заблокированную подготовку")
    if row.last_error == "retired":
        raise ToolError("автоматическое наполнение мест отключено")
    if row.last_error == "unsupported_source" and not row.reservation:
        raise ToolError("профиль места не прошёл проверку: исправьте пакет, повтор с тем же резервом невозможен")
    reason = row.last_error
    storage.retry(row)
    result = {**receipt(row.id), "previous_reason": reason}
    await ctx.record("retry_preparation", target_id=row.target_entity_id, payload=result, hidden=True)
    return result


class SearchContainerArgs(BaseModel):
    character_id: str
    container_id: str


@tool(
    "search_container",
    "Герой обыскивает открытый доступный контейнер и видит его текущее содержимое.",
    SearchContainerArgs,
    ids={"character_id": "characters"},
)
async def search_container(ctx: ToolContext, a: SearchContainerArgs) -> dict:
    hero, container, found = await _accessible_container(ctx, a.character_id, a.container_id)
    if not (container.state or {}).get("world_object", {}).get("access", {}).get("open"):
        raise ToolError("контейнер закрыт")
    _approach(ctx, hero, container, walk=False)
    ctx.closed.add(hero.id)
    return {"container_id": container.id, "status": "ready", "contents": container_contents(ctx, container, found)}


class GenerationStatusArgs(BaseModel):
    operation_ref: str = Field(description="operation_ref из квитанции принятого исследования")


@tool(
    "generation_status",
    "Только чтение: текущий статус подготовки мира по operation_ref из квитанции — unexamined, pending, ready "
    "или blocked с причиной; после ready — созданные объекты. Ничего не запускает и не меняет.",
    GenerationStatusArgs,
    mutating=False,
    closes=False,
)
async def generation_status(ctx: ToolContext, a: GenerationStatusArgs) -> dict:
    from app.core import preparation
    from app.core.campaigns import NotFound

    try:
        return await preparation.generation_status(ctx.session, ctx.campaign.id, a.operation_ref, None)
    except NotFound as e:
        raise ToolError(str(e)) from e


class PrepareComplexArgs(BaseModel):
    location_id: str = Field(description="реальный id места, которое станет комплексом участков")
    intent: LayoutIntent = Field(description="пространственный замысел: части, связи, подходы, дороги и ручьи")


@tool(
    "prepare_complex",
    "Команда ведущего: принимает пространственный замысел места и просит подготовить его структуру — участки и "
    "проходы между ними. Возвращает квитанцию; уже принятый замысел не перестраивается.",
    PrepareComplexArgs,
    ids={"location_id": "locations"},
    closes=False,
)
async def prepare_complex(ctx: ToolContext, a: PrepareComplexArgs) -> dict:
    from app.core import adventure
    from app.core.layout import store as layout_store

    w = ctx.world
    root = w.entities.get(a.location_id)
    if root is None or root.kind != "location" or root.campaign_id != ctx.campaign.id:
        raise ToolError("локация не принадлежит этой кампании")
    if layout_store.complex_of(root) is not None:
        raise ToolError("участок комплекса сам комплексом не становится")
    if adventure.room_of(root) is not None:
        raise ToolError("готовое приключение берёт план места из книги")
    for ap in a.intent.approaches:
        outside = w.entities.get(ap.outside_id or root.id)
        if outside is None or outside.kind != "location":
            raise ToolError(f"подход «{ap.public_name}»: нет места {ap.outside_id}")
    row = await storage.find(ctx.session, ctx.campaign.id, root.id, "location_layout")
    inverse: list = []
    if row is None:
        row = await layout_store.reserve_layout(ctx.session, ctx.campaign, root, a.intent)
        inverse.append({"table": "world_generation_states", "op": "delete", "id": row.id})
    elif (row.reservation or {}).get("intent") != a.intent.model_dump(mode="json"):
        raise ToolError("у места уже есть замысел комплекса: структура не перестраивается")
    storage.activate(row)
    result = {"location_id": root.id, **receipt(row.id)}
    await ctx.record("prepare_complex", target_id=root.id, payload=result, inverse=inverse, hidden=True)
    return result


class PreparationCostArgs(BaseModel):
    location_id: str = Field(description="реальный id места (корня комплекса или обычного)")


@tool(
    "preparation_cost",
    "Только чтение: сколько стоила подготовка места — по фазам: вызовы модели, исправления, токены (и рассуждений), "
    "цена и длительность. Ничего не запускает и не меняет.",
    PreparationCostArgs,
    ids={"location_id": "locations"},
    mutating=False,
    closes=False,
)
async def preparation_cost(ctx: ToolContext, a: PreparationCostArgs) -> dict:
    from app.core import preparation
    from app.core.campaigns import NotFound

    try:
        return await preparation.location_cost(ctx.session, ctx.campaign.id, a.location_id)
    except NotFound as e:
        raise ToolError(str(e)) from e
