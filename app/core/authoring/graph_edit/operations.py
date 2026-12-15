"""Typed author decisions and the operations they authorize."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, StringConstraints, field_validator, model_validator

from app.core.authoring.contracts import Contract
from app.core.authoring.graph_edit.json_text import contains_lone_surrogate

EntityId = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_-]*$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
Outcome = Literal["success", "failure"]
ApproachId = EntityId | Literal["$improvised", "$unmatched"]


class ExistingTarget(Contract):
    kind: Literal["existing"]
    node_id: EntityId


class NewEndingTarget(Contract):
    kind: Literal["new_ending"]
    node_id: EntityId
    title: Text
    description: Text
    branch_id: EntityId | None = None

    @field_validator("title", "description")
    @classmethod
    def _valid_text(cls, value: str) -> str:
        if not value.strip() or contains_lone_surrogate(value):
            raise ValueError("Текст финала должен содержать корректные символы Unicode и не быть пустым")
        return value


class _Decision(Contract):
    conflict_key: str = Field(min_length=1, max_length=512)


class AddTransitionDecision(_Decision):
    kind: Literal["add_transition"]
    transition_id: EntityId
    target: Annotated[ExistingTarget | NewEndingTarget, Field(discriminator="kind")]


class ApproachTrigger(Contract):
    kind: Literal["approach"]
    approach_id: ApproachId
    outcome: Outcome


class ReadyTrigger(Contract):
    kind: Literal["ready"]


class ExpectedTransition(Contract):
    from_node_id: EntityId
    to_node_id: EntityId
    trigger: Annotated[ApproachTrigger | ReadyTrigger, Field(discriminator="kind")]


class RebindTransitionDecision(_Decision):
    kind: Literal["rebind_transition"]
    expected: ExpectedTransition
    approach_id: ApproachId
    outcome: Outcome
    target: Annotated[ExistingTarget | NewEndingTarget, Field(discriminator="kind")]


class RemoveTransitionDecision(_Decision):
    kind: Literal["remove_transition"]
    expected: ExpectedTransition


class ActionReference(Contract):
    node_id: EntityId
    approach_id: ApproachId


class RebindRouteStepDecision(_Decision):
    kind: Literal["rebind_route_step"]
    expected: ActionReference
    approach_id: ApproachId


class RebindClueSourceDecision(_Decision):
    kind: Literal["rebind_clue_source"]
    expected: ActionReference
    approach_id: ApproachId
    outcome: Outcome
    allow_add_effect: StrictBool = False


ManualDecision = Annotated[
    AddTransitionDecision | RebindTransitionDecision | RemoveTransitionDecision
    | RebindRouteStepDecision | RebindClueSourceDecision,
    Field(discriminator="kind"),
]


class AddEnding(Contract):
    kind: Literal["add_ending"] = "add_ending"
    turn: int
    target: NewEndingTarget


class AddTransition(Contract):
    kind: Literal["add_transition"] = "add_transition"
    transition_id: EntityId
    from_node_id: str
    approach_id: str
    outcome: Outcome
    to_node_id: str


class RebindTransition(Contract):
    kind: Literal["rebind_transition"] = "rebind_transition"
    transition_id: EntityId
    expected: ExpectedTransition
    approach_id: ApproachId
    outcome: Outcome
    to_node_id: EntityId


class RemoveTransition(Contract):
    kind: Literal["remove_transition"] = "remove_transition"
    transition_id: EntityId
    expected: ExpectedTransition


class RebindRouteStep(Contract):
    kind: Literal["rebind_route_step"] = "rebind_route_step"
    task_id: EntityId
    route_id: EntityId
    expected: ActionReference
    approach_id: ApproachId


class RebindClueSource(Contract):
    kind: Literal["rebind_clue_source"] = "rebind_clue_source"
    clue_id: EntityId
    expected: ActionReference
    approach_id: ApproachId
    outcome: Outcome
    add_effect: bool
    effect_field: Literal["on_success", "on_failure"]


NodeContentField = Literal["title", "description", "objective", "author_notes"]
ApproachContentField = Literal["title", "description"]


class SetNodeField(Contract):
    """Update a text field on an existing node (empty author_notes removes the key)."""

    kind: Literal["set_node_field"] = "set_node_field"
    node_id: EntityId
    field: NodeContentField
    value: str = Field(max_length=20_000)

    @model_validator(mode="after")
    def _validate_value(self) -> "SetNodeField":
        if contains_lone_surrogate(self.value):
            raise ValueError("Текст поля содержит некорректные символы Unicode")
        if self.field != "author_notes" and not self.value.strip():
            raise ValueError("Текст поля не должен быть пустым")
        return self


class SetNpcLine(Contract):
    """Add or update an NPC dialogue line on an opening or scene node."""

    kind: Literal["set_npc_line"] = "set_npc_line"
    node_id: EntityId
    npc_id: EntityId
    line_index: int | None = Field(default=None, ge=0, le=50)
    text: Text

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        if not value.strip() or contains_lone_surrogate(value):
            raise ValueError("Текст реплики NPC не должен быть пустым и должен содержать корректные символы Unicode")
        return value


class AppendNpcLine(Contract):
    """Append a new NPC dialogue line to an opening or scene node."""

    kind: Literal["append_npc_line"] = "append_npc_line"
    node_id: EntityId
    npc_id: EntityId
    text: Text

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        if not value.strip() or contains_lone_surrogate(value):
            raise ValueError("Текст реплики NPC не должен быть пустым и должен содержать корректные символы Unicode")
        return value


class SetApproachField(Contract):
    """Update title or description on an existing scene approach."""

    kind: Literal["set_approach_field"] = "set_approach_field"
    node_id: EntityId
    approach_id: EntityId
    field: ApproachContentField
    value: Text

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: str) -> str:
        if not value.strip() or contains_lone_surrogate(value):
            raise ValueError("Текст способа не должен быть пустым и должен содержать корректные символы Unicode")
        return value


GraphOperation = (
    AddEnding
    | AddTransition
    | RebindTransition
    | RemoveTransition
    | RebindRouteStep
    | RebindClueSource
    | SetNodeField
    | SetNpcLine
    | AppendNpcLine
    | SetApproachField
)
