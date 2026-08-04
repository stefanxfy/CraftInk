"""B0 bench — bge-m3 CPU 推理速度实测,校准 [选型文档 §5.1](docs/knowledge-base-rag-tech-selection.md) 资源表.

现状(选型文档 §5.1 估算,待实测):
  - 单 chunk bge-m3 CPU FP32: 300-500ms; INT8: 150-250ms
  - batch=32 bge-m3 CPU FP32: 5-8s; INT8: 2-4s

实测目标:校准上述数字,作为 Phase B 重新分片全量 import 耗时预估的基线。
注意:FlagEmbedding 1.4.0 没有原生 INT8 路径(只 use_fp16 / use_bf16),
这里的 "INT8" 实测即 FP16(选型文档当时写得乐观,见 §5.1 注意事项 P8)。

用法:
  python scripts/bench_bge_m3_cpu.py                     # fp32 + fp16, batch=1/8/16/32
  python scripts/bench_bge_m3_cpu.py --precision fp32   # 只跑 fp32
  python scripts/bench_bge_m3_cpu.py --batch-sizes 1,32  # 自定义
  python scripts/bench_bge_m3_cpu.py --quick            # 只 batch=1, 32(快校准)

输出:
  控制台:summary table
  文件:var/bench/bge_m3_cpu_<timestamp>.json  (实测数据 + 机器元数据)
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Force CPU torch threads BEFORE importing torch — must be set before any
# parallel region is spawned.
DEFAULT_THREADS = 8


def _set_torch_threads(n: int) -> None:
    os.environ.setdefault("OMP_NUM_THREADS", str(n))
    os.environ.setdefault("MKL_NUM_THREADS", str(n))
    os.environ.setdefault("OPENBLAS_NUM_THREADS", str(n))
    # torch import is deferred until after env is set
    import torch

    torch.set_num_threads(n)


# ---- text fixture ----

# Mixed Chinese + English paragraph at ~256 bge-m3 tokens — just enough to
# spawn real attention computation. We deliberately keep the corpus small
# and replicate it so batch size scales the work, not the input length.
def _build_corpus(n: int) -> list[str]:
    base = (
        "CraftInk is a long-form AI writing assistant built on LangGraph. "
        "It supports multi-stage drafting outlines and reflection loops. "
        "知识库检索基于 BAAI/bge-m3,使用 FlagEmbedding 进行 in-process 推理。 "
        "BM25 索引使用 jieba 中文分词,倒排表存储在 PostgreSQL。 "
        "FlagEmbedding 由 BAAI 官方维护,提供 BGEM3FlagModel 与 FlagReranker 两个核心类。"
    )
    return [f"{base} [seq {i}]" for i in range(n)]


def _count_bge_m3_tokens(text: str) -> int:
    # Uses the same bge-m3 tokenizer as production chunking so tokens/sec
    # is apples-to-apples with the real workload.
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained("BAAI/bge-m3")
    return len(tok.encode(text, add_special_tokens=False))


# ---- timing helper ----

def _time_encode(
    model: Any,
    corpus: list[str],
    *,
    batch_size: int,
    n_passes: int,
) -> dict[str, float]:
    """Run ``n_passes`` of encode_corpus and return timing stats.

    Returns median (not mean) to absorb GC / OS noise; we report min too
    so a single hot pass is visible. ``encode_corpus`` is the same path
    the import pipeline will use (passage_max_length=512 default)."""
    times: list[float] = []
    last_vecs: Any = None
    for _ in range(n_passes):
        t0 = time.perf_counter()
        out = model.encode_corpus(
            corpus,
            batch_size=batch_size,
            return_dense=True,
            return_sparse=False,
            return_colbert_vecs=False,
            max_length=512,
        )
        elapsed = time.perf_counter() - t0
        times.append(elapsed)
        last_vecs = out["dense_vecs"]
    n_chunks = len(corpus)
    totals = sorted(times)
    return {
        "n_chunks": n_chunks,
        "batch_size": batch_size,
        "n_passes": n_passes,
        "min_s": totals[0],
        "median_s": statistics.median(totals),
        "mean_s": statistics.fmean(totals),
        "ms_per_chunk_median": statistics.median(times) * 1000 / n_chunks,
        "ms_per_chunk_min": totals[0] * 1000 / n_chunks,
        "chunks_per_sec_median": n_chunks / statistics.median(totals),
        "dim": int(last_vecs.shape[1]) if hasattr(last_vecs, "shape") else None,
    }


# ---- model loader ----

def _load_model(*, use_fp16: bool) -> tuple[Any, str]:
    """Load bge-m3 in the requested precision. Returns (model, label)."""
    from FlagEmbedding import BGEM3FlagModel

    label = "fp16" if use_fp16 else "fp32"
    print(f"  loading bge-m3 ({label}) …", flush=True)
    # devices=None defaults to cuda if available else cpu. We force CPU.
    model = BGEM3FlagModel(
        "BAAI/bge-m3",
        use_fp16=use_fp16,
        use_bf16=False,
        devices="cpu",
        return_dense=True,
        return_sparse=False,
        return_colbert_vecs=False,
    )
    return model, label


def _collect_metadata() -> dict[str, Any]:
    import torch

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "torch_num_threads": torch.get_num_threads(),
        "torch_version": torch.__version__,
        "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS"),
        "MKL_NUM_THREADS": os.environ.get("MKL_NUM_THREADS"),
    }


def _print_summary(results: list[dict[str, Any]]) -> None:
    print()
    print("=" * 80)
    print(f"{'precision':<10} {'batch':>6} {'n_chunks':>9} {'ms/chunk':>10} {'min s':>8} {'med s':>8} {'chunks/s':>10}")
    print("-" * 80)
    for r in results:
        print(
            f"{r['precision']:<10} "
            f"{r['batch_size']:>6} "
            f"{r['n_chunks']:>9} "
            f"{r['ms_per_chunk_median']:>10.1f} "
            f"{r['min_s']:>8.2f} "
            f"{r['median_s']:>8.2f} "
            f"{r['chunks_per_sec_median']:>10.1f}"
        )
    print("=" * 80)


def _project_full_reimport(results: list[dict[str, Any]], total_chunks: int) -> None:
    """Extrapolate the fastest batch=32 (or fall back to best) timing to a
    10k-chunk full re-import — sanity check against the docs' 15-30 min
    estimate."""
    candidates = [r for r in results if r["batch_size"] >= 16]
    if not candidates:
        return
    best = max(candidates, key=lambda r: r["chunks_per_sec_median"])
    total_seconds = total_chunks / best["chunks_per_sec_median"]
    print()
    print(
        f"Projected {total_chunks} chunk full re-import at batch={best['batch_size']} "
        f"({best['precision']}): {total_seconds / 60:.1f} min "
        f"({total_seconds / 3600:.2f} h)"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--precision", choices=["fp32", "fp16", "both"], default="both")
    p.add_argument(
        "--batch-sizes",
        default="1,8,16,32",
        help="comma-separated batch sizes to test",
    )
    p.add_argument("--n-chunks", type=int, default=128, help="corpus size per batch")
    p.add_argument("--n-passes", type=int, default=3, help="timing repeats per (precision, batch)")
    p.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    p.add_argument("--quick", action="store_true", help="batch=1,32 only; fewer passes")
    p.add_argument("--out-dir", default="var/bench", help="where to write JSON")
    args = p.parse_args()

    if args.quick:
        args.batch_sizes = "1,32"
        args.n_passes = 2

    batch_sizes = [int(x) for x in args.batch_sizes.split(",")]
    precisions = ["fp32", "fp16"] if args.precision == "both" else [args.precision]

    _set_torch_threads(args.threads)

    corpus = _build_corpus(args.n_chunks)
    n_tokens = _count_bge_m3_tokens(corpus[0])
    print(f"corpus: {args.n_chunks} chunks × ~{n_tokens} bge-m3 tokens each")
    print(f"threads: {args.threads}, batch sizes: {batch_sizes}, passes: {args.n_passes}")
    print()

    results: list[dict[str, Any]] = []
    for prec in precisions:
        use_fp16 = prec == "fp16"
        try:
            model, label = _load_model(use_fp16=use_fp16)
        except Exception as exc:
            print(f"  SKIP {prec}: {exc}")
            continue
        try:
            for bs in batch_sizes:
                # Resize corpus to multiple of batch_size so timing reflects
                # complete batches (no leftover single batch overhead).
                n = (args.n_chunks // bs) * bs
                if n == 0:
                    n = bs
                print(f"  timing {prec} batch={bs} n={n} …", flush=True)
                r = _time_encode(model, corpus[:n], batch_size=bs, n_passes=args.n_passes)
                r["precision"] = label
                r["n_tokens_per_chunk"] = n_tokens
                results.append(r)
        finally:
            # Free the model before loading the next precision so we measure
            # each profile in isolation (peak RSS observed, not cumulative).
            del model
            import gc

            gc.collect()

    if not results:
        print("ERROR: no successful runs", file=sys.stderr)
        return 1

    metadata = _collect_metadata()
    payload = {"metadata": metadata, "results": results}

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"bge_m3_cpu_{ts}.json"
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"\nJSON → {out_path}")

    _print_summary(results)
    _project_full_reimport(results, total_chunks=10_000)
    return 0


if __name__ == "__main__":
    sys.exit(main())
