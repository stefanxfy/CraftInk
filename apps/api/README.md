# CraftInk API

FastAPI + LangGraph + Celery backend for CraftInk.

## Quick Start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .[dev]
alembic upgrade head
uvicorn app.main:app --reload --port 8000

# Worker (separate shell)
celery -A app.worker worker -l info
```

## Modules

```
app/
├─ domain/         Pure entities (no FastAPI/SQLModel/LangChain)
├─ application/    Commands / Queries / Ports / Services
├─ adapters/       HTTP / persistence / LLM / knowledge / events
└─ infrastructure/ db / celery / langgraph / redis / storage / security
```

## Environment

See `.env.example` (created via `infra/scripts/init-env.sh`).

| Key | Default | Note |
|-----|---------|------|
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/craftink` | |
| `REDIS_URL` | `redis://localhost:6379/0` | |
| `S3_ENDPOINT` | `http://localhost:9000` | MinIO local |
| `S3_ACCESS_KEY` | `craftink` | |
| `S3_SECRET_KEY` | `craftink123` | |
| `S3_BUCKET` | `craftink` | |
| `API_KEY_ENCRYPTION_KEK` | (32 bytes base64) | required |
| `OPENAI_API_KEY` | (preset) | for minmax/GLM presets |
| `LANGCHAIN_TRACING_V2` | `false` | opt-in |
