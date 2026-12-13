# TaleForge

TaleForge is a text RPG with an AI game master. Start here when choosing where to look:

- React/TypeScript client: `web/src/`; browser routes: `web/src/App.tsx`.
- FastAPI server: `app/main.py`; HTTP routes: `app/api/`; live game events: `app/gateway/`.
- Adventure authoring: `app/core/authoring/`; scenario sessions and rounds: `app/core/scenario_game/`; AI game master: `app/agents/master/`.
- Database models: `app/db/models.py`; migrations: `alembic/versions/`; backend tests: `tests/`.

For the first TaleForge task in a new session, read [the architecture map](docs/architecture.md) before broad exploration. Open only the entry points and tests relevant to the task.
- When a change alters an entry point, subsystem boundary, external contract, or data flow, update the affected part of the map in the same change. Keep the map about current behavior; do not turn it into a file inventory or a roadmap.

## graphify

The optional local knowledge graph in `graphify-out/` indexes code relationships. Do not commit it.

When the user types `/graphify`, invoke the `skill` tool with `skill: "graphify"` before doing anything else.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying application code, run `graphify update .` from the repository root if Graphify is installed (AST-only, no API cost). If the index is unavailable, use targeted source and test searches.
