"""One-shot full reimport — rebuild every READY material's chunks /
embeddings / bm25 with the audited Phase A/B logic (M7 sentence-level
overlap, M6 JS arrow/function chunking, L1 L2-normalise, M10 stop-words,
H1 df accounting, M8 ProjectParser AST).

Run once after the audit fixes land. Not committed / not part of the app
runtime — it's an operator script.

    cd apps/api && HF_HUB_OFFLINE=1 uv run python scripts/reimport_run.py

Each material is reimported in its own transaction; a single failure
(e.g. a WEB url hitting a paywall / anti-scrape) marks that material
FAILED and the loop continues — the summary at the end lists every
failure so the operator knows which to re-import via the frontend.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# bge-m3 + tokenizer must load from the pre-populated HF cache (no network).
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

# Make ``app`` importable when run as ``uv run python scripts/reimport_run.py``
# — sys.path[0] is ``scripts/``, but the ``app`` package lives in apps/api.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    # Import after env vars are set so the lazy tokenizer/embedder loads see them.
    from app.worker.tasks.reimport_all import _run_reimport

    summary = asyncio.run(_run_reimport())
    print("=" * 64)
    print(
        f"reimport done: total={summary.total} "
        f"processed={summary.processed} failed={summary.failed}"
    )
    if summary.errors:
        print("failures:")
        for e in summary.errors:
            msg = (e.get("error") or "")[:140]
            print(f"  - {e.get('material_id')}: {e.get('type')}: {msg}")
    return 0 if summary.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
