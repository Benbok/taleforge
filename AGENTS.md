# TaleForge

TaleForge is a text RPG with an AI game master. Start here when choosing where to look:

- React/TypeScript client: `web/src/`; browser routes: `web/src/App.tsx`.
- FastAPI server: `app/main.py`; HTTP routes: `app/api/`; live game events: `app/gateway/`.
- Adventure authoring: `app/core/authoring/`; scenario sessions and rounds: `app/core/scenario_game/`; AI game master: `app/agents/master/`.
- Database models: `app/db/models.py`; migrations: `alembic/versions/`; backend tests: `tests/`.

For the first TaleForge task in a new session, read [the architecture map](docs/architecture.md) before broad exploration. Open only the entry points and tests relevant to the task.
- When a change alters an entry point, subsystem boundary, external contract, or data flow, update the affected part of the map in the same change. Keep the map about current behavior; do not turn it into a file inventory or a roadmap.

## Design decisions with Antigravity

- Consult Antigravity CLI (`agy`, using the `antigravity-cli` skill) before choosing or implementing a substantial product design change: a new screen, layout, navigation or interaction pattern, visual direction, or a change to how players or authors experience the game. Skip it for routine fixes, copy edits, and implementation of an already approved design.
- Give Antigravity the user goal, the relevant UI or flow, and the project constraints. Keep the consultation read-only: share only the necessary context, no secrets or player data, and ask for two or three options, their trade-offs, and a recommendation. Consider existing UI patterns, accessibility, and mobile use where relevant.
- Treat the recommendation as input, not approval. Check it against the project and the user's requirements before implementing. If Antigravity is unavailable or rate-limited, say so and continue with your own recommendation; do not claim the design was reviewed by Antigravity.

## Tool routing by cost

Three resources are used in this project. Route each piece of work to the one whose marginal cost is lowest for that task, and never duplicate work that one tool can finish in a single run.

- **Antigravity CLI (`agy`, Antigravity subscription quota)** — default executor for code changes: implementing an approved plan, multi-file edits, mechanical refactors, running tests and builds. Use `agy -p '<task>' --print-timeout 20m` (skill `antigravity-cli`) instead of editing step by step in the main chat. Also consult it, read-only, on product/UX design questions (section above).
- **Hermes main model (`openai-codex`, ChatGPT subscription)** — the planner, decision-maker and final reviewer: requirements, architecture, splitting work into stages, resolving ambiguity, and one consolidated review after all stages are done. Its quota is spent on every turn of the main chat, so keep its context small: do not paste large files or logs into the conversation; hand reading/extraction to DeepSeek or let `agy` do it; start a fresh session (`/new`) when a task is finished.
- **DeepSeek API (`deepseek-flash`, paid per token)** — high-volume, low-judgment work: per-stage diff reviews, extracting facts from test output and logs, drafts, summaries, small mechanical edits. Call `delegate_task` with `option="быстрый"` (the default route). Use `option="умный"` (Codex/GPT) only when an isolated task genuinely needs strong reasoning.
- **Quota exhaustion** — on a 429 / "quota reached" with a reset timer, do not retry in a loop: switch to another tool. Codex failures fall back to DeepSeek automatically (`fallback_providers`); if Antigravity is unavailable, make the edit with your own tools and say that Antigravity was unavailable.

Substantial change workflow: plan in the main session (GPT) → implement stage by stage via `agy -p` → review each stage with `delegate_task(option="быстрый")` (DeepSeek) → one consolidated review and acceptance in the main session (GPT).

## graphify

The optional local knowledge graph in `graphify-out/` indexes code relationships. Do not commit it.

When the user types `/graphify`, invoke the `skill` tool with `skill: "graphify"` before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying application code, run `graphify update .` from the repository root if Graphify is installed (AST-only, no API cost). If the index is unavailable, use targeted source and test searches.
