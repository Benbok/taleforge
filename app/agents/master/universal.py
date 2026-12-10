"""Freeform Universal admission, atomic receipts and restartable narration."""

from __future__ import annotations

import json
import logging
from time import monotonic

from sqlalchemy import func, select

from app.agents.llm import decide_model_for, model_for, review_model_for
from app.agents.master.action_admission import obtain_prepared_action
from app.agents.master.action_results import mark_source, prepared_outcome, public_outcome
from app.agents.master.helpers import _batches
from app.agents.master.investment import decide_investment
from app.core.campaigns import Viewer, master_seat
from app.core.chat import active_session
from app.core.llm_diagnostics import message_sizes, reply_metrics
from app.core.universal.action_intents import LegacyAdmission
from app.core.universal.profiles import load_actor
from app.core.universal.resolution import ResolutionContext, resolve_action
from app.core.universal.rolls import ensure_completion_message, ensure_roll_message
from app.core.universal.scene import universal_scene
from app.db.models import (
    AgentConfig,
    Campaign,
    Character,
    Event,
    LlmCall,
    MasterTurn,
    Message,
    Scene,
    User,
    now,
)
from app.gateway.events import publish_message
from app.rules.universal.failures import ActionModelError, action_failure

Admission = LegacyAdmission


log = logging.getLogger(__name__)

STRUCTURED_MAX_TOKENS = 16384
NARRATION_MAX_TOKENS = 8192


def provider_schema(model) -> dict:
    """Tool schema for the provider. Gemini answers 400 to array length limits on larger closed schemas,
    so they are left out here; the server still enforces every limit when it validates the reply."""

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in {"minItems", "maxItems"}}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    return strip(model.model_json_schema())


def world_rules(secret):
    """What the world says about itself, for deciding what is possible. Never the private notes."""
    studio = ((secret.setting or {}).get("studio") or {}) if secret else {}
    return {key: str(studio.get(key) or "") for key in ("laws", "powers", "world")}


def _input_sizes(purpose, payload, options) -> dict | None:
    """Sizes of what was sent, by part and never the content, so growth over a long game can be seen."""
    try:
        tools = options.get("tools") or []
        if purpose == "exploration_decide":
            from app.agents.master.prompting.messages import request_size

            return {"request_size": request_size(payload, tools[0]["function"]["parameters"])}
        return {"message_sizes": message_sizes(payload, tools)}
    except Exception:  # noqa: BLE001 — diagnostics never break a turn
        log.warning("Could not measure the %s input", purpose, exc_info=True)
        return None


STRUCTURED_PURPOSES = frozenset(
    {"decide", "exploration_decide", "intent_review", "narration_review", "world_prepare", "world_review"}
)


async def _call(service, campaign, turn, purpose, payload, *, generation_id=None):
    async with service.maker() as s:
        spent = await s.scalar(select(func.sum(LlmCall.cost)).where(LlmCall.campaign_id == campaign.id)) or 0
        limit = (campaign.settings or {}).get("spend_limit_usd")
        if limit is not None and spent >= float(limit):
            raise ValueError("Model spending limit exhausted")
        cfg = (
            await s.get(AgentConfig, master_seat(campaign).agent_config_id)
            if master_seat(campaign).agent_config_id
            else None
        )
        api_base = (cfg.settings or {}).get("api_base") if cfg else None
        if cfg is None or cfg.provider == "env" or cfg.model == "env":
            model = decide_model_for() if purpose in STRUCTURED_PURPOSES else model_for()
        else:
            model = model_for(cfg.provider, cfg.model)
        if purpose in {"intent_review", "narration_review"}:
            review_model = review_model_for(model)
            if review_model.partition("/")[0] != model.partition("/")[0]:
                api_base = None
            model = review_model
        # structured decisions and reviews are read by code: they run cold, only the storyteller keeps its temperature
        temperature = 0.2 if purpose in STRUCTURED_PURPOSES else cfg.temperature if cfg else 0.8
    # reasoning shares this budget with the text; a plot with its cast thinks longer than a narration does
    options = {"max_tokens": STRUCTURED_MAX_TOKENS if purpose == "world_secrets" else NARRATION_MAX_TOKENS}
    if purpose in STRUCTURED_PURPOSES:
        from app.agents.master.exploration import NarrationReview
        from app.core.universal.action_intents import ActionIntent
        from app.rules.universal.exploration import IntentReview, IntentV2
        from app.rules.universal.world import WorldScenePlan, WorldSceneReview

        schema = {
            "decide": ActionIntent,
            "exploration_decide": IntentV2,
            "intent_review": IntentReview,
            "narration_review": NarrationReview,
            "world_prepare": WorldScenePlan,
            "world_review": WorldSceneReview,
        }[purpose]

        options = dict(
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "submit_action",
                        "description": "Semantic intent for server validation",
                        "parameters": provider_schema(schema),
                    },
                }
            ],
            tool_choice={"type": "function", "function": {"name": "submit_action"}},
            # A thinking model spends this budget on reasoning first; a cut-off tool call is no answer at all.
            max_tokens=STRUCTURED_MAX_TOKENS,
        )
    started = monotonic()
    if purpose in {"exploration_decide", "intent_review"}:
        from app.agents.master.prompting.messages import cacheable

        payload = cacheable(payload, model)
    try:
        reply = await service.llm.complete(payload, model=model, api_base=api_base, temperature=temperature, **options)
    except Exception as exc:
        async with service.maker() as s:
            s.add(
                LlmCall(
                    campaign_id=campaign.id,
                    turn_id=turn,
                    generation_id=generation_id,
                    purpose=purpose,
                    model=model,
                    latency_ms=int((monotonic() - started) * 1000),
                    error=type(exc).__name__,
                )
            )
            await s.commit()
        raise ActionModelError() from exc
    async with service.maker() as s:
        s.add(
            LlmCall(
                campaign_id=campaign.id,
                turn_id=turn,
                generation_id=generation_id,
                purpose=purpose,
                model=reply.model or model,
                tokens_in=reply.tokens_in,
                tokens_out=reply.tokens_out,
                cost=reply.cost,
                latency_ms=int((monotonic() - started) * 1000),
                diagnostics=_input_sizes(purpose, payload, options),
                **reply_metrics(reply),
            )
        )
        await s.commit()
    action_call = (
        next((call for call in reply.tool_calls if call.name == "submit_action"), None) if "tools" in options else None
    )
    if action_call is not None and not reply.blocked:
        return json.dumps(action_call.arguments, ensure_ascii=False)
    if reply.blocked or not reply.text.strip():
        raise ValueError("Model returned no usable text")
    return reply.text


async def run_universal_turn(service, cid, place=None):
    async with service.intro_lock(cid):
        pass  # the session greeting is written first; a turn never answers over it
    async with service.maker() as s:
        c = await s.get(Campaign, cid)
        if c is None or master_seat(c).occupant_type != "agent":
            return None
        game = await active_session(s, cid)
        if game is None:
            return None
        # Failed/incomplete Universal work retains the original source IDs and admission.
        turns = list(
            await s.scalars(
                select(MasterTurn)
                .where(MasterTurn.campaign_id == cid, MasterTurn.session_id == game.id, MasterTurn.status != "done")
                .order_by(MasterTurn.started_at)
            )
        )
        turn = next(
            (
                t
                for t in turns
                if (t.trace or {}).get("universal")
                and (t.status == "running" or (t.trace or {}).get("recovery_attempts", 0) < 2)
            ),
            None,
        )
        if turn is None:
            batches, groups = await _batches(s, c, game.id)
            if not batches:
                return None
            if place not in batches:
                place = min(batches, key=lambda p: batches[p][0].seq)
            rows = batches[place]
            audience = None if place is None else [h.seat_id for h in groups.get(place, []) if h.seat_id]
            restricted = [set(m.visible_to) for m in rows if m.visible_to is not None]
            if restricted:
                heroes = groups.get(place, []) if place is not None else [h for hs in groups.values() for h in hs]
                seats = {h.seat_id for h in heroes if h.seat_id}
                audience = sorted(seats.intersection(*restricted))
            turn = MasterTurn(
                campaign_id=cid,
                session_id=game.id,
                upto_seq=rows[-1].seq,
                trace={
                    "universal": True,
                    "sources": [m.id for m in rows],
                    "audience": audience,
                    "admissions": {},
                    "outcomes": {},
                    "scene": {},
                },
            )
            s.add(turn)
            await s.flush()
            for m in rows:
                m.turn_id = turn.id
        turn.status = "running"
        await s.commit()
        tid, trace = turn.id, dict(turn.trace)
    ids = trace["sources"]
    if trace.get("audience") is not None:
        service._audience[cid] = trace["audience"]
    await service._states(cid, ids, "processing")
    try:
        await service._status(cid, "listening")
        for mid in ids:
            if mid in trace["outcomes"]:
                from app.core.universal.combat import enemy_source_key

                async with service.maker() as s:
                    from app.agents.master.public_context import scene_audience
                    from app.agents.master.universal_story import result_scene

                    scenes = trace.setdefault("result_scenes", {})
                    if mid not in scenes:
                        scenes[mid] = await result_scene(s, c, mid)
                    audiences = trace.setdefault("result_audiences", {})
                    if mid not in audiences:
                        audiences[mid] = await scene_audience(s, cid, trace.get("audience"), scenes[mid])
                    card = await ensure_roll_message(s, cid, game.id, tid, mid, trace["result_audiences"][mid])
                    enemy_card = await ensure_roll_message(
                        s, cid, game.id, tid, enemy_source_key(mid), trace["result_audiences"][mid]
                    )
                    completion_card = await ensure_completion_message(
                        s, cid, game.id, tid, mid, trace["result_audiences"][mid]
                    )
                    await s.commit()
                if card:
                    await publish_message(service.bus, card)
                if enemy_card:
                    await publish_message(service.bus, enemy_card)
                if completion_card:
                    await publish_message(service.bus, completion_card)
                continue
            async with service.maker() as s:
                msg = await s.get(Message, mid)
                hero = await s.scalar(
                    select(Character).where(
                        Character.campaign_id == cid,
                        Character.seat_id == msg.seat_id,
                        Character.status.in_(["active", "approved"]),
                    )
                )
                if hero is None:
                    raise ValueError("Source seat has no admitted hero")
                seat = next(x for x in c.seats if x.id == msg.seat_id)
                if msg.author_user_id and msg.author_user_id not in {seat.user_id, seat.stand_in_user_id}:
                    raise ValueError("Source author does not control hero")
                hero_id = hero.id
                world_scene = await s.get(Scene, cid)
                origin = hero.location_id or (world_scene.location_id if world_scene else None)
                already_applied = await s.scalar(
                    select(Event.id).where(
                        Event.campaign_id == cid,
                        Event.idempotency_key == mid,
                    )
                )
            from app.agents.master.world import prepare_scene
            from app.core.universal.world_generation import enabled as world_enabled

            if world_enabled(c) and not already_applied and origin:
                await prepare_scene(service, c, tid, origin, source_id=mid)
            async with service.maker() as s:
                msg = await s.get(Message, mid)
                hero = await s.get(Character, hero_id)
                sh, resources = await load_actor(s, cid, hero.id)
                user = await s.get(User, seat.user_id)
                from app.agents.master.prompting.context import build_decide_context

                context = await build_decide_context(
                    s, c, hero, seat, msg.content, upto_seq=msg.seq - 1, audience=trace.get("audience")
                )
                public_scene = context["scene"]
                receipt = await s.scalar(select(Event).where(Event.campaign_id == cid, Event.idempotency_key == mid))
                old_receipt = receipt is not None and receipt.payload.get("schema_version") != 2
                allowed_targets = {e["id"] for e in public_scene.get("entities", [])}
                allowed_targets.add(hero.id)
                visible_heroes = await s.scalars(
                    select(Character).where(
                        Character.campaign_id == cid,
                        Character.location_id == hero.location_id,
                        Character.seat_id.is_not(None),
                        Character.status.in_(["active", "approved"]),
                    )
                )
                allowed_targets.update(h.id for h in visible_heroes)
            context["actor_id"] = hero.id
            context["allowed_target_ids"] = sorted(allowed_targets)
            scope = dict(
                user_id=msg.author_user_id or seat.user_id,
                seat_id=seat.id,
                actor_id=hero.id,
                allowed_target_ids=frozenset(allowed_targets),
            )

            async def ask(payload):
                return await _call(service, c, tid, "decide", payload)

            old_prepared = trace.get("prepared", {}).get(mid)
            old_admission = trace.get("admissions", {}).get(mid)
            legacy = mid not in trace.get("exploration_bindings", {}) and (
                old_receipt
                or (old_prepared is not None and old_prepared.get("version") == 1)
                or (old_admission is not None and old_admission.get("schema_version") != 2)
            )
            if legacy:
                compiled = await obtain_prepared_action(service, c, tid, mid, trace, context, scope, ask)
            else:
                from app.agents.master.exploration import obtain_exploration_action

                async def ask_v2(purpose, payload):
                    return await _call(service, c, tid, purpose, payload)

                compiled = await obtain_exploration_action(service, c, tid, mid, trace, context, scope, ask_v2)
            if (
                world_enabled(c)
                and not already_applied
                and compiled.proposal is not None
                and getattr(compiled, "schema_version", None) == 2
            ):
                destinations = {
                    op.destination_id for op in compiled.proposal.operations if op.kind == "move" and op.destination_id
                }
                for destination in sorted(destinations):
                    await prepare_scene(service, c, tid, destination, source_id=mid)
            trace["scene"] = public_scene
            outcome = prepared_outcome(compiled)
            if compiled.proposal is not None:
                preroll, invest = None, False
                if not already_applied:
                    preroll, invest = await decide_investment(
                        service,
                        c,
                        game.id,
                        tid,
                        trace,
                        compiled,
                        mid,
                        sh,
                        resources,
                        seat.id,
                        ask_player=seat.occupant_type == "human",
                    )
                async with service.maker() as s:
                    await service._status(cid, "rolling")
                    enemy_card = None
                    if getattr(compiled, "schema_version", None) == 2:
                        from app.core.universal.combat import enemy_source_key, run_exchange

                        ctx = ResolutionContext(
                            s, cid, **scope, dice=service.dice_factory(), preroll=preroll, invest=invest
                        )
                        results = await run_exchange(ctx, compiled.proposal, request_key=mid)
                        result = results[0]
                    else:
                        results = []
                        result = await resolve_action(
                            ResolutionContext(s, cid, **scope, dice=service.dice_factory()), compiled.proposal, mid
                        )
                    outcome = public_outcome(result, compiled.public_reason)
                    if getattr(compiled, "scene_note", ""):
                        outcome["scene_note"] = compiled.scene_note  # for the writer; the roll card never shows it
                    trace["scene"] = await universal_scene(s, c, Viewer(user, c, seat))
                    from app.agents.master.public_context import scene_audience

                    trace.setdefault("result_scenes", {})[mid] = trace["scene"]
                    trace.setdefault("result_audiences", {})[mid] = await scene_audience(
                        s, cid, trace.get("audience"), trace["scene"]
                    )
                    if results:
                        from app.core.universal.effects import scope_changes
                        from app.db.models import CombatExchange
                        from app.rules.universal.exploration import EffectChange

                        exchange = await s.scalar(
                            select(CombatExchange).where(
                                CombatExchange.campaign_id == cid, CombatExchange.source_key == mid
                            )
                        )
                        outcome["enemy_reply"] = [public_outcome(reply, "Ответ врага") for reply in results[1:]]
                        changes = await scope_changes(
                            ctx, [EffectChange.model_validate(change) for change in exchange.changes]
                        )
                        outcome["completion"] = [
                            change.model_dump(mode="json") for change in changes if not change.private
                        ]
                        enemy_card = await ensure_roll_message(
                            s, cid, game.id, tid, enemy_source_key(mid), trace["result_audiences"][mid]
                        )
                    card = await ensure_roll_message(s, cid, game.id, tid, mid, trace["result_audiences"][mid])
                    completion_card = await ensure_completion_message(
                        s, cid, game.id, tid, mid, trace["result_audiences"][mid]
                    )
                    await s.commit()
                if card:
                    await publish_message(service.bus, card)
                if enemy_card:
                    await publish_message(service.bus, enemy_card)
                if completion_card:
                    await publish_message(service.bus, completion_card)
            trace.setdefault("result_scenes", {})[mid] = trace["scene"]
            trace["outcomes"][mid] = outcome
            async with service.maker() as s:
                t = await s.get(MasterTurn, tid)
                t.trace = dict(trace)
                source = await s.get(Message, mid)
                mark_source(source, outcome)
                await s.commit()
        from app.agents.master.universal_story import describe_turn

        await describe_turn(service, c, game, tid, trace)
        from app.agents.master.universal_threads import after_turn

        await after_turn(service, cid)
        async with service.maker() as s:
            t = await s.get(MasterTurn, tid)
            t.status, t.finished_at = "done", now()
            t.trace = dict(trace)
            for mid in ids:
                source = await s.get(Message, mid)
                if source is not None:
                    mark_source(source, trace["outcomes"][mid])
            await s.commit()
        from app.core.universal.publication import publish_game_state

        async with service.maker() as s:
            await publish_game_state(s, service.bus, await s.get(Campaign, cid))
        async with service.maker() as s:
            for mid in ids:
                source = await s.get(Message, mid)
                if source is not None:
                    await publish_message(service.bus, source, state="answered")
        await service._states(cid, ids, "answered")
        return tid
    except Exception as exc:
        if getattr(exc, "operation_ref", None):
            trace["world_preparation_ref"] = exc.operation_ref
        async with service.maker() as s:
            t = await s.get(MasterTurn, tid)
            t.status = "failed"
            t.trace = {**trace, "error": str(exc)[:500]}
            failed_sources = []
            for mid in ids:
                source = await s.get(Message, mid)
                if source is None:
                    continue
                outcome = trace["outcomes"].get(mid)
                if outcome and outcome.get("failure"):
                    mark_source(source, outcome)
                else:
                    failure = (
                        action_failure("narration_unavailable")
                        if outcome
                        else getattr(exc, "failure", action_failure("internal_error"))
                    )
                    mark_source(source, {"failure": failure.model_dump()})
                failed_sources.append(source)
            await s.commit()
        for source in failed_sources:
            await publish_message(service.bus, source, state="failed")
        await service._states(cid, ids, "failed")
        return tid
    finally:
        await service._status(cid, "idle")
