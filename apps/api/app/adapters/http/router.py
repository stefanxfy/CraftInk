"""Build the unified `/v1` API router from sub-routers."""
from __future__ import annotations

from fastapi import APIRouter

from app.adapters.http.routes.evolution import router as evolution_router
from app.adapters.http.routes.articles import router as article_router
from app.adapters.http.routes.auth import router as auth_router
from app.adapters.http.routes.events import router as events_router
from app.adapters.http.routes.images import router as images_router
from app.adapters.http.routes.image_styles import router as image_styles_router
from app.adapters.http.routes.knowledge import router as knowledge_router
from app.adapters.http.routes.llm_providers import router as llm_router
from app.adapters.http.routes.platform_credentials import router as platform_credentials_router
from app.adapters.http.routes.publish import router as publish_router
from app.adapters.http.routes.web_search_providers import router as web_search_router
from app.adapters.http.routes.prompts import router as prompts_router
from app.adapters.http.routes.retrieval import router as retrieval_router
from app.adapters.http.routes.reviews import router as reviews_router
from app.adapters.http.routes.styles import router as styles_router
from app.adapters.http.routes.tasks import router as tasks_router


def build_api_router() -> APIRouter:
    router = APIRouter()
    # Auth (WS token issuance) — at root so the URL is /v1/auth/ws-token.
    # Step 4 / T019 / T099.
    router.include_router(auth_router, tags=["auth"])
    router.include_router(tasks_router, prefix="/tasks", tags=["tasks"])
    router.include_router(article_router, prefix="/article-versions", tags=["article-versions"])
    router.include_router(reviews_router, prefix="/article-versions", tags=["reviews"])
    # styles_router is mounted ONCE under /styles (list / create / extract /
    # detail / update / delete). The version + optimization-proposal
    # endpoints were removed in the 2026-07 style-model simplification.
    router.include_router(styles_router, prefix="/styles", tags=["styles"])
    # Self-evolving style proposals — same /styles prefix, distinct /evolution
    # path. Mounted separately so the diagnosis→verdict lifecycle is one module.
    router.include_router(evolution_router, prefix="/styles", tags=["styles-evolution"])
    router.include_router(knowledge_router, prefix="/materials", tags=["materials"])
    router.include_router(knowledge_router, prefix="/directories", tags=["directories"])
    router.include_router(llm_router, prefix="/llm-providers", tags=["llm-providers"])
    router.include_router(web_search_router, prefix="/web-search-providers", tags=["web-search-providers"])
    router.include_router(platform_credentials_router, prefix="/platform-credentials", tags=["platform-credentials"])
    router.include_router(publish_router, tags=["publish"])
    router.include_router(prompts_router, prefix="/prompts", tags=["prompts"])
    router.include_router(events_router, tags=["events"])
    router.include_router(images_router, prefix="/images", tags=["images"])
    router.include_router(image_styles_router, prefix="/image-styles", tags=["image-styles"])
    # Phase C standalone retrieval endpoint — exposes the production
    # HybridRetriever over HTTP so R3/R4 callers (and the e2e test
    # script) can hit the recall layer without standing up the full
    # LangGraph state machine. See routes/retrieval.py for the
    # rationale.
    router.include_router(retrieval_router, prefix="/retrieval", tags=["retrieval"])
    return router
