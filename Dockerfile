# Сборка веб-клиента (web/, React). Готовые файлы кладутся в app/web/dist, их раздаёт FastAPI.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY docs /docs
COPY app/core/authoring/adventure-v2.schema.json /app/core/authoring/
COPY web ./
RUN npm run build -- --outDir /dist

FROM python:3.12-slim

WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock README.md ./
# Cache runtime dependencies independently from application source changes.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY app ./app
COPY --from=web /dist ./app/web/dist
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

COPY alembic.ini ./
COPY alembic ./alembic
COPY content ./content

EXPOSE 8000
# Миграции при каждом старте: на свежей базе создают схему, на старой — доводят до текущей версии.
CMD ["sh", "-c", "alembic upgrade head && python -m app.content import content/dnd5e-srd && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
