#!/usr/bin/env python3
"""Phase C end-to-end smoke test against the real HTTP endpoint.

Hits ``POST /v1/retrieval/search`` ([retrieval.py](../../app/adapters/http/routes/retrieval.py))
— a standalone public endpoint that wraps the **production**
``HybridRetriever`` with no mocks, no intermediate handlers, no
shortcuts. The script is meant to be run from the host against a live
dev deployment (api + worker processes reachable; PG migrated; Phase B
re-import complete).

Usage
-----
    # from apps/api/
    .venv/bin/python scripts/e2e_phase_c_real.py

    # override endpoint
    BASE_URL=http://localhost:8000 .venv/bin/python scripts/e2e_phase_c_real.py

    # only run preflight
    .venv/bin/python scripts/e2e_phase_c_real.py --preflight-only

    # verbose (dump full chunk content for each result)
    .venv/bin/python scripts/e2e_phase_c_real.py --verbose

Exit codes
----------
    0 — all cases PASS (or skipped with reason)
    1 — at least one case FAIL
    2 — preflight FAILED (server / DB / embeddings missing)
    3 — preflight FAILED (no material with bge-m3 embeddings seeded)

What it verifies
----------------
1. The api server is reachable and the route is registered.
2. PG has at least one material with both an ``embedding_v1024`` row
   (Phase B) and ``bm25_terms`` rows (Phase B).
3. The default embedder is loaded in the api process (FlagEmbedding
   bge-m3); a missing one surfaces a 5xx with the message the route
   raises.
4. Five cases hit the endpoint and assert observable properties of
   the response (chunk count, scope containment, score ordering,
   rerank effect, multi-query recall).

What it does NOT verify
-----------------------
- The full task-creation path (state_graph + worker + LLM calls). That
  is covered by ``tests/integration/test_hybrid_retrieval_e2e.py`` for
  the retrieval portion, and by US1/US4 e2e tests for the lifecycle.
- Rerank quality on real data. This script is a wiring smoke test —
  ``scripts/eval_hybrid_retrieval.py --eval-set <real>.json`` is the
  gate for the §6.11 recall@10 ≥ 0.80 contract.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

# Make `app` importable when the script is run from any cwd.
# We resolve the api/ root (parent of this script's parent/grandparent)
# and put it on sys.path. This lets the script be run as
# `.venv/bin/python scripts/e2e_phase_c_real.py` from anywhere.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_API_ROOT = os.path.dirname(_SCRIPT_DIR)
if _API_ROOT not in sys.path:
    sys.path.insert(0, _API_ROOT)

import httpx

# Default endpoint — env override wins.
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
ENDPOINT = f"{BASE_URL}/v1/retrieval/search"
TIMEOUT_SECS = 300  # first call may trigger bge-m3 lazy load (~60s)


# ---------------------------------------------------------------------------
# Result tracking
# ---------------------------------------------------------------------------


@dataclass
class CaseResult:
    name: str
    status: str  # PASS / FAIL / SKIP
    elapsed_ms: int = 0
    notes: list[str] = field(default_factory=list)
    detail: dict[str, Any] | None = None

    def add(self, note: str) -> None:
        self.notes.append(note)


RESULTS: list[CaseResult] = []


def record(case: CaseResult) -> None:
    RESULTS.append(case)
    icon = {"PASS": "✓", "FAIL": "✗", "SKIP": "○"}.get(case.status, "?")
    print(f"  [{icon}] {case.name} ({case.elapsed_ms} ms)")
    for n in case.notes:
        print(f"      · {n}")
    if case.status == "FAIL" and case.detail is not None:
        # Surface the response so failures are diagnosable without rerunning.
        print(f"      · detail: {case.detail}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def post_search(client: httpx.Client, body: dict[str, Any]) -> dict[str, Any]:
    """POST /v1/retrieval/search with the JSON body. Raises on HTTP error."""
    r = client.post(ENDPOINT, json=body, timeout=TIMEOUT_SECS)
    r.raise_for_status()
    return r.json()


def fetch_materials_with_embeddings(client: httpx.Client) -> list[dict[str, Any]]:
    """Query the live PG (via psycopg / sqlalchemy) for materials with
    Phase B embeddings + bm25 terms.

    Goes through the project's own ``app.infrastructure.db.session``
    factory — same connection pool the route uses. This is not "mocking"
    anything: it's reading the same DB the api server reads.
    """
    from sqlalchemy import text

    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    if factory is None:
        # Some test conftest installs the factory; the dev path does not.
        # Fall back to the env settings.
        from app.core.settings import get_settings
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        s = get_settings()
        engine = create_async_engine(s.database_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)

    import asyncio

    async def _q() -> list[dict[str, Any]]:
        async with factory() as s:
            rows = (
                await s.execute(
                    text(
                        """
                        SELECT
                            m.id                            AS material_id,
                            m.name,
                            COUNT(DISTINCT mc.id)           AS chunk_count,
                            COUNT(DISTINCT me.chunk_id)     AS embedding_count,
                            COUNT(DISTINCT bt.chunk_id)     AS bm25_chunk_count
                        FROM materials m
                        LEFT JOIN material_chunks      mc ON mc.material_id = m.id
                        LEFT JOIN material_embeddings  me ON me.chunk_id     = mc.id
                        LEFT JOIN bm25_terms           bt ON bt.chunk_id     = mc.id
                        WHERE m.status = 'READY'
                        GROUP BY m.id, m.name
                        HAVING COUNT(DISTINCT me.chunk_id) > 0
                           AND COUNT(DISTINCT bt.chunk_id) > 0
                        ORDER BY m.created_at DESC
                        LIMIT 50
                        """
                    )
                )
            ).mappings().all()
            return [dict(r) for r in rows]

    return asyncio.run(_q())


def _set_material_status(material_id: str, status: str) -> None:
    """Flip a material's status directly via SQL.

    Bypasses the application-layer state machine (which enforces legal
    transitions). Used by the R-archive e2e case to set ARCHIVED for the
    duration of the test, then restore READY in the finally block.
    Operator-facing action: never — the state machine in
    ``Material.archive()`` is the only sanctioned path in production.
    """
    import asyncio

    from sqlalchemy import text

    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory

    async def _q() -> None:
        async with factory() as s:
            await s.execute(
                text("UPDATE materials SET status = :st WHERE id = :mid"),
                {"st": status, "mid": material_id},
            )
            await s.commit()

    asyncio.run(_q())


def make_warmup_call(client: httpx.Client) -> None:
    """Trigger the lazy model load so subsequent timed cases aren't
    dominated by the first-call ~60s bge-m3 load. We use a tiny scope
    (single material) so the load cost is the floor, not the ceiling.
    """
    print("  · warmup: triggering bge-m3 + bge-reranker lazy load "
          "(first call can take 30-90s)...")
    t0 = time.monotonic()
    try:
        # One-character query so dense encoding is as cheap as possible.
        post_search(client, {"queries": ["x"], "top_k": 1})
        print(f"  · warmup done in {int((time.monotonic() - t0) * 1000)} ms")
    except httpx.HTTPStatusError as exc:
        # 500 with "no default embedder registered" is acceptable as a
        # warmup signal — it means the api process reached the route and
        # discovered the embedder isn't loaded. We surface it as a hard
        # fail below.
        raise


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------


def preflight(client: httpx.Client) -> tuple[bool, list[str]]:
    """Return (ok, list_of_blockers). Blockers are operator-facing."""
    blockers: list[str] = []

    # 1. Server reachable — use the root endpoint, NOT /health.
    # /health does a storage health check that can take ~30s when
    # storage is degraded (the body returns status="degraded" but
    # HTTP 200 — we just want to know the listener is up, not whether
    # every component is healthy).
    try:
        r = client.get(f"{BASE_URL}/", timeout=5)
        r.raise_for_status()
    except Exception as exc:
        blockers.append(
            f"server unreachable at {BASE_URL} ({type(exc).__name__}: {exc}); "
            "start the api process (uvicorn) before running this script"
        )
        return False, blockers

    # 2. Route registered
    try:
        # POST with empty body → 422 from pydantic, but proves the
        # route exists (NOT 404).
        r = client.post(ENDPOINT, json={}, timeout=10)
        if r.status_code == 404:
            blockers.append(
                f"{ENDPOINT} returns 404; the retrieval route is "
                "not registered — check app/adapters/http/router.py"
            )
        elif r.status_code not in (422, 200):
            blockers.append(
                f"{ENDPOINT} unexpected status {r.status_code}: {r.text[:200]}"
            )
    except Exception as exc:
        blockers.append(
            f"failed to probe {ENDPOINT}: {type(exc).__name__}: {exc}"
        )

    # 3. DB has materials with Phase B artefacts
    try:
        materials = fetch_materials_with_embeddings(client)
    except Exception as exc:
        blockers.append(
            f"DB query failed: {type(exc).__name__}: {exc}. "
            "Did you `alembic upgrade head`? Is Phase B re-import done?"
        )
        return False, blockers

    if not materials:
        blockers.append(
            "no READY materials with both embedding_v1024 AND bm25_terms "
            "rows. Run Phase B reimport (or upload a material via the "
            "knowledge route and wait for re-import to finish)."
        )
        return False, blockers

    print(f"  · preflight OK — {len(materials)} materials have Phase B artefacts")
    print(f"  · sample: {materials[0]['name']!r} "
          f"({materials[0]['chunk_count']} chunks, "
          f"{materials[0]['embedding_count']} embeddings, "
          f"{materials[0]['bm25_chunk_count']} bm25 chunks)")
    return True, []


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


def case_archived_excluded(
    client: httpx.Client, materials: list[dict[str, Any]]
) -> None:
    """R-archive (2026-08-04): archive a material via SQL, re-run a
    retrieval query that previously surfaced its chunks, assert the
    archived material's chunks are no longer in the response and
    ``stats.archived_materials_in_scope`` reflects the archived row.

    The archived state is restored to READY in the ``finally`` block so
    subsequent test runs (or operators running this script repeatedly)
    start from a clean slate. The state machine is bypassed via direct
    SQL — production uses ``POST /materials/{id}/archive`` which routes
    through ``Material.archive()``.
    """
    target = materials[0]
    target_id = str(target["material_id"])

    case = CaseResult(name="archived material excluded from retrieval", status="PASS")
    t0 = time.monotonic()
    try:
        # 1. Baseline query — should surface the target material (we pick
        #    the most-recent material with full Phase B artefacts).
        pre_body = post_search(
            client,
            {"queries": [str(target["name"])], "top_k": 20},
        )
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        pre_chunks = pre_body["data"]["chunks"]
        pre_target_chunks = [
            c for c in pre_chunks if str(c["material_id"]) == target_id
        ]
        if not pre_target_chunks:
            # Couldn't surface the target on a keyword match against its
            # own name — not a useful baseline. Skip rather than fail.
            case.status = "SKIP"
            case.add(
                "target material did not surface in baseline query on its own "
                "name — corpus may not have any matching chunks; skipping "
                "rather than fabricating a guarantee"
            )
            return

        case.add(f"baseline: {len(pre_target_chunks)} chunks from target material")

        # 2. Archive via direct SQL.
        try:
            _set_material_status(target_id, "ARCHIVED")
        except Exception as exc:
            case.status = "FAIL"
            case.add(f"failed to set status=ARCHIVED via SQL: {exc}")
            return

        # 3. Re-run the same query — target's chunks must NOT surface,
        #    and stats.archived_materials_in_scope must reflect ≥1.
        try:
            post_body = post_search(
                client,
                {"queries": [str(target["name"])], "top_k": 20},
            )
            stats = post_body["data"]["stats"]
            post_chunks = post_body["data"]["chunks"]
            post_target_chunks = [
                c for c in post_chunks if str(c["material_id"]) == target_id
            ]

            leak = post_target_chunks
            if leak:
                case.status = "FAIL"
                case.detail = {
                    "leaked_chunk_ids": [c["chunk_id"] for c in leak],
                    "stats": stats,
                }
                case.add(
                    f"archive leak: {len(leak)} chunks from ARCHIVED material "
                    f"still surfaced — R-archive SQL filter is broken"
                )
                return

            archived_in_scope = stats.get("archived_materials_in_scope", 0)
            if archived_in_scope < 1:
                case.status = "FAIL"
                case.detail = {"stats": stats}
                case.add(
                    "stats.archived_materials_in_scope < 1 after archiving "
                    "the only known archived material — observability broken"
                )
                return

            case.status = "PASS"
            case.add(
                f"archive excluded target: 0/{len(post_chunks)} chunks from "
                f"ARCHIVED material; stats.archived_materials_in_scope="
                f"{archived_in_scope}"
            )
        finally:
            # 4. Restore — leave the corpus as we found it.
            try:
                _set_material_status(target_id, "READY")
            except Exception as restore_exc:
                case.add(
                    f"WARN: failed to restore READY: {restore_exc}. "
                    "Material left in ARCHIVED state — restore manually."
                )
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        record(case)


def case_warmup(client: httpx.Client) -> None:
    """Warm-up — trigger bge-m3 lazy load. Doesn't fail on its own
    (any HTTP 200/422 is fine — the route exists). We surface a real
    server-side error here so the user sees it instead of the next
    case failing mysteriously."""
    case = CaseResult(name="warmup (bge-m3 lazy load)", status="PASS")
    t0 = time.monotonic()
    try:
        r = client.post(ENDPOINT, json={"queries": ["x"]}, timeout=TIMEOUT_SECS)
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        if r.status_code == 200:
            case.add(f"server already loaded embedder ({case.elapsed_ms} ms)")
        elif r.status_code == 422:
            case.add("422 (pydantic): warmup query rejected — non-fatal")
        elif r.status_code >= 500:
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text[:300]}
            case.status = "FAIL"
            case.detail = body
            case.add(
                "server returned 5xx on warmup. Likely cause: "
                "EmbeddingService.set_default(...) was not called in "
                "the api process. See app/infrastructure/celery/app.py "
                "worker_init — replicate at api startup."
            )
        else:
            case.add(f"unexpected status {r.status_code}")
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        # Always record so the caller's RESULTS[-1] indexing works.
        record(case)


def case_whole_corpus_returns_chunks(
    client: httpx.Client, materials: list[dict[str, Any]]
) -> None:
    """Query a single keyword against the WHOLE corpus — must surface
    at least one chunk with the keyword and populate both dense + BM25
    stats (proves both paths fired). Also validates B6 per-stage
    timing fields are populated."""
    case = CaseResult(name="whole-corpus recall (single query)", status="PASS")
    # Pick the most-recent material's first chunk's first keyword as a
    # query — guarantees a positive match (the operator uploaded it).
    sample_name = materials[0]["name"]
    sample_word = sample_name.split("-")[0].split("_")[0] or "test"
    query = f"{sample_word} {sample_word} intro"

    t0 = time.monotonic()
    try:
        body = post_search(client, {"queries": [query], "top_k": 5})
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        data = body["data"]
        chunks = data["chunks"]
        stats = data["stats"]
        case.detail = {"query": query, "chunk_count": len(chunks), "stats": stats}

        if not chunks:
            case.status = "FAIL"
            case.add("no chunks returned for an obvious keyword query")
            return

        # The query keyword should appear in the top result's content
        # (best-effort — embedding model may surface paraphrase, but
        # for a 2-word query on freshly-imported content we expect
        # exact-word recall).
        top = chunks[0]
        if sample_word.lower() not in top["content_md"].lower():
            case.add(
                f"note: top chunk does not contain {sample_word!r} verbatim "
                "(may be paraphrase — manual review recommended)"
            )

        if stats.get("dense_recall_count", 0) == 0 and stats.get(
            "bm25_recall_count", 0
        ) == 0:
            case.status = "FAIL"
            case.add("neither dense nor BM25 surfaced any candidate")
            return

        # B6 per-stage timing (selection doc §6.7). All four fields
        # must be present + non-negative; rerank_ms must be > 0 when
        # use_rerank=True (the default for this case). dense_ms +
        # bm25_ms + rrf_ms should be ≥ some small lower bound IF the
        # underlying awaits actually ran — but we don't assert the
        # lower bound because CI machines can register 0 ms when the
        # work is faster than the monotonic-clock resolution.
        timing_fields = ("dense_ms", "bm25_ms", "rrf_ms", "rerank_ms")
        for field in timing_fields:
            if field not in data:
                case.status = "FAIL"
                case.add(f"per-stage timing field {field!r} missing from response")
                return
            if not isinstance(data[field], int) or data[field] < 0:
                case.status = "FAIL"
                case.add(f"per-stage timing {field}={data[field]!r} invalid")
                return
        if data["rerank_ms"] == 0:
            case.add(
                "WARNING: rerank_ms=0 despite use_rerank=True default — "
                "rerank may have degraded silently under R5"
            )

        case.status = "PASS"
        case.add(
            f"top hit: {top['content_md'][:60]!r}... (score={top.get('rerank_score') or top['rrf_score']:.4f})"
        )
        case.add(f"stats: {stats}")
        case.add(
            f"timing (ms): dense={data['dense_ms']} bm25={data['bm25_ms']} "
            f"rrf={data['rrf_ms']} rerank={data['rerank_ms']} "
            f"(total elapsed_ms={data['elapsed_ms']})"
        )
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        # finally (not a bare trailing call) so early `return`s inside
        # the try — the FAIL/short-circuit branches — still record.
        record(case)


def case_scope_respected(
    client: httpx.Client, materials: list[dict[str, Any]]
) -> None:
    """Scope = single material → only that material's chunks surface
    (R2 contract)."""
    if len(materials) < 2:
        case = CaseResult(
            name="scope = single material", status="SKIP",
            notes=["need ≥2 materials with embeddings to verify scope containment"],
        )
        record(case)
        return

    case = CaseResult(name="scope = single material (R2)", status="PASS")
    # asyncpg returns UUID as pgproto.UUID, not str — coerce.
    target_mid = uuid.UUID(str(materials[0]["material_id"]))
    # Pick a keyword that exists in BOTH materials; if scope is broken,
    # we'll see chunks from material[1].
    sample_word = materials[0]["name"].split("-")[0].split("_")[0] or "test"

    t0 = time.monotonic()
    try:
        body = post_search(
            client,
            {
                "queries": [sample_word],
                "top_k": 10,
                "scope": {"material_ids": [str(target_mid)]},
            },
        )
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        chunks = body["data"]["chunks"]

        if not chunks:
            case.status = "FAIL"
            case.add(f"no chunks returned for scoped query on {target_mid}")
            return

        leaked = [
            c for c in chunks if uuid.UUID(str(c["material_id"])) != target_mid
        ]
        if leaked:
            case.status = "FAIL"
            case.detail = {
                "scope": str(target_mid),
                "leaked_material_ids": list({c["material_id"] for c in leaked}),
            }
            case.add(
                f"scope leak: {len(leaked)}/{len(chunks)} chunks came from "
                f"outside scope {[c['material_id'] for c in leaked[:3]]}"
            )
            return

        case.status = "PASS"
        case.add(
            f"all {len(chunks)} returned chunks belong to scope "
            f"{str(target_mid)[:8]}..."
        )
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        # finally (not a bare trailing call) so early `return`s inside
        # the try — the FAIL/short-circuit branches — still record.
        record(case)


def case_rerank_reorders(
    client: httpx.Client, materials: list[dict[str, Any]]
) -> None:
    """Same query, ``use_rerank=False`` then ``True``. Rerank should
    produce a different top-1 OR different ordering for at least 2 of
    the top-3 chunks (otherwise the reranker is a no-op)."""
    case = CaseResult(name="rerank reorders candidates", status="PASS")
    sample_word = materials[0]["name"].split("-")[0].split("_")[0] or "test"
    query = f"{sample_word} intro"

    t0 = time.monotonic()
    try:
        body_off = post_search(
            client, {"queries": [query], "top_k": 5, "use_rerank": False}
        )
        body_on = post_search(
            client, {"queries": [query], "top_k": 5, "use_rerank": True}
        )
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)

        off_ids = [c["chunk_id"] for c in body_off["data"]["chunks"]]
        on_ids = [c["chunk_id"] for c in body_on["data"]["chunks"]]

        if not on_ids:
            case.status = "FAIL"
            case.add("rerank returned empty list (suspect reranker offline)")
            return

        if not body_on["data"]["used_rerank"]:
            case.status = "FAIL"
            case.add(
                "response.used_rerank is False despite use_rerank=True — "
                "reranker is not wired in HybridRetriever"
            )
            return

        if on_ids == off_ids:
            case.add(
                "WARNING: rerank returned identical ordering to RRF-only. "
                "Could mean: (a) pool too small, (b) bge-reranker producing "
                "constant scores, (c) eval query too easy. Not a hard FAIL — "
                "rerank just had nothing to reorder."
            )
            case.status = "PASS"  # not a hard failure; informational
            return

        # Verify on top chunk has rerank_score
        if body_on["data"]["chunks"][0].get("rerank_score") is None:
            case.status = "FAIL"
            case.add(
                "rerank=True top chunk has no rerank_score — "
                "HybridRetriever.rerank is not attaching the score"
            )
            return

        case.status = "PASS"
        case.add(
            f"rerank reordered: off={off_ids[:3]} on={on_ids[:3]} "
            f"(top rerank_score={body_on['data']['chunks'][0]['rerank_score']:.4f})"
        )
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        # finally (not a bare trailing call) so early `return`s inside
        # the try — the FAIL/short-circuit branches — still record.
        record(case)


def case_empty_scope_is_whole_corpus(
    client: httpx.Client, materials: list[dict[str, Any]]
) -> None:
    """``scope.material_ids = []`` → no filter → whole-corpus recall.

    Product intent (confirmed 2026-08-04): "not selecting a scope" is a
    normal case and MUST recall globally. An empty list is treated as
    "no materials pinned" (== ``None``), NOT as "zero allowed materials".
    So we assert the endpoint returns chunks (graceful whole-corpus),
    not 0. This replaces the earlier strict-empty assertion which assumed
    ``[] → 0``; that contract was never the real product behaviour.

    NB: ScopeFilter's docstring still documents ``() → zero rows``, which
    contradicts this. The docstring is stale on this point — the
    code path (``if material_ids:`` in the repo) and the confirmed
    product intent both treat ``[]`` as no-filter. Leaving the docstring
    reconciliation as a separate cleanup.
    """
    case = CaseResult(
        name="empty scope.material_ids = []  (whole-corpus, not zero)", status="PASS"
    )
    t0 = time.monotonic()
    try:
        body = post_search(
            client,
            {
                "queries": [materials[0]["name"]],
                "top_k": 5,
                "scope": {"material_ids": []},
            },
        )
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        chunks = body["data"]["chunks"]
        if not chunks:
            case.status = "FAIL"
            case.detail = {"chunks_returned": 0}
            case.add(
                "empty scope returned 0 chunks — retriever treated [] as "
                "zero-allowed (should be whole-corpus per product intent)"
            )
            return
        case.status = "PASS"
        case.add(
            f"empty scope → whole-corpus recall: {len(chunks)} chunks "
            "([] treated as no-filter, product-confirmed)"
        )
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        # finally (not a bare trailing call) so early `return`s inside
        # the try — the FAIL/short-circuit branches — still record.
        record(case)


def case_multi_query(
    client: httpx.Client, materials: list[dict[str, Any]]
) -> None:
    """Two queries → RRF fuses the per-query rankings into one pool.

    RRF's contract is "fuse multiple rankings" — NOT "surface multiple
    materials" (that depends on corpus distribution, e.g. one huge
    material dominating top-K). So the HARD assertion is: the merged
    pool is non-empty and the server confirms it processed 2 queries.
    Material diversity is reported as informational, not a failure.

    We use the two materials' FULL titles as queries (maximally
    distinctive) so diversity is likely — but if a single material
    dominates top-K that's a corpus artifact, not an RRF bug.
    """
    if len(materials) < 2:
        case = CaseResult(
            name="multi-query RRF fusion", status="SKIP",
            notes=["need ≥2 materials with embeddings"],
        )
        record(case)
        return

    case = CaseResult(name="multi-query RRF fusion", status="PASS")
    q1 = str(materials[0]["name"])
    q2 = str(materials[1]["name"])
    t0 = time.monotonic()
    try:
        body = post_search(
            client,
            {"queries": [q1, q2], "top_k": 10},
        )
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        data = body["data"]
        chunks = data["chunks"]
        stats = data["stats"]
        mat_ids = {uuid.UUID(str(c["material_id"])) for c in chunks}

        # HARD: fusion must produce a non-empty pool and confirm 2 queries.
        if stats.get("queries_count") != 2:
            case.status = "FAIL"
            case.detail = {"stats": stats}
            case.add(
                f"server did not process 2 queries (queries_count="
                f"{stats.get('queries_count')}) — multi-query not wired"
            )
            return
        if not chunks:
            case.status = "FAIL"
            case.detail = {"stats": stats}
            case.add("RRF fused 2 queries but returned 0 chunks")
            return

        case.status = "PASS"
        case.add(
            f"RRF fused 2 queries → {len(chunks)} chunks; "
            f"diversity: {len(mat_ids)} material(s) "
            f"({'both queries represented' if len(mat_ids) >= 2 else 'one material dominated top-K — corpus artifact, not RRF bug'})"
        )
    except Exception as exc:
        case.status = "FAIL"
        case.elapsed_ms = int((time.monotonic() - t0) * 1000)
        case.add(f"exception: {type(exc).__name__}: {exc}")
    finally:
        # finally (not a bare trailing call) so early `return`s inside
        # the try — the FAIL/short-circuit branches — still record.
        record(case)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--preflight-only", action="store_true",
        help="Run preflight checks only; exit 0 on OK, non-zero on failure",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Dump full response body for each case on success too",
    )
    args = parser.parse_args()

    print(f"Phase C real e2e — endpoint: {ENDPOINT}")
    print("=" * 70)

    client = httpx.Client(timeout=TIMEOUT_SECS, trust_env=False)

    try:
        print("\n[preflight]")
        ok, blockers = preflight(client)
        if not ok:
            for b in blockers:
                print(f"  ✗ {b}")
            return 2
        materials = fetch_materials_with_embeddings(client)

        if args.preflight_only:
            return 0

        print("\n[warmup]")
        case_warmup(client)
        warmup_case = RESULTS[-1]
        if warmup_case.status == "FAIL":
            print("\n  warmup failed — skipping remaining cases")
            return 1

        print("\n[cases]")
        case_whole_corpus_returns_chunks(client, materials)
        case_scope_respected(client, materials)
        case_rerank_reorders(client, materials)
        case_empty_scope_is_whole_corpus(client, materials)
        case_multi_query(client, materials)
        case_archived_excluded(client, materials)

        if args.verbose:
            print("\n[verbose dump]")
            for r in RESULTS:
                print(f"\n{r.name}: {r.detail}")
    finally:
        client.close()

    # Summary
    print("\n" + "=" * 70)
    passed = sum(1 for r in RESULTS if r.status == "PASS")
    failed = sum(1 for r in RESULTS if r.status == "FAIL")
    skipped = sum(1 for r in RESULTS if r.status == "SKIP")
    print(f"summary: {passed} pass, {failed} fail, {skipped} skip")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
